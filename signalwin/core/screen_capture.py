"""ScreenCapture & PointerTracker — Windows window/app/display capture & cursor highlight.

Ports: ScreenCapture.swift and PointerTracker.swift.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable

import mss
import numpy as np
from PIL import Image

from ..models.pointer_style import PointerGeometry
from ..models.screen_target import ScreenTarget, ScreenTargetKind

try:
    import win32api
    import win32con
    import win32gui
    import win32process
    import win32ui
except Exception:  # pragma: no cover
    win32api = win32con = win32gui = win32process = win32ui = None  # type: ignore[assignment]


@dataclass(frozen=True)
class WindowSnapshotInfo:
    hwnd: int
    title: str
    app_name: str
    exe_name: str
    pid: int
    rect: tuple[int, int, int, int]  # (x, y, w, h)
    is_minimized: bool
    thumbnail: Image.Image | None = None


@dataclass(frozen=True)
class DisplaySnapshotInfo:
    display_id: int
    name: str
    rect: tuple[int, int, int, int]
    thumbnail: Image.Image | None = None


def _process_exe_name(pid: int) -> tuple[str, str]:
    """Return (exe_lower, friendly_app_name) for a Windows PID."""
    if sys.platform != "win32":
        return ("", "App")
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ("", "App")
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = ctypes.c_uint32(512)
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            full = buf.value
            base = os.path.basename(full)
            stem = os.path.splitext(base)[0]
            return (base.lower(), stem)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return ("", "App")


def capture_window_rgb(hwnd: int) -> np.ndarray | None:
    """Capture a single Windows HWND into an RGB numpy array using PrintWindow (PW_RENDERFULLCONTENT)."""
    if sys.platform != "win32" or win32gui is None or win32ui is None:
        return None
    if not win32gui.IsWindow(hwnd) or win32gui.IsIconic(hwnd):
        return None
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w = right - left
        h = bottom - top
        if w <= 8 or h <= 8:
            return None

        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, w, h)
        save_dc.SelectObject(bitmap)
        try:
            # PW_RENDERFULLCONTENT (2) captures Chromium/Electron/DirectX windows cleanly
            res = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
            if res == 0:
                ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0)
            bmpinfo = bitmap.GetInfo()
            bmpstr = bitmap.GetBitmapBits(True)
            img = Image.frombuffer(
                "RGB",
                (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
                bmpstr,
                "raw",
                "BGRX",
                0,
                1,
            )
            return np.asarray(img, dtype=np.uint8)
        finally:
            win32gui.DeleteObject(bitmap.GetHandle())
            save_dc.DeleteDC()
            mfc_dc.DeleteDC()
            win32gui.ReleaseDC(hwnd, hwnd_dc)
    except Exception:
        return None


def list_capturable_windows(include_thumbnails: bool = True) -> list[WindowSnapshotInfo]:
    """Enumerate visible top-level windows, excluding SignalWin's own process."""
    if sys.platform != "win32" or win32gui is None:
        return []
    own_pid = os.getpid()
    results: list[WindowSnapshotInfo] = []

    def _cb(hwnd: int, _extra: object) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return True
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            return True
        if pid == own_pid:
            return True
        minimized = bool(win32gui.IsIconic(hwnd))
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w, h = right - left, bottom - top
        if not minimized and (w < 60 or h < 40):
            return True
        exe, app_name = _process_exe_name(pid)
        if exe in ("textinputhost.exe", "applicationframehost.exe") and not title:
            return True
        thumb: Image.Image | None = None
        if include_thumbnails and not minimized:
            arr = capture_window_rgb(hwnd)
            if arr is not None:
                im = Image.fromarray(arr)
                im.thumbnail((360, 202), Image.Resampling.BILINEAR)
                thumb = im
        results.append(
            WindowSnapshotInfo(
                hwnd=hwnd,
                title=title,
                app_name=app_name or title,
                exe_name=exe,
                pid=pid,
                rect=(left, top, max(0, w), max(0, h)),
                is_minimized=minimized,
                thumbnail=thumb,
            )
        )
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    # Put on-screen windows first, minimized after
    results.sort(key=lambda r: (1 if r.is_minimized else 0, r.app_name.lower(), r.title.lower()))
    return results


def list_capturable_displays(include_thumbnails: bool = True) -> list[DisplaySnapshotInfo]:
    """Enumerate displays via mss with optional preview thumbnails."""
    out: list[DisplaySnapshotInfo] = []
    try:
        with mss.MSS() as sct:
            for idx, mon in enumerate(sct.monitors[1:], start=1):
                rect = (int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"]))
                thumb: Image.Image | None = None
                if include_thumbnails:
                    try:
                        shot = sct.grab(mon)
                        im = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                        im.thumbnail((360, 202), Image.Resampling.BILINEAR)
                        thumb = im
                    except Exception:
                        pass
                out.append(
                    DisplaySnapshotInfo(
                        display_id=idx,
                        name=f"Display {idx}",
                        rect=rect,
                        thumbnail=thumb,
                    )
                )
    except Exception:
        pass
    return out


class ScreenCaptureState(Enum):
    IDLE = "idle"
    WAITING = "waiting"
    PAUSED = "paused"
    LIVE = "live"
    ERROR = "error"


@dataclass
class ClickRipple:
    x: float  # normalized 0..1
    y: float  # normalized 0..1
    right: bool
    started_at: float


class PointerTracker:
    """Thread-safe Windows cursor & left/right click tracker normalized to captured region."""

    RIPPLE_TTL = 0.65

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.position: tuple[float, float] | None = None  # normalized 0..1
        self.last_move_at: float = 0.0
        self.ripples: list[ClickRipple] = []
        self._prev_left = False
        self._prev_right = False

    def note_activity(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            self.last_move_at = ts

    def clear_ripples(self) -> None:
        with self._lock:
            self.ripples.clear()

    def reset_position(self) -> None:
        with self._lock:
            self.position = None

    def snapshot(self, now: float | None = None) -> tuple[tuple[float, float] | None, float, tuple[ClickRipple, ...]]:
        ts = time.monotonic() if now is None else now
        with self._lock:
            if self.ripples:
                self.ripples = [r for r in self.ripples if ts - r.started_at < self.RIPPLE_TTL]
            return (self.position, self.last_move_at, tuple(self.ripples))

    def poll(
        self,
        region: tuple[int, int, int, int],
        *,
        record_clicks: bool = True,
        now: float | None = None,
        cursor_pos: tuple[int, int] | None = None,
        left_down: bool | None = None,
        right_down: bool | None = None,
    ) -> None:
        ts = time.monotonic() if now is None else now
        if cursor_pos is None or left_down is None or right_down is None:
            if sys.platform != "win32" or win32api is None or win32con is None:
                return
            try:
                if cursor_pos is None:
                    cursor_pos = win32api.GetCursorPos()
                if left_down is None:
                    left_down = bool(win32api.GetAsyncKeyState(win32con.VK_LBUTTON) & 0x8000)
                if right_down is None:
                    right_down = bool(win32api.GetAsyncKeyState(win32con.VK_RBUTTON) & 0x8000)
            except Exception:
                return

        px, py = cursor_pos
        rx, ry, rw, rh = region
        norm = PointerGeometry.normalize(px, py, rx, ry, rw, rh)
        with self._lock:
            self.ripples = [r for r in self.ripples if ts - r.started_at < self.RIPPLE_TTL]
            if norm != self.position:
                self.position = norm
                if norm is not None:
                    self.last_move_at = ts

            if record_clicks and norm is not None:
                if left_down and not self._prev_left:
                    self.ripples.append(ClickRipple(norm[0], norm[1], False, ts))
                    self.last_move_at = ts
                if right_down and not self._prev_right:
                    self.ripples.append(ClickRipple(norm[0], norm[1], True, ts))
                    self.last_move_at = ts
            self._prev_left = bool(left_down)
            self._prev_right = bool(right_down)


class ScreenCapture:
    """Live 30fps Windows capture for a window, app, or display ScreenTarget."""

    FPS = 30.0
    POINTER_FPS = 90.0

    def __init__(self, target: ScreenTarget, on_state: Callable[[ScreenCaptureState, str | None], None] | None = None) -> None:
        self.target = target
        self._on_state = on_state
        self.state: ScreenCaptureState = ScreenCaptureState.IDLE
        self.message: str | None = None
        self.latest_rgb: np.ndarray | None = None
        self.capture_region: tuple[int, int, int, int] = (0, 0, 0, 0)
        self.pointer = PointerTracker()
        self._bound_hwnd: int | None = target.window_id
        self._bound_title: str | None = target.window_title
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pointer_thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._set_state(ScreenCaptureState.WAITING, f"Waiting for {self.target.cue_name}…")
        self._thread = threading.Thread(target=self._run, name="signalwin-screen", daemon=True)
        self._thread.start()
        self._pointer_thread = threading.Thread(target=self._run_pointer, name="signalwin-pointer", daemon=True)
        self._pointer_thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if self._pointer_thread is not None and self._pointer_thread.is_alive():
            self._pointer_thread.join(timeout=0.5)
        self._thread = None
        self._pointer_thread = None
        self.pointer.reset_position()
        self.pointer.clear_ripples()
        self._set_state(ScreenCaptureState.IDLE, None)

    def _run_pointer(self) -> None:
        """Poll cursor & clicks at ~90Hz independently of frame capture latency."""
        interval = 1.0 / self.POINTER_FPS
        prev_on = bool(self.target.pointer_on)
        while not self._stop.is_set():
            t0 = time.monotonic()
            is_on = bool(self.target.pointer_on)
            if is_on != prev_on:
                if is_on:
                    self.pointer.note_activity(t0)
                else:
                    self.pointer.clear_ripples()
                prev_on = is_on

            with self._lock:
                live = self.state is ScreenCaptureState.LIVE
                region = self.capture_region

            if live and region[2] > 0 and region[3] > 0:
                self.pointer.poll(region, record_clicks=is_on, now=t0)
            else:
                self.pointer.reset_position()

            rem = interval - (time.monotonic() - t0)
            if rem > 0:
                self._stop.wait(rem)

    def _set_state(self, state: ScreenCaptureState, message: str | None) -> None:
        if state == self.state and message == self.message:
            return
        self.state = state
        self.message = message
        if self._on_state is not None:
            try:
                self._on_state(state, message)
            except Exception:
                pass

    def _resolve_window(self) -> tuple[int | None, str | None]:
        """Resolve HWND faithfully following SignalVue's privacy-safe matching rules."""
        if sys.platform != "win32" or win32gui is None:
            return (None, "Window capture requires Windows.")
        if self._bound_hwnd and win32gui.IsWindow(self._bound_hwnd) and win32gui.IsWindowVisible(self._bound_hwnd):
            if win32gui.IsIconic(self._bound_hwnd):
                return (None, f"“{self.target.cue_name}” is minimized.")
            new_title = win32gui.GetWindowText(self._bound_hwnd).strip()
            if new_title:
                self._bound_title = new_title
            return (self._bound_hwnd, None)

        windows = list_capturable_windows(include_thumbnails=False)
        if self.target.kind is ScreenTargetKind.APP:
            matches = [w for w in windows if self.target.bundle_id and w.exe_name == self.target.bundle_id.lower()]
            visible = [w for w in matches if not w.is_minimized]
            if visible:
                self._bound_hwnd = visible[0].hwnd
                return (visible[0].hwnd, None)
            if matches:
                return (None, f"“{self.target.cue_name}” is minimized.")
            return (None, f"Waiting for {self.target.cue_name} to open…")

        # Window target: exact title + exe match; never silently switch to an unrelated private window
        want_title = self._bound_title or self.target.window_title
        candidates = [
            w
            for w in windows
            if (not self.target.bundle_id or w.exe_name == self.target.bundle_id.lower())
            and (want_title is None or w.title == want_title)
        ]
        if len(candidates) == 1:
            w = candidates[0]
            if w.is_minimized:
                return (None, f"“{self.target.cue_name}” is minimized.")
            self._bound_hwnd = w.hwnd
            return (w.hwnd, None)
        if len(candidates) > 1:
            return (None, "Multiple windows share that title. Pick the window again from Screen.")
        return (None, f"Waiting for “{self.target.cue_name}”…")

    def _apply_crop(self, rgb: np.ndarray, base_rect: tuple[int, int, int, int]) -> tuple[np.ndarray, tuple[int, int, int, int]]:
        crop = self.target.crop_value
        h, w = rgb.shape[:2]
        if crop.is_empty:
            return (rgb, base_rect)
        cx, cy, cw, ch = crop.kept(float(w), float(h))
        x0, y0 = int(round(cx)), int(round(cy))
        x1, y1 = min(w, x0 + int(round(cw))), min(h, y0 + int(round(ch)))
        if x1 <= x0 or y1 <= y0:
            return (rgb, base_rect)
        cropped = np.ascontiguousarray(rgb[y0:y1, x0:x1])
        rx, ry, rw, rh = base_rect
        sx = (rw / float(w)) if w > 0 else 1.0
        sy = (rh / float(h)) if h > 0 else 1.0
        return (
            cropped,
            (
                rx + int(round(x0 * sx)),
                ry + int(round(y0 * sy)),
                max(1, int(round((x1 - x0) * sx))),
                max(1, int(round((y1 - y0) * sy))),
            ),
        )

    def _run(self) -> None:
        interval = 1.0 / self.FPS
        with mss.MSS() as sct:
            while not self._stop.is_set():
                t0 = time.monotonic()
                try:
                    if self.target.kind is ScreenTargetKind.DISPLAY:
                        idx = self.target.display_id or 1
                        if idx < 1 or idx >= len(sct.monitors):
                            self._set_state(ScreenCaptureState.WAITING, "Display not connected.")
                            self._stop.wait(0.5)
                            continue
                        mon = sct.monitors[idx]
                        shot = sct.grab(mon)
                        im = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                        rgb = np.asarray(im, dtype=np.uint8)
                        base_rect = (int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"]))
                        rgb, region = self._apply_crop(rgb, base_rect)
                        with self._lock:
                            self.latest_rgb = rgb
                            self.capture_region = region
                        self._set_state(ScreenCaptureState.LIVE, None)
                    else:
                        hwnd, wait_msg = self._resolve_window()
                        if hwnd is None:
                            with self._lock:
                                self.latest_rgb = None
                            self._set_state(ScreenCaptureState.PAUSED, wait_msg)
                            self._stop.wait(0.25)
                            continue
                        rgb = capture_window_rgb(hwnd)
                        if rgb is None:
                            self._set_state(ScreenCaptureState.PAUSED, f"Waiting for “{self.target.cue_name}”…")
                            self._stop.wait(0.25)
                            continue
                        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                        base_rect = (left, top, right - left, bottom - top)
                        rgb, region = self._apply_crop(rgb, base_rect)
                        with self._lock:
                            self.latest_rgb = rgb
                            self.capture_region = region
                        self._set_state(ScreenCaptureState.LIVE, None)
                except Exception as exc:
                    self._set_state(ScreenCaptureState.ERROR, str(exc))
                    self._stop.wait(0.5)
                    continue

                elapsed = time.monotonic() - t0
                rem = interval - elapsed
                if rem > 0:
                    self._stop.wait(rem)
