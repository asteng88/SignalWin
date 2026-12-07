"""Tests for bundled modernized Unity Capture virtual camera integration (Win11 MF + DirectShow + Linux V4L2)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pyvirtualcam

from signalwin.core.camera_hub import _rank_camera
from signalwin.core.driver_installer import _stage_bundled_unity_capture, bundled_unity_capture_dir
from signalwin.core.unitycapture_backend import (
    RET_WARNING_CAPTUREINACTIVE,
    UnityCaptureBackend,
    UnityCaptureSender,
    describe_installed_backends,
    find_native_library,
)
from signalwin.core.virtual_camera import VirtualCameraManager


def test_bundled_unity_capture_assets_present() -> None:
    root = bundled_unity_capture_dir()
    assert root.is_dir()
    expected = [
        "Install.bat",
        "Uninstall.bat",
        "UnityCaptureFilter64.dll",
        "UnityCaptureFilter32.dll",
        "UnityCaptureMFSource64.dll",
        "UnityCaptureMFSource32.dll",
        "UnityCaptureMFHost.exe",
        "UnityCapturePlugin.dll",
        "Linux/x86_64/libUnityCapturePlugin.so",
        "Linux/install_v4l2loopback.sh",
        "Linux/uninstall_v4l2loopback.sh",
    ]
    for rel in expected:
        assert (root / rel).is_file(), f"Missing bundled driver file: {rel}"


def test_pyvirtualcam_uses_modernized_unity_capture_backend() -> None:
    # Importing VirtualCameraManager registers UnityCaptureBackend as pyvirtualcam's 'unitycapture' backend
    assert VirtualCameraManager is not None
    assert pyvirtualcam.camera.BACKENDS.get("unitycapture") is UnityCaptureBackend


def test_native_plugin_rgb24_and_rgba8_roundtrip() -> None:
    lib_path = find_native_library()
    assert lib_path.is_file()

    rgb = np.zeros((720, 1280, 3), dtype=np.uint8)
    rgb[:360, :, 0] = 255
    rgb[360:, :, 1] = 255
    rgba = np.zeros((720, 1280, 4), dtype=np.uint8)
    rgba[:, :, 3] = 255

    # Use unused high cap slot 8 so we don't disturb any active camera on slot 0
    with UnityCaptureSender(cap_num=8) as sender:
        assert sender.send_rgb(rgb, flip_vertically=True) == RET_WARNING_CAPTUREINACTIVE
        assert sender.send_rgba(rgba, flip_vertically=True) == RET_WARNING_CAPTUREINACTIVE


def test_stage_bundled_unity_capture_to_temp_dir(tmp_path: Path) -> None:
    dest = tmp_path / "UnityCapture"
    install_bat = _stage_bundled_unity_capture(dest)
    assert install_bat is not None and install_bat.is_file()
    assert (dest / "Uninstall.bat").is_file()
    assert (dest / "UnityCaptureMFSource64.dll").is_file()
    assert (dest / "UnityCaptureMFHost.exe").is_file()
    assert (dest / "UnityCaptureFilter64.dll").is_file()


def test_describe_installed_backends() -> None:
    both = [
        (0, "Unity Video Capture (MF)", "media_foundation"),
        (0, "SignalVue", "directshow"),
    ]
    assert describe_installed_backends(both) == "SignalVue (Media Foundation + DirectShow)"
    assert describe_installed_backends([(0, "SignalVue", "media_foundation")]) == "SignalVue (Media Foundation)"
    assert describe_installed_backends([(0, "SignalVue", "directshow")]) == "SignalVue (DirectShow)"
    assert describe_installed_backends([(0, "Unity Video Capture (/dev/video10)", "v4l2loopback")]) == (
        "Unity Video Capture (/dev/video10) (V4L2)"
    )


def test_virtual_cameras_ranked_below_physical_webcams() -> None:
    assert _rank_camera("SignalVue") == 3
    assert _rank_camera("Unity Video Capture") == 3
    assert _rank_camera("Unity Video Capture (MF)") == 3
    assert _rank_camera("Integrated Webcam") == 0


def test_probe_backend_does_not_crash() -> None:
    ok, msg = VirtualCameraManager.probe_backend()
    assert isinstance(ok, bool)
    assert isinstance(msg, str) and len(msg) > 0
    assert "obs" not in msg.lower()
    if sys.platform == "win32":
        # Verify Windows 11 MF host CLI runs cleanly
        import subprocess

        host = bundled_unity_capture_dir() / "UnityCaptureMFHost.exe"
        proc = subprocess.run([str(host), "--status"], capture_output=True, text=True, timeout=10)
        assert "Media Foundation Virtual Camera API" in proc.stdout


def test_obs_installer_removed() -> None:
    import signalwin.core.driver_installer as di

    assert not hasattr(di, "install_obs_studio")
    assert not hasattr(di, "OBS_WINGET_ID")
    assert not hasattr(di, "OBS_DOWNLOAD_URL")


def test_elevated_batch_quoting_handles_spaces_and_quoted_name(tmp_path: Path) -> None:
    if sys.platform != "win32":
        return
    import subprocess
    from signalwin.core.driver_installer import _build_elevated_target

    spaced_dir = tmp_path / "Dir With Spaces"
    spaced_dir.mkdir()
    bat = spaced_dir / "Install.bat"
    bat.write_text("@echo off\necho OK:%1:%2:%~3\n", encoding="utf-8")
    log_file = spaced_dir / "out log.txt"

    lp_file, lp_params = _build_elevated_target(bat, '/s /name "SignalVue"', log_path=log_file)
    proc = subprocess.run(f'"{lp_file}" {lp_params}', capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert "OK:/s:/name:SignalVue" in log_file.read_text(encoding="utf-8")


def test_install_bat_preserves_script_dir_across_shift() -> None:
    bat_text = (bundled_unity_capture_dir() / "Install.bat").read_text(encoding="utf-8")
    assert 'set "UC_DIR=%~dp0"' in bat_text
    assert 'CD /D "%UC_DIR%"' in bat_text
    # Bare `shift` clobbers %0 in cmd.exe; every shift must be `shift /1`
    for line in bat_text.splitlines():
        assert line.strip().lower() != "shift", "Bare `shift` destroys %~dp0 in Install.bat"
