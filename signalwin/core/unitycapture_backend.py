"""SignalWin built-in UnityCapture Modern backend (Windows 11 Media Foundation, DirectShow & Linux V4L2).

Copyright (c) 2026 UnityCapture Modern Contributors (zlib License; see assets/Drivers/UnityCapture/LICENSE.md).
Derived from schellingb/UnityCapture (Copyright (c) 2018 Bernhard Schelling) and mrayy/UnityCam (Copyright (c) 2016 MHD Yamen Saraiji).

Bridges Python/pyvirtualcam directly to the bundled modernized `UnityCapturePlugin.dll`
(Windows) and `libUnityCapturePlugin.so` (Linux) via `ctypes`:
- Supports Windows 11 Media Foundation (`UnityCaptureMFSource64.dll` in Session 0 FrameServer:
  Microsoft Teams, Windows Camera, Chrome, Edge, Zoom)
- Supports Windows 10/11 DirectShow (`UnityCaptureFilter64.dll`: OBS, legacy DirectShow apps)
- Supports Linux `v4l2loopback` / PipeWire-V4L2 (`libUnityCapturePlugin.so`)
- Zero-copy 3-channel RGB24 (`FORMAT_RGB8 = 3`) & 4-channel RGBA8 (`FORMAT_UINT8 = 0`)
- Leak-free native handle & memory lifecycle
"""

from __future__ import annotations

import ctypes
import os
import platform
import struct
import sys
from pathlib import Path
from typing import Optional

import numpy as np

from .settings_store import app_data_root, assets_root

# Native format enum matching Source/shared.inl & Source/Linux/UnityCaptureLinux.c
FORMAT_RGBA8 = 0
FORMAT_FP16_GAMMA = 1
FORMAT_FP16_LINEAR = 2
FORMAT_RGB8 = 3

RESIZEMODE_DISABLED = 0
RESIZEMODE_LINEAR = 1

MIRRORMODE_DISABLED = 0
MIRRORMODE_HORIZONTALLY = 1

# Return codes from UnityCapturePlugin
RET_SUCCESS = 0
RET_WARNING_FRAMESKIP = 1
RET_WARNING_CAPTUREINACTIVE = 2
RET_ERROR_UNSUPPORTEDGRAPHICSDEVICE = 100
RET_ERROR_PARAMETER = 101
RET_ERROR_TOOLARGERESOLUTION = 102
RET_ERROR_TEXTUREFORMAT = 103
RET_ERROR_READTEXTURE = 104

_DS_VIDEO_INPUT_CATEGORY = "{860BB310-5D01-11D0-BD3B-00A0C911CE86}"
_DS_CLSID_BASE_FMT = "{{5C2CD55C-92AD-4999-8666-912BD3E700{:02X}}}"
_MF_CLSID_BASE_FMT = "{{5C2CD55C-92AD-4999-8666-912BD3E710{:02X}}}"


def _encode_fourcc(code: str) -> int:
    return struct.unpack("<I", code.encode("ascii"))[0]


_FOURCC_RGB = _encode_fourcc("raw ")
_FOURCC_BGR = _encode_fourcc("24BG")
_FOURCC_RGBA = _encode_fourcc("ABGR")


def find_native_library(explicit_path: str | Path | None = None) -> Path:
    """Locate bundled UnityCapturePlugin.dll (Windows) or libUnityCapturePlugin.so (Linux)."""
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))

    env_path = os.environ.get("UNITY_CAPTURE_PLUGIN_PATH")
    if env_path:
        candidates.append(Path(env_path))

    bundled_dir = assets_root() / "Drivers" / "UnityCapture"
    installed_dir = app_data_root() / "Drivers" / "UnityCapture"

    if sys.platform == "win32":
        dll_name = "UnityCapturePlugin.dll"
        candidates.extend([
            bundled_dir / dll_name,
            installed_dir / dll_name,
        ])
    elif sys.platform.startswith("linux"):
        arch = platform.machine() or "x86_64"
        so_name = "libUnityCapturePlugin.so"
        candidates.extend([
            bundled_dir / "Linux" / arch / so_name,
            installed_dir / "Linux" / arch / so_name,
        ])

    for path in candidates:
        if path.is_file():
            return path

    searched = "\n  ".join(str(c) for c in candidates)
    raise FileNotFoundError(f"Could not locate bundled UnityCapture native library. Searched:\n  {searched}")


def detect_installed_cameras(max_devices: int = 10) -> list[tuple[int, str, str]]:
    """Return list of `(cap_num, friendly_name, backend_kind)` for installed UnityCapture cameras."""
    found: list[tuple[int, str, str]] = []

    if sys.platform == "win32":
        import winreg

        for i in range(max_devices):
            # 1. Check Windows 11 Media Foundation COM source registration
            mf_clsid = _MF_CLSID_BASE_FMT.format(i)
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"SOFTWARE\\Classes\\CLSID\\{mf_clsid}") as key:
                    val, _ = winreg.QueryValueEx(key, None)
                    default_name = "SignalVue" if i == 0 else f"SignalVue #{i + 1}"
                    found.append((i, str(val or default_name), "media_foundation"))
            except OSError:
                pass

            # 2. Check DirectShow Video Input Device Category registration
            ds_last_byte = 0x10 if i == 0 else (0x10 + 1 + i)
            ds_clsid = _DS_CLSID_BASE_FMT.format(ds_last_byte)
            reg_path = f"SOFTWARE\\Classes\\CLSID\\{_DS_VIDEO_INPUT_CATEGORY}\\Instance\\{ds_clsid}"
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path) as key:
                    val, _ = winreg.QueryValueEx(key, "FriendlyName")
                    default_name = "Unity Video Capture" if i == 0 else f"Unity Video Capture #{i + 1}"
                    found.append((i, str(val or default_name), "directshow"))
            except OSError:
                pass

    elif sys.platform.startswith("linux"):
        v4l_sys = Path("/sys/class/video4linux")
        if v4l_sys.is_dir():
            idx = 0
            for entry in sorted(v4l_sys.iterdir()):
                name_file = entry / "name"
                if name_file.is_file():
                    try:
                        label = name_file.read_text(encoding="utf-8", errors="ignore").strip()
                    except OSError:
                        continue
                    low = label.lower()
                    if "unity" in low or "loopback" in low or "signalvue" in low:
                        found.append((idx, f"{label} (/dev/{entry.name})", "v4l2loopback"))
                        idx += 1

    return found


def describe_installed_backends(installed: list[tuple[int, str, str]] | None = None) -> str:
    """Return a concise human-readable label like 'SignalVue (Win11 Media Foundation + DirectShow)'."""
    rows = detect_installed_cameras() if installed is None else installed
    if not rows:
        return ""
    # Prefer DirectShow friendly name when it was customized (e.g. "SignalVue") since COM CLSID
    # keeps its default registration name while MFCreateVirtualCamera uses the custom friendly name.
    ds_names = [name for _, name, kind in rows if kind == "directshow"]
    mf_names = [name for _, name, kind in rows if kind == "media_foundation"]
    v4l_names = [name for _, name, kind in rows if kind == "v4l2loopback"]

    display_name = (ds_names[0] if ds_names else (mf_names[0] if mf_names else (v4l_names[0] if v4l_names else rows[0][1])))

    kinds = {kind for _, _, kind in rows}
    if "media_foundation" in kinds and "directshow" in kinds:
        return f"{display_name} (Media Foundation + DirectShow)"
    if "media_foundation" in kinds:
        return f"{display_name} (Media Foundation)"
    if "directshow" in kinds:
        return f"{display_name} (DirectShow)"
    if "v4l2loopback" in kinds:
        return f"{display_name} (V4L2)"
    return display_name


class _NativeBinding:
    def __init__(self, lib_path: Path) -> None:
        self.lib_path = lib_path
        self.lib = ctypes.CDLL(str(lib_path))

        self.lib.CaptureCreateInstance.argtypes = [ctypes.c_int]
        self.lib.CaptureCreateInstance.restype = ctypes.c_void_p

        self.lib.CaptureDeleteInstance.argtypes = [ctypes.c_void_p]
        self.lib.CaptureDeleteInstance.restype = None

        self.lib.CaptureIsReady.argtypes = [ctypes.c_void_p]
        self.lib.CaptureIsReady.restype = ctypes.c_bool

        self.lib.CaptureSendBuffer.argtypes = [
            ctypes.c_void_p,  # instance
            ctypes.c_void_p,  # DataPtr
            ctypes.c_int,     # Width
            ctypes.c_int,     # Height
            ctypes.c_int,     # StridePixels
            ctypes.c_int,     # DataSize
            ctypes.c_int,     # Format
            ctypes.c_int,     # Timeout
            ctypes.c_int,     # ResizeMode
            ctypes.c_int,     # MirrorMode
            ctypes.c_bool,    # FlipVertically
        ]
        self.lib.CaptureSendBuffer.restype = ctypes.c_int

        self.lib.CaptureIsMediaFoundationSupported.argtypes = []
        self.lib.CaptureIsMediaFoundationSupported.restype = ctypes.c_bool

        self.lib.CaptureStartMediaFoundationCamera.argtypes = [ctypes.c_int, ctypes.c_wchar_p]
        self.lib.CaptureStartMediaFoundationCamera.restype = ctypes.c_int

        self.lib.CaptureStopMediaFoundationCamera.argtypes = [ctypes.c_int]
        self.lib.CaptureStopMediaFoundationCamera.restype = None

        if sys.platform.startswith("linux"):
            self.lib.CaptureSetLinuxDevicePath.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            self.lib.CaptureSetLinuxDevicePath.restype = ctypes.c_bool
            self.lib.CaptureGetLinuxDevicePath.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
            self.lib.CaptureGetLinuxDevicePath.restype = ctypes.c_int


_CACHED_BINDING: Optional[_NativeBinding] = None


def _get_binding(plugin_path: str | Path | None = None) -> _NativeBinding:
    global _CACHED_BINDING
    if plugin_path is not None:
        return _NativeBinding(find_native_library(plugin_path))
    if _CACHED_BINDING is None:
        _CACHED_BINDING = _NativeBinding(find_native_library())
    return _CACHED_BINDING


class UnityCaptureSender:
    """Direct, leak-free Python sender to UnityCapture (Media Foundation, DirectShow, and Linux V4L2)."""

    def __init__(
        self,
        cap_num: int = 0,
        *,
        plugin_path: str | Path | None = None,
        timeout_ms: int = 1000,
        resize_mode: int = RESIZEMODE_LINEAR,
        mirror_mode: int = MIRRORMODE_DISABLED,
        auto_start_mf: bool = False,
        mf_friendly_name: str = "SignalVue",
        linux_device_path: str | None = None,
    ) -> None:
        self._binding = _get_binding(plugin_path)
        self._cap_num = int(cap_num)
        self._timeout_ms = int(timeout_ms)
        self._resize_mode = int(resize_mode)
        self._mirror_mode = int(mirror_mode)
        self._started_mf = False

        self._inst = self._binding.lib.CaptureCreateInstance(self._cap_num)
        if not self._inst:
            raise RuntimeError("CaptureCreateInstance failed.")

        if sys.platform.startswith("linux") and linux_device_path:
            self._binding.lib.CaptureSetLinuxDevicePath(self._inst, linux_device_path.encode("utf-8"))

        if auto_start_mf and sys.platform == "win32" and self._binding.lib.CaptureIsMediaFoundationSupported():
            hr = self._binding.lib.CaptureStartMediaFoundationCamera(self._cap_num, mf_friendly_name)
            self._started_mf = hr >= 0

    def is_ready(self) -> bool:
        return bool(self._inst and self._binding.lib.CaptureIsReady(self._inst))

    def send_rgb(self, frame: np.ndarray, *, flip_vertically: bool = True) -> int:
        """Send a `(H, W, 3)` uint8 top-down RGB numpy array with zero intermediate Python copy."""
        if not self._inst:
            raise RuntimeError("UnityCaptureSender is closed.")
        arr = np.ascontiguousarray(frame, dtype=np.uint8)
        if arr.ndim != 3 or arr.shape[2] != 3:
            raise ValueError(f"Expected (H, W, 3) RGB uint8 frame, got {arr.shape}")
        h, w, _ = arr.shape
        return int(
            self._binding.lib.CaptureSendBuffer(
                self._inst,
                ctypes.c_void_p(arr.ctypes.data),
                w,
                h,
                w,
                arr.nbytes,
                FORMAT_RGB8,
                self._timeout_ms,
                self._resize_mode,
                self._mirror_mode,
                flip_vertically,
            )
        )

    def send_rgba(self, frame: np.ndarray, *, flip_vertically: bool = True) -> int:
        """Send a `(H, W, 4)` uint8 top-down RGBA numpy array with zero intermediate Python copy."""
        if not self._inst:
            raise RuntimeError("UnityCaptureSender is closed.")
        arr = np.ascontiguousarray(frame, dtype=np.uint8)
        if arr.ndim != 3 or arr.shape[2] != 4:
            raise ValueError(f"Expected (H, W, 4) RGBA uint8 frame, got {arr.shape}")
        h, w, _ = arr.shape
        return int(
            self._binding.lib.CaptureSendBuffer(
                self._inst,
                ctypes.c_void_p(arr.ctypes.data),
                w,
                h,
                w,
                arr.nbytes,
                FORMAT_RGBA8,
                self._timeout_ms,
                self._resize_mode,
                self._mirror_mode,
                flip_vertically,
            )
        )

    def close(self) -> None:
        if self._started_mf:
            try:
                self._binding.lib.CaptureStopMediaFoundationCamera(self._cap_num)
            finally:
                self._started_mf = False
        if self._inst:
            self._binding.lib.CaptureDeleteInstance(self._inst)
            self._inst = None

    def __enter__(self) -> "UnityCaptureSender":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()


class UnityCaptureBackend:
    """pyvirtualcam.Backend powered by SignalWin's bundled modernized UnityCapturePlugin."""

    def __init__(
        self,
        *,
        width: int,
        height: int,
        fps: float,
        fourcc: int,
        device: Optional[str],
        cap_num: Optional[int] = None,
        plugin_path: str | Path | None = None,
        auto_start_mf: bool = False,
        **kw: object,
    ) -> None:
        del fps, kw
        if fourcc not in (_FOURCC_RGB, _FOURCC_RGBA, _FOURCC_BGR):
            raise ValueError(
                "UnityCaptureBackend supports PixelFormat.RGB, PixelFormat.RGBA, and PixelFormat.BGR."
            )

        installed = detect_installed_cameras()
        if not installed and not auto_start_mf and not (sys.platform.startswith("linux") and device):
            raise RuntimeError(
                "SignalVue Virtual Camera driver is not installed. "
                "Open Settings -> Camera & Microphone and click 'Install SignalVue Virtual Camera'."
            )

        selected_cap = 0 if cap_num is None else int(cap_num)
        selected_name = device or describe_installed_backends(installed) or "SignalVue"
        linux_path: str | None = None

        if device and installed:
            matched = [row for row in installed if row[1].lower() == device.lower() or device.lower() in row[1].lower()]
            if matched:
                selected_cap = matched[0][0]
                selected_name = matched[0][1]
            elif sys.platform.startswith("linux") and device.startswith("/dev/"):
                linux_path = device
            elif not auto_start_mf:
                raise RuntimeError(f"Virtual camera '{device}' not found. Available: {[r[1] for r in installed]}")

        self._width = int(width)
        self._height = int(height)
        self._fourcc = fourcc
        self._device_name = selected_name
        self._sender = UnityCaptureSender(
            cap_num=selected_cap,
            plugin_path=plugin_path,
            auto_start_mf=auto_start_mf,
            mf_friendly_name=selected_name,
            linux_device_path=linux_path,
        )

    def close(self) -> None:
        self._sender.close()

    def send(self, frame: np.ndarray) -> None:
        if self._fourcc == _FOURCC_RGB:
            img = frame.reshape((self._height, self._width, 3))
            self._sender.send_rgb(img, flip_vertically=True)
        elif self._fourcc == _FOURCC_RGBA:
            img = frame.reshape((self._height, self._width, 4))
            self._sender.send_rgba(img, flip_vertically=True)
        elif self._fourcc == _FOURCC_BGR:
            img = np.ascontiguousarray(frame.reshape((self._height, self._width, 3))[:, :, ::-1])
            self._sender.send_rgb(img, flip_vertically=True)

    def device(self) -> str:
        return self._device_name

    def native_fourcc(self) -> Optional[int]:
        return _FOURCC_RGB


def register_with_pyvirtualcam(*, replace_default: bool = True) -> bool:
    """Register UnityCaptureBackend with pyvirtualcam (returns True on success)."""
    try:
        import pyvirtualcam
    except Exception:
        return False

    name = "unitycapture" if replace_default else "unitycapture_modern"
    pyvirtualcam.register_backend(name, UnityCaptureBackend)
    return True
