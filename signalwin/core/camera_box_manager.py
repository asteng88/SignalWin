"""CameraBoxLayout & CameraBoxManager (port of CameraBoxManager.swift)."""

from __future__ import annotations

import threading
from typing import Callable

import numpy as np

from ..models.camera_box import CameraBoxCorner, CameraBoxPlacement, CameraBoxSize
from .camera_hub import CameraHub, PersonSegmenter
from .settings_store import SettingsStore, shared_settings


class CameraBoxLayout:
    """Tracks live vs staged Camera Box placement and Program lock state."""

    def __init__(self, settings: SettingsStore | None = None) -> None:
        self.settings = settings or shared_settings()
        saved_place = CameraBoxPlacement.from_list(self.settings.get("box.place"))
        if saved_place is None:
            corner_raw = self.settings.get("box.corner")
            size_raw = self.settings.get("box.size")
            try:
                corner = CameraBoxCorner(corner_raw) if corner_raw else CameraBoxCorner.BOTTOM_RIGHT
            except ValueError:
                corner = CameraBoxCorner.BOTTOM_RIGHT
            try:
                size = CameraBoxSize(size_raw) if size_raw else CameraBoxSize.MEDIUM
            except ValueError:
                size = CameraBoxSize.MEDIUM
            saved_place = CameraBoxPlacement.from_corner_size(corner, size)

        self.live: CameraBoxPlacement = saved_place
        self.staged: CameraBoxPlacement | None = None
        self.program_unlocked: bool = False  # Always locked at launch
        self.on_change: list[Callable[[], None]] = []

    @property
    def preview_place(self) -> CameraBoxPlacement:
        return self.staged if self.staged is not None else self.live

    def arrange(self, place: CameraBoxPlacement) -> None:
        """Stage a new placement on Preview without moving Program."""
        self.staged = place
        self._save(place)
        self._notify()

    def set_everywhere(self, place: CameraBoxPlacement) -> None:
        """Immediately update both Program and Preview."""
        self.live = place
        self.staged = None
        self._save(place)
        self._notify()

    def take(self) -> None:
        """Promote staged Preview placement to Program on Cut/Fade."""
        if self.staged is not None:
            self.live = self.staged
            self.staged = None
            self._notify()

    def set_corner(self, corner: CameraBoxCorner) -> None:
        base = self.preview_place
        size_val = base.size
        p = CameraBoxPlacement.from_corner_size(corner, size_val or CameraBoxSize.MEDIUM)
        self.set_everywhere(CameraBoxPlacement(x=p.x, y=p.y, width=base.width))

    def set_size(self, size: CameraBoxSize) -> None:
        base = self.preview_place
        self.set_everywhere(CameraBoxPlacement(x=base.x, y=base.y, width=size.share))

    def _save(self, place: CameraBoxPlacement) -> None:
        self.settings.set("box.place", place.to_list())

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass


class CameraBoxManager:
    """Manages Camera Box PiP on/off state, camera acquisition, and person cutout."""

    def __init__(
        self,
        hub: CameraHub,
        resolve_main_camera: Callable[[], str | None],
        settings: SettingsStore | None = None,
    ) -> None:
        self.hub = hub
        self._resolve_main = resolve_main_camera
        self.settings = settings or shared_settings()
        self.layout = CameraBoxLayout(self.settings)

        self.is_on: bool = False  # Never persisted; always off at launch
        self.cut_out: bool = self.settings.get_bool("box.cutout", False)
        self.on_hall: bool = self.settings.get_bool("box.hall", False)
        self.chosen_camera_id: str | None = self.settings.get("box.camera")
        self._acquired_id: str | None = None
        self._segmenter: PersonSegmenter | None = None
        self._latest_cutout_rgba: np.ndarray | None = None
        self._lock = threading.Lock()
        self.on_change: list[Callable[[], None]] = []

    @property
    def wanted_camera_id(self) -> str | None:
        if self.chosen_camera_id is not None:
            if self.hub.device_by_id(self.chosen_camera_id) is not None:
                return self.chosen_camera_id
            # Fall back to main camera only if a legacy index-only "cam:N" ID was migrated
            if self.chosen_camera_id.startswith("cam:"):
                return self._resolve_main()
            # Never silently swap a user-chosen stable camera for another one
            return None
        return self._resolve_main()

    @property
    def active_camera_id(self) -> str | None:
        return self._acquired_id if self.is_on else None

    def set_on(self, value: bool) -> None:
        self.is_on = bool(value)
        self.reconcile()
        self._notify()

    def toggle(self) -> None:
        self.set_on(not self.is_on)

    def set_cut_out(self, value: bool) -> None:
        self.cut_out = bool(value)
        self.settings.set("box.cutout", self.cut_out)
        with self._lock:
            self._segmenter = PersonSegmenter() if self.cut_out else None
            self._latest_cutout_rgba = None
        self._notify()

    def set_on_hall(self, value: bool) -> None:
        self.on_hall = bool(value)
        self.settings.set("box.hall", self.on_hall)
        self._notify()

    def set_chosen_camera(self, cam_id: str | None) -> None:
        self.chosen_camera_id = cam_id
        self.settings.set("box.camera", cam_id)
        self.reconcile()
        self._notify()

    def reconcile(self) -> None:
        want = self.wanted_camera_id if self.is_on else None
        if want == self._acquired_id:
            return
        if self._acquired_id is not None:
            self.hub.remove_receiver(self._acquired_id, self._on_camera_frame)
            self.hub.release(self._acquired_id)
            self._acquired_id = None
        with self._lock:
            self._latest_cutout_rgba = None
            self._segmenter = PersonSegmenter() if self.cut_out else None
        if want is not None and self.hub.acquire(want):
            self._acquired_id = want
            self.hub.add_receiver(want, self._on_camera_frame)

    def _on_camera_frame(self, rgb: np.ndarray) -> None:
        if not self.cut_out:
            return
        with self._lock:
            if self._segmenter is None:
                self._segmenter = PersonSegmenter()
            seg = self._segmenter
        try:
            rgba = seg.segment_rgba(rgb)
            with self._lock:
                self._latest_cutout_rgba = rgba
        except Exception:
            pass

    def current_frame(self) -> tuple[np.ndarray | None, bool]:
        """Return (frame_rgb_or_rgba, is_cutout)."""
        if not self.is_on or not self._acquired_id:
            return (None, False)
        if self.cut_out:
            with self._lock:
                if self._latest_cutout_rgba is not None:
                    return (self._latest_cutout_rgba, True)
        rgb = self.hub.latest_frame(self._acquired_id)
        return (rgb, False)

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass
