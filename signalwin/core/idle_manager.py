"""IdleManager — idle screen (Black, Solid color, Picture, Video loop, Camera, Year text).

Port of IdleManager.swift.
"""

from __future__ import annotations

import threading
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Callable

import av
import numpy as np
from PIL import Image

from .camera_hub import CameraHub
from .settings_store import SettingsStore, shared_settings


class IdleMode(str, Enum):
    BLACK = "Black"
    COLOR = "Solid color"
    IMAGE = "Picture"
    VIDEO = "Video (loops)"
    CAMERA = "Camera"
    YEAR_TEXT = "Year text"

    @classmethod
    def from_raw(cls, value: str | None) -> "IdleMode":
        for m in cls:
            if m.value == value:
                return m
        return cls.BLACK


class IdleManager:
    """Manages what displays show when nothing is playing on Program."""

    def __init__(self, hub: CameraHub, settings: SettingsStore | None = None) -> None:
        self.hub = hub
        self.settings = settings or shared_settings()

        self.mode: IdleMode = IdleMode.from_raw(self.settings.get("idle.mode"))
        rgb = self.settings.get("idle.color") or [0.0, 0.0, 0.0]
        self.color_rgb: tuple[int, int, int] = (
            int(round(max(0.0, min(1.0, float(rgb[0]))) * 255)),
            int(round(max(0.0, min(1.0, float(rgb[1]))) * 255)),
            int(round(max(0.0, min(1.0, float(rgb[2]))) * 255)),
        )
        img_raw = self.settings.get("idle.image")
        self.image_path: Path | None = Path(img_raw) if img_raw else None
        vid_raw = self.settings.get("idle.video")
        self.video_path: Path | None = Path(vid_raw) if vid_raw else None
        self.camera_id: str | None = self.settings.get("idle.camera")

        self.year_text: str = self.settings.get_str("idle.year.text", "")
        self.year_ref: str = self.settings.get_str("idle.year.ref", "")
        self.year_theme: str = self.settings.get_str("idle.year.theme", "Black")
        self.year_face: str = "JW Library"
        self.year_fetched: int = self.settings.get_int("idle.year.fetched", 0)
        self.year_status: str = ""

        self._cached_image: np.ndarray | None = None
        self._cached_year_img: np.ndarray | None = None
        self._video_frame: np.ndarray | None = None
        self._video_stop = threading.Event()
        self._video_thread: threading.Thread | None = None
        self._cue_active = False
        self._acquired_cam: str | None = None
        self.on_change: list[Callable[[], None]] = []

        self._reload_media()

    def set_mode(self, mode: IdleMode) -> None:
        self.mode = mode
        self.settings.set("idle.mode", mode.value)
        self._reload_media()
        self._notify()

    def set_color(self, r: int, g: int, b: int) -> None:
        self.color_rgb = (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))
        self.settings.set("idle.color", [self.color_rgb[0] / 255.0, self.color_rgb[1] / 255.0, self.color_rgb[2] / 255.0])
        self._notify()

    def set_image(self, path: Path | None) -> None:
        self.image_path = path
        self.settings.set("idle.image", str(path) if path else None)
        self._reload_media()
        self._notify()

    def set_video(self, path: Path | None) -> None:
        self.video_path = path
        self.settings.set("idle.video", str(path) if path else None)
        self._reload_media()
        self._notify()

    def set_camera(self, cam_id: str | None) -> None:
        self.camera_id = cam_id
        self.settings.set("idle.camera", cam_id)
        self._reload_media()
        self._notify()

    def set_year_text(self, text: str, ref: str, fetched_year: int | None = None) -> None:
        self.year_text = text
        self.year_ref = ref
        self.settings.set("idle.year.text", text)
        self.settings.set("idle.year.ref", ref)
        if fetched_year is not None:
            self.year_fetched = fetched_year
            self.settings.set("idle.year.fetched", fetched_year)
        self._cached_year_img = None
        self._notify()

    def set_year_style(self, theme: str, face: str) -> None:
        self.year_theme = theme
        self.year_face = face
        self.settings.set("idle.year.theme", theme)
        self.settings.set("idle.year.face", face)
        self._cached_year_img = None
        self._notify()

    def set_cue_active(self, active: bool) -> None:
        self._cue_active = active

    def extra_used_files(self) -> list[Path]:
        out: list[Path] = []
        if self.image_path and self.image_path.is_file():
            out.append(self.image_path)
        if self.video_path and self.video_path.is_file():
            out.append(self.video_path)
        return out

    def _reload_media(self) -> None:
        self._stop_video()
        if self._acquired_cam is not None:
            self.hub.release(self._acquired_cam)
            self._acquired_cam = None

        self._cached_image = None
        if self.mode is IdleMode.IMAGE and self.image_path and self.image_path.is_file():
            try:
                with Image.open(self.image_path) as im:
                    self._cached_image = np.asarray(im.convert("RGB"), dtype=np.uint8)
            except Exception:
                self._cached_image = None
        elif self.mode is IdleMode.VIDEO and self.video_path and self.video_path.is_file():
            self._start_video(self.video_path)
        elif self.mode is IdleMode.CAMERA:
            cam_id = self.camera_id or (self.hub.devices[0].unique_id if self.hub.devices else None)
            if cam_id and self.hub.acquire(cam_id):
                self._acquired_cam = cam_id

    def _start_video(self, path: Path) -> None:
        self._video_stop.clear()

        def _loop() -> None:
            while not self._video_stop.is_set():
                try:
                    with av.open(str(path)) as container:
                        vstream = next((s for s in container.streams if s.type == "video"), None)
                        if vstream is None:
                            return
                        fps = float(vstream.average_rate or 30)
                        interval = 1.0 / max(1.0, min(60.0, fps))
                        for frame in container.decode(vstream):
                            if self._video_stop.is_set():
                                return
                            while self._cue_active and not self._video_stop.is_set():
                                self._video_stop.wait(0.1)
                            arr = frame.to_ndarray(format="rgb24")
                            self._video_frame = arr
                            self._video_stop.wait(interval)
                except Exception:
                    self._video_stop.wait(0.5)

        self._video_thread = threading.Thread(target=_loop, name="signalwin-idle-vid", daemon=True)
        self._video_thread.start()

    def _stop_video(self) -> None:
        self._video_stop.set()
        if self._video_thread is not None and self._video_thread.is_alive():
            self._video_thread.join(timeout=0.5)
        self._video_thread = None
        self._video_frame = None

    def current_frame(self) -> tuple[np.ndarray | None, tuple[int, int, int]]:
        """Return (optional_rgb_frame, solid_background_rgb)."""
        if self.mode is IdleMode.BLACK:
            return (None, (0, 0, 0))
        if self.mode is IdleMode.COLOR:
            return (None, self.color_rgb)
        if self.mode is IdleMode.IMAGE:
            return (self._cached_image, (0, 0, 0))
        if self.mode is IdleMode.VIDEO:
            return (self._video_frame, (0, 0, 0))
        if self.mode is IdleMode.CAMERA:
            cam_id = self._acquired_cam or self.camera_id or (self.hub.devices[0].unique_id if self.hub.devices else None)
            return (self.hub.latest_frame(cam_id), (0, 0, 0))
        if self.mode is IdleMode.YEAR_TEXT:
            if self._cached_year_img is None:
                try:
                    from ..jw.year_text import render_year_text

                    text = self.year_text or f"Year Text {datetime.now().year}"
                    im = render_year_text(
                        text=text,
                        reference=self.year_ref,
                        theme_name=self.year_theme,
                        typeface_name=self.year_face,
                        size=(1280, 720),
                    )
                    self._cached_year_img = np.asarray(im.convert("RGB"), dtype=np.uint8)
                except Exception:
                    return (None, (0, 0, 0))
            return (self._cached_year_img, (0, 0, 0))
        return (None, (0, 0, 0))

    def shutdown(self) -> None:
        self._stop_video()
        if self._acquired_cam is not None:
            self.hub.release(self._acquired_cam)
            self._acquired_cam = None

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass
