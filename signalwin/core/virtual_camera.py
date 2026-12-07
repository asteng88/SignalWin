"""VirtualCameraManager — Virtual camera output powered exclusively by bundled BugglesStudio / UnityCapture Modern (Win11 MF + DirectShow + Linux V4L2).

Port of VirtualCameraManager.swift.
"""

from __future__ import annotations

import threading
from enum import Enum
from typing import Callable

import numpy as np

from .awake_hold import AwakeHold, AwakeLevel
from .compositor import render_preview, render_program
from .media_manager import MediaManager
from .settings_store import SettingsStore, shared_settings
from .unitycapture_backend import (
    describe_installed_backends,
    detect_installed_cameras,
    register_with_pyvirtualcam,
)

try:
    import pyvirtualcam

    register_with_pyvirtualcam(replace_default=True)
except Exception:  # pragma: no cover
    pyvirtualcam = None  # type: ignore[assignment]


class VirtualCameraSource(str, Enum):
    OFF = "Off"
    PROGRAM = "Program"
    PREVIEW = "Preview"
    CAMERA_AND_MEDIA = "Camera + media"

    @classmethod
    def from_raw(cls, raw: str | None) -> "VirtualCameraSource":
        for s in cls:
            if s.value == raw:
                return s
        return cls.OFF


def _open_virtual_camera(width: int, height: int, fps: int):
    """Open pyvirtualcam Camera using SignalWin's bundled BugglesStudio / UnityCapture Modern backend."""
    if pyvirtualcam is None:
        raise RuntimeError("pyvirtualcam package is not installed.")
    return pyvirtualcam.Camera(width=width, height=height, fps=fps, backend="unitycapture")


class VirtualCameraManager:
    """Pumps 1280x720 @ 30fps RGB frames to the bundled SignalVue Virtual Camera (Media Foundation / DirectShow / V4L2)."""

    WIDTH = 1280
    HEIGHT = 720
    FPS = 30

    def __init__(self, media: MediaManager, settings: SettingsStore | None = None) -> None:
        self.media = media
        self.settings = settings or shared_settings()
        self.source: VirtualCameraSource = VirtualCameraSource.from_raw(self.settings.get("vcam.source"))
        self.is_sending: bool = False
        self.device_name: str = ""
        self.status: str = ""
        self.is_error: bool = False
        self.frame_tap: Callable[[np.ndarray], None] | None = None
        self.on_change: list[Callable[[], None]] = []

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._backdrop_cam_id: str | None = None

    @staticmethod
    def probe_backend() -> tuple[bool, str]:
        """Check whether the bundled SignalVue Virtual Camera driver (Media Foundation / DirectShow / V4L2) is installed and usable."""
        if pyvirtualcam is None:
            return (False, "pyvirtualcam package is not installed.")
        installed = detect_installed_cameras()
        if not installed:
            return (
                False,
                "SignalVue Virtual Camera driver is not installed. "
                "Click 'Install SignalVue Virtual Camera' in Settings → Camera & Microphone.",
            )
        try:
            with _open_virtual_camera(width=1280, height=720, fps=30) as cam:
                return (True, cam.device or describe_installed_backends(installed))
        except Exception as exc:
            return (
                False,
                f"SignalVue Virtual Camera could not open ({exc}). "
                "Try reinstalling in Settings → Camera & Microphone.",
            )

    def set_source(self, source: VirtualCameraSource) -> None:
        self.source = source
        self.settings.set("vcam.source", source.value)
        self.stop()
        if source is not VirtualCameraSource.OFF:
            self.start()
        else:
            self.status = ""
            self.is_error = False
            self._notify()

    def start(self) -> None:
        if self.source is VirtualCameraSource.OFF:
            return
        self.stop()
        if pyvirtualcam is None:
            self.is_error = True
            self.status = "pyvirtualcam is not available."
            self._notify()
            return

        if self.source is VirtualCameraSource.CAMERA_AND_MEDIA:
            cam_id = self.media.resolved_main_camera_id()
            if cam_id and self.media.hub.acquire(cam_id):
                self._backdrop_cam_id = cam_id

        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="signalwin-vcam", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self.is_sending = False
        if self._backdrop_cam_id is not None:
            self.media.hub.release(self._backdrop_cam_id)
            self._backdrop_cam_id = None
        AwakeHold.release("virtual_camera")
        self._notify()

    def _run(self) -> None:
        try:
            cam = _open_virtual_camera(width=self.WIDTH, height=self.HEIGHT, fps=self.FPS)
        except Exception as exc:
            self.is_sending = False
            self.is_error = True
            self.status = (
                f"Virtual camera unavailable: {exc}. "
                "Install the built-in SignalVue Virtual Camera in Settings -> Camera & Microphone."
            )
            self._notify()
            return

        self.is_sending = True
        self.is_error = False
        self.device_name = cam.device
        self.status = f"Sending {self.source.value} to “{cam.device}” (720p30)."
        AwakeHold.set("virtual_camera", AwakeLevel.DISPLAY)
        self._notify()

        try:
            with cam:
                while not self._stop.is_set():
                    if self.source is VirtualCameraSource.PREVIEW:
                        frame = render_preview(
                            self.media,
                            self.WIDTH,
                            self.HEIGHT,
                            scaling=self.media.call_scaling_mode,
                        )
                    elif self.source is VirtualCameraSource.CAMERA_AND_MEDIA:
                        frame = render_program(
                            self.media,
                            self.WIDTH,
                            self.HEIGHT,
                            scaling=self.media.call_scaling_mode,
                            hall=False,
                            camera_backdrop=True,
                        )
                    else:
                        frame = render_program(
                            self.media,
                            self.WIDTH,
                            self.HEIGHT,
                            scaling=self.media.call_scaling_mode,
                            hall=False,
                            camera_backdrop=False,
                        )

                    cam.send(frame)
                    tap = self.frame_tap
                    if tap is not None:
                        try:
                            tap(frame)
                        except Exception:
                            pass
                    cam.sleep_until_next_frame()
        except Exception as exc:
            self.is_error = True
            self.status = f"Virtual camera stopped: {exc}"
        finally:
            self.is_sending = False
            AwakeHold.release("virtual_camera")
            self._notify()

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass
