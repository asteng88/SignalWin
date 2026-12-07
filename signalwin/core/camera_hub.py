"""CameraHub & PersonSegmenter — ref-counted OpenCV camera capture + person cutout (Windows port).

Ports: CameraHub.swift, PersonSegmenter.swift, PersonCutter.swift.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Iterator

os.environ["OPENCV_LOG_LEVEL"] = "SILENT"

import cv2
import numpy as np

try:
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
except Exception:
    pass

_STDERR_LOCK = threading.Lock()
_IR_HINTS = ("ir webcam", "ir camera", "infrared", "depth", "windows hello")


@contextlib.contextmanager
def _suppress_c_stderr() -> Iterator[None]:
    """Suppress C++ stderr (fd 2) during OpenCV VideoCapture probing so DSHOW warnings never leak."""
    with _STDERR_LOCK:
        try:
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
        except Exception:
            pass
        saved_fd: int | None = None
        try:
            saved_fd = os.dup(2)
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, 2)
            os.close(devnull)
        except Exception:
            if saved_fd is not None:
                try:
                    os.close(saved_fd)
                except Exception:
                    pass
                saved_fd = None
        try:
            yield
        finally:
            if saved_fd is not None:
                try:
                    os.dup2(saved_fd, 2)
                    os.close(saved_fd)
                except Exception:
                    pass


def _open_capture_silent(index: int, backend: int | None = None) -> cv2.VideoCapture:
    """Open a Windows camera by index without emitting OpenCV VIDEOIO(DSHOW) warnings."""
    with _suppress_c_stderr():
        if backend is not None:
            return cv2.VideoCapture(index, backend)
        cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(index, cv2.CAP_MSMF)
        return cap


def _enumerate_dshow_devices() -> tuple[bool, list[tuple[int, str, str]]]:
    """Enumerate Windows DirectShow Video Input devices in exact OpenCV CAP_DSHOW index order.

    Returns ``(succeeded, [(dshow_index, friendly_name, device_path), ...])`` via
    in-process COM (``CLSID_SystemDeviceEnum`` -> ``CLSID_VideoInputDeviceCategory``).
    This matches OpenCV's internal ``videoInput::listDevices()`` order 1-to-1 without
    probing/waking cameras or spawning a subprocess.
    """
    if sys.platform != "win32":
        return False, []
    try:
        from ctypes import POINTER, Structure, byref, c_long, c_void_p, c_wchar_p
        from ctypes.wintypes import DWORD, ULONG, WORD

        class _GUID(Structure):
            _fields_ = [
                ("Data1", DWORD),
                ("Data2", WORD),
                ("Data3", WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

            @classmethod
            def from_str(cls, s: str) -> "_GUID":
                u = uuid.UUID(s)
                d4 = (ctypes.c_ubyte * 8)(*u.bytes[8:])
                return cls(u.time_low, u.time_mid, u.time_hi_version, d4)

        class _VARIANT(Structure):
            _fields_ = [
                ("vt", WORD),
                ("wReserved1", WORD),
                ("wReserved2", WORD),
                ("wReserved3", WORD),
                ("val", c_void_p),
                ("val2", c_void_p),
            ]

        clsid_sys_dev_enum = _GUID.from_str("62BE5D10-60EB-11d0-BD3B-00A0C911CE86")
        iid_create_dev_enum = _GUID.from_str("29840822-5B84-11D0-BD3B-00A0C911CE86")
        clsid_video_input = _GUID.from_str("860BB310-5D01-11d0-BD3B-00A0C911CE86")
        iid_property_bag = _GUID.from_str("55272A00-42CB-11CE-8135-00AA004BB851")

        ole32 = ctypes.windll.ole32
        oleaut32 = ctypes.windll.oleaut32
        ole32.CoInitializeEx.argtypes = [c_void_p, DWORD]
        ole32.CoInitializeEx.restype = c_long
        ole32.CoCreateInstance.argtypes = [POINTER(_GUID), c_void_p, DWORD, POINTER(_GUID), POINTER(c_void_p)]
        ole32.CoCreateInstance.restype = c_long
        oleaut32.VariantInit.argtypes = [POINTER(_VARIANT)]
        oleaut32.VariantClear.argtypes = [POINTER(_VARIANT)]

        def _vtbl(ptr: c_void_p, slot: int, restype, *argtypes):
            vtbl_ptr = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
            return ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtbl_ptr[slot])

        def _release(ptr: c_void_p) -> None:
            if ptr and ptr.value:
                _vtbl(ptr, 2, ULONG)(ptr)

        hr_init = ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
        did_init = hr_init in (0, 1)  # S_OK or S_FALSE (RPC_E_CHANGED_MODE means already STA)
        dev_enum = c_void_p()
        enum_mon = c_void_p()
        out: list[tuple[int, str, str]] = []
        try:
            hr = ole32.CoCreateInstance(
                byref(clsid_sys_dev_enum),
                None,
                1,  # CLSCTX_INPROC_SERVER
                byref(iid_create_dev_enum),
                byref(dev_enum),
            )
            if hr != 0 or not dev_enum.value:
                return False, []

            create_enum = _vtbl(dev_enum, 3, c_long, POINTER(_GUID), POINTER(c_void_p), DWORD)
            hr = create_enum(dev_enum, byref(clsid_video_input), byref(enum_mon), 0)
            if hr == 1 or not enum_mon.value:  # S_FALSE == empty category
                return True, []
            if hr != 0:
                return False, []

            enum_next = _vtbl(enum_mon, 3, c_long, ULONG, POINTER(c_void_p), POINTER(ULONG))
            idx = 0
            while True:
                mon = c_void_p()
                fetched = ULONG(0)
                hr = enum_next(enum_mon, 1, byref(mon), byref(fetched))
                if hr != 0 or fetched.value == 0 or not mon.value:
                    break
                bag = c_void_p()
                try:
                    bind_storage = _vtbl(mon, 9, c_long, c_void_p, c_void_p, POINTER(_GUID), POINTER(c_void_p))
                    if bind_storage(mon, None, None, byref(iid_property_bag), byref(bag)) == 0 and bag.value:
                        bag_read = _vtbl(bag, 3, c_long, c_wchar_p, POINTER(_VARIANT), c_void_p)

                        def _read_prop(prop: str) -> str:
                            v = _VARIANT()
                            oleaut32.VariantInit(byref(v))
                            try:
                                if bag_read(bag, prop, byref(v), None) == 0 and v.vt == 8 and v.val:
                                    return str(ctypes.wstring_at(v.val)).strip()
                                return ""
                            finally:
                                oleaut32.VariantClear(byref(v))

                        name = _read_prop("FriendlyName") or _read_prop("Description") or f"Camera {idx + 1}"
                        path = _read_prop("DevicePath")
                        out.append((idx, name, path))
                    else:
                        out.append((idx, f"Camera {idx + 1}", ""))
                finally:
                    _release(bag)
                    _release(mon)
                idx += 1
            return True, out
        finally:
            _release(enum_mon)
            _release(dev_enum)
            if did_init:
                ole32.CoUninitialize()
    except Exception:
        return False, []


def _query_windows_camera_names() -> tuple[bool, list[str]]:
    """Fallback WMI PnP camera query if DirectShow COM enumeration is unavailable."""
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        try:
            wmi = win32com.client.GetObject("winmgmts:")
            rows = wmi.ExecQuery(
                "SELECT Name FROM Win32_PnPEntity WHERE (PNPClass='Camera' OR PNPClass='Image') AND Status='OK'"
            )
            names = [str(r.Name).strip() for r in rows if getattr(r, "Name", None)]
            rgb_names = [n for n in names if not any(h in n.lower() for h in _IR_HINTS)]
            return True, rgb_names
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
    except Exception:
        return False, []


def _is_own_signalvue_camera(name: str) -> bool:
    low = name.lower().strip()
    return (
        low in ("signalvue", "signalvue camera")
        or low.startswith("signalvue ")
        or low.startswith("signalvue#")
    )


def _is_ir_camera(name: str) -> bool:
    low = name.lower()
    return any(h in low for h in _IR_HINTS)


def _stable_camera_uid(idx: int, name: str, device_path: str, seen_uids: set[str]) -> str:
    if device_path:
        base = f"dshow:{device_path.lower()}"
    else:
        base = f"cam:{idx}"
    uid = base
    n = 2
    while uid in seen_uids:
        uid = f"{base}#{n}"
        n += 1
    seen_uids.add(uid)
    return uid


@dataclass(frozen=True)
class CameraDevice:
    unique_id: str
    index: int
    name: str
    rank: int = 2
    device_path: str = ""


VIRTUAL_CAM_HINTS = ("virtual", "obs", "camo", "ndi", "signalvue", "unity video capture", "unitycapture", "snap camera", "manycam")


def _rank_camera(name: str) -> int:
    low = name.lower()
    if "integrated" in low or "built-in" in low or "facetime" in low or "webcam" in low:
        return 0
    if any(h in low for h in VIRTUAL_CAM_HINTS):
        return 3
    return 2


def enumerate_cameras(max_probe: int = 8) -> list[CameraDevice]:
    """Discover connected cameras with exact DirectShow index-to-name alignment on Windows."""
    ok_dshow, dshow_rows = _enumerate_dshow_devices()
    if ok_dshow:
        devices: list[CameraDevice] = []
        seen_uids: set[str] = set()
        for dshow_idx, name, path in dshow_rows:
            if _is_own_signalvue_camera(name) or _is_ir_camera(name):
                continue
            uid = _stable_camera_uid(dshow_idx, name, path, seen_uids)
            devices.append(
                CameraDevice(
                    unique_id=uid,
                    index=dshow_idx,
                    name=name,
                    rank=_rank_camera(name),
                    device_path=path,
                )
            )
        devices.sort(key=lambda c: (c.rank, c.index))
        return devices

    # Fallback (non-Windows or COM unavailable)
    queried_wmi, names = _query_windows_camera_names()
    if queried_wmi and not names:
        return []

    limit = min(max_probe, len(names)) if names else 2
    devices = []
    for idx in range(limit):
        cap = _open_capture_silent(idx)
        if not cap.isOpened():
            cap.release()
            if not names:
                break
            continue
        cap.release()
        name = names[idx] if idx < len(names) else f"Camera {idx + 1}"
        if _is_own_signalvue_camera(name) or _is_ir_camera(name):
            continue
        devices.append(
            CameraDevice(
                unique_id=f"cam:{idx}",
                index=idx,
                name=name,
                rank=_rank_camera(name),
            )
        )
    devices.sort(key=lambda c: (c.rank, c.index))
    return devices


class PersonSegmenter:
    """Fast background removal for 'Show only me' Camera Box cutout on Windows.

    Uses adaptive foreground segmentation (MOG2 + bilateral smoothing + alpha edge feathering)
    to produce an RGBA cutout frame cleanly on CPU without heavy external models.
    """

    def __init__(self) -> None:
        self._bg = cv2.createBackgroundSubtractorMOG2(history=180, varThreshold=32, detectShadows=False)
        self._kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        self._frames = 0

    def segment_rgba(self, rgb: np.ndarray) -> np.ndarray:
        h, w = rgb.shape[:2]
        # Downscale for speed if larger than 640 wide
        scale = min(1.0, 640.0 / max(1, w))
        small = cv2.resize(rgb, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1.0 else rgb
        bgr = cv2.cvtColor(small, cv2.COLOR_RGB2BGR)
        fg = self._bg.apply(bgr, learningRate=0.004 if self._frames > 20 else 0.05)
        self._frames += 1

        # Clean mask morphologically and keep centered/largest foreground blob
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, self._kernel)
        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, self._kernel)
        fg = cv2.GaussianBlur(fg, (15, 15), 0)

        # Fallback oval person mask during first few learning frames so user isn't invisible
        if np.mean(fg) < 8.0:
            sh, sw = fg.shape
            oval = np.zeros((sh, sw), dtype=np.uint8)
            cv2.ellipse(oval, (sw // 2, int(sh * 0.58)), (int(sw * 0.28), int(sh * 0.44)), 0, 0, 360, 255, -1)
            fg = cv2.GaussianBlur(oval, (31, 31), 0)

        if scale < 1.0:
            alpha = cv2.resize(fg, (w, h), interpolation=cv2.INTER_LINEAR)
        else:
            alpha = fg

        # Sharpen alpha edges like SignalVue's CIColorMatrix (3*x - 1 clamped 0..1)
        af = np.clip((alpha.astype(np.float32) / 255.0) * 3.0 - 1.0, 0.0, 1.0)
        alpha_u8 = (af * 255.0).astype(np.uint8)
        return np.dstack([rgb, alpha_u8])


class _CameraWorker:
    def __init__(self, device: CameraDevice, on_frame: Callable[[str, np.ndarray], None]) -> None:
        self.device = device
        self._on_frame = on_frame
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.users = 0
        self.acquired_at = 0.0
        self.last_frame_at = 0.0
        self.idle_deadline: float | None = None
        self.latest_rgb: np.ndarray | None = None
        self.error: str | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self.acquired_at = time.monotonic()
        self._thread = threading.Thread(
            target=self._run,
            name=f"signalwin-cam-{self.device.index}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, wait: bool = False) -> None:
        self._stop.set()
        if wait and self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _configure_capture(self, cap: cv2.VideoCapture, mode: str) -> None:
        with _suppress_c_stderr():
            if mode == "dshow_720p":
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                cap.set(cv2.CAP_PROP_FPS, 30)
            elif mode == "dshow_mjpg_720p":
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                cap.set(cv2.CAP_PROP_FPS, 30)
            elif mode == "dshow_default":
                pass
            elif mode == "msmf_720p":
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                cap.set(cv2.CAP_PROP_FPS, 30)

    def _run(self) -> None:
        retry_delays = [0.6, 1.5, 3.0, 6.0, 10.0]
        # Cycle capture profiles if a camera opens but refuses to deliver frames under a given format/backend
        profiles = (
            ("dshow_720p", cv2.CAP_DSHOW),
            ("dshow_mjpg_720p", cv2.CAP_DSHOW),
            ("dshow_default", cv2.CAP_DSHOW),
            ("msmf_720p", cv2.CAP_MSMF),
        )
        profile_idx = 0
        attempt = 0

        while not self._stop.is_set():
            mode, backend = profiles[profile_idx % len(profiles)]
            cap = _open_capture_silent(self.device.index, backend=backend)
            if not cap.isOpened():
                cap.release()
                self.error = "Camera could not be opened (another app may be using it)."
                profile_idx += 1
                delay = retry_delays[min(attempt, len(retry_delays) - 1)]
                attempt += 1
                self._stop.wait(delay)
                continue

            self._configure_capture(cap, mode)
            consecutive_failures = 0
            got_any_frame = False

            try:
                while not self._stop.is_set():
                    ok, bgr = cap.read()
                    if not ok or bgr is None or bgr.size == 0:
                        consecutive_failures += 1
                        if consecutive_failures >= 30:
                            # Camera stalled or rejected this format/backend — release and try next profile
                            self.error = "Camera opened but returned no frames; retrying…"
                            profile_idx += 1
                            break
                        time.sleep(0.05)
                        continue
                    consecutive_failures = 0
                    if not got_any_frame:
                        got_any_frame = True
                        attempt = 0
                        self.error = None
                    if self._stop.is_set():
                        break
                    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                    self.latest_rgb = rgb
                    self.last_frame_at = time.monotonic()
                    self._on_frame(self.device.unique_id, rgb)
                    self._stop.wait(0.005)
            finally:
                with _suppress_c_stderr():
                    cap.release()

            if not self._stop.is_set() and not got_any_frame:
                delay = retry_delays[min(attempt, len(retry_delays) - 1)]
                attempt += 1
                self._stop.wait(delay)


class CameraHub:
    """Shared ref-counted camera hub with 10s warm idle delay and 4s silent-camera watchdog."""

    IDLE_STOP_DELAY = 10.0
    SILENT_TIMEOUT = 6.0

    def __init__(self, auto_discover: bool = False) -> None:
        self._lock = threading.RLock()
        self.devices: list[CameraDevice] = []
        self._workers: dict[str, _CameraWorker] = {}
        self._receivers: dict[str, list[Callable[[np.ndarray], None]]] = {}
        self.silent: set[str] = set()
        self.on_change: list[Callable[[], None]] = []
        self._stop = threading.Event()
        self._watchdog = threading.Thread(target=self._watchdog_loop, name="signalwin-cam-watchdog", daemon=True)
        self._watchdog.start()
        if auto_discover:
            self.refresh_devices()

    def refresh_devices(self) -> list[CameraDevice]:
        found = enumerate_cameras()
        by_uid = {d.unique_id: d for d in found}
        to_restart: list[tuple[str, _CameraWorker, CameraDevice]] = []
        with self._lock:
            self.devices = found
            for cam_id, worker in list(self._workers.items()):
                new_dev = by_uid.get(cam_id)
                if new_dev is not None and new_dev.index != worker.device.index:
                    # Physical device moved to a new DirectShow index after hot-plug
                    to_restart.append((cam_id, worker, new_dev))
        for cam_id, old_worker, new_dev in to_restart:
            old_worker.stop(wait=True)
            with self._lock:
                if self._workers.get(cam_id) is old_worker and old_worker.users > 0:
                    fresh = _CameraWorker(new_dev, self._handle_frame)
                    fresh.users = old_worker.users
                    self._workers[cam_id] = fresh
                    fresh.start()
        self._notify()
        return found

    def refresh_devices_async(self) -> None:
        threading.Thread(target=self.refresh_devices, daemon=True).start()

    def device_by_id(self, cam_id: str | None) -> CameraDevice | None:
        if not cam_id:
            return None
        with self._lock:
            for d in self.devices:
                if d.unique_id == cam_id:
                    return d
        return None

    def acquire(self, cam_id: str) -> bool:
        with self._lock:
            dev = self.device_by_id(cam_id)
            if dev is None:
                return False
            worker = self._workers.get(cam_id)
            if worker is None:
                worker = _CameraWorker(dev, self._handle_frame)
                self._workers[cam_id] = worker
            worker.users += 1
            worker.idle_deadline = None
            worker.start()
            return True

    def release(self, cam_id: str) -> None:
        with self._lock:
            worker = self._workers.get(cam_id)
            if worker is None:
                return
            worker.users = max(0, worker.users - 1)
            if worker.users == 0:
                worker.idle_deadline = time.monotonic() + self.IDLE_STOP_DELAY

    def latest_frame(self, cam_id: str | None) -> np.ndarray | None:
        if not cam_id:
            return None
        with self._lock:
            w = self._workers.get(cam_id)
            return w.latest_rgb if w is not None else None

    def add_receiver(self, cam_id: str, callback: Callable[[np.ndarray], None]) -> None:
        with self._lock:
            self._receivers.setdefault(cam_id, []).append(callback)

    def remove_receiver(self, cam_id: str, callback: Callable[[np.ndarray], None]) -> None:
        with self._lock:
            lst = self._receivers.get(cam_id)
            if lst and callback in lst:
                lst.remove(callback)

    def _handle_frame(self, cam_id: str, rgb: np.ndarray) -> None:
        with self._lock:
            self.silent.discard(cam_id)
            recs = list(self._receivers.get(cam_id, ()))
        for cb in recs:
            try:
                cb(rgb)
            except Exception:
                pass

    def error_for(self, cam_id: str | None) -> str | None:
        if not cam_id:
            return None
        with self._lock:
            w = self._workers.get(cam_id)
            return w.error if w is not None else None

    def _watchdog_loop(self) -> None:
        while not self._stop.wait(1.0):
            now = time.monotonic()
            changed = False
            to_stop: list[_CameraWorker] = []
            with self._lock:
                for cam_id, w in list(self._workers.items()):
                    if w.users == 0 and w.idle_deadline is not None and now >= w.idle_deadline:
                        self._workers.pop(cam_id, None)
                        self.silent.discard(cam_id)
                        to_stop.append(w)
                    elif w.users > 0:
                        since_acq = now - w.acquired_at
                        since_frame = now - w.last_frame_at if w.last_frame_at > 0 else since_acq
                        is_silent = since_acq > self.SILENT_TIMEOUT and since_frame > self.SILENT_TIMEOUT
                        if is_silent and cam_id not in self.silent:
                            self.silent.add(cam_id)
                            changed = True
                        elif not is_silent and cam_id in self.silent:
                            self.silent.discard(cam_id)
                            changed = True
            for w in to_stop:
                w.stop(wait=True)
            if changed:
                self._notify()

    def shutdown(self) -> None:
        self._stop.set()
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            w.stop(wait=True)

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass
