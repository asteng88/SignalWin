"""Driver & app installer helpers for bundled SignalVue Virtual Camera (BugglesStudio / UnityCapture Modern MF + DirectShow / Linux V4L2), VB-Cable, and VoiceMeeter."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import urllib.request
import webbrowser
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .settings_store import app_data_root, assets_root
from .unitycapture_backend import detect_installed_cameras

SIGNALVUE_VCAM_NAME = "SignalVue"

VBCABLE_ZIP_URLS = (
    "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip",
    "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack43.zip",
)
VBCABLE_PAGE_URL = "https://vb-audio.com/Cable/"

VOICEMEETER_WINGET_ID = "VB-Audio.Voicemeeter"
VOICEMEETER_PAGE_URL = "https://vb-audio.com/Voicemeeter/"

USER_AGENT = "SignalWin/0.1 (Windows)"


@dataclass(frozen=True)
class InstallResult:
    ok: bool
    message: str
    opened_browser: bool = False


def drivers_root() -> Path:
    d = app_data_root() / "Drivers"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bundled_unity_capture_dir() -> Path:
    return assets_root() / "Drivers" / "UnityCapture"


def unity_capture_install_dir() -> Path:
    return drivers_root() / "UnityCapture"


def unity_capture_uninstall_script() -> Path | None:
    if sys.platform.startswith("linux"):
        linux_script = bundled_unity_capture_dir() / "Linux" / "uninstall_v4l2loopback.sh"
        return linux_script if linux_script.is_file() else None

    root = unity_capture_install_dir()
    if root.is_dir():
        found = next(root.rglob("Uninstall.bat"), None)
        if found is not None:
            return found

    if detect_installed_cameras():
        bundled = bundled_unity_capture_dir() / "Uninstall.bat"
        if bundled.is_file():
            return bundled
    return None


def has_winget() -> bool:
    return shutil.which("winget") is not None


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("fMask", ctypes.c_uint32),
        ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p),
        ("lpFile", ctypes.c_wchar_p),
        ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.c_wchar_p),
        ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_uint32),
        ("hIconOrMonitor", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


def _build_elevated_target(
    executable: Path,
    parameters: str = "",
    log_path: Path | None = None,
) -> tuple[str, str]:
    """Return (lpFile, lpParameters) safe from Windows cmd.exe /C first-and-last-quote stripping.

    Windows's default `batfile\\shell\\runas\\command` runs `cmd.exe /C "%1" %*`. When `%*` ends
    with a double quote (e.g. `/s /name "SignalVue"`), `cmd.exe /C` strips the first and last
    quotes and breaks the script path. Launching `cmd.exe` directly with an outer quote pair
    (`/c ""script.bat" args"`) preserves all inner quotes and spaces cleanly.
    """
    if executable.suffix.lower() in (".bat", ".cmd"):
        comspec = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        inner = f'"{executable}"'
        if parameters.strip():
            inner = f"{inner} {parameters.strip()}"
        if log_path is not None:
            inner = f'{inner} > "{log_path}" 2>&1'
        return (comspec, f'/c "{inner}"')
    return (str(executable), parameters)


def _run_elevated(
    executable: Path,
    parameters: str = "",
    working_dir: Path | None = None,
    *,
    wait: bool = False,
    timeout_ms: int = 120_000,
    log_path: Path | None = None,
) -> bool:
    """Launch a Windows installer/script with UAC elevation ('runas'), optionally waiting for exit."""
    if sys.platform != "win32":
        return False
    cwd = str(working_dir or executable.parent)
    lp_file, lp_params = _build_elevated_target(executable, parameters, log_path=log_path)
    if wait:
        SEE_MASK_NOCLOSEPROCESS = 0x00000040
        sei = _SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = lp_file
        sei.lpParameters = lp_params or None
        sei.lpDirectory = cwd
        sei.nShow = 1  # SW_SHOWNORMAL
        ok = bool(ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)))
        if not ok:
            return False
        if sei.hProcess:
            try:
                ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, timeout_ms)
            finally:
                ctypes.windll.kernel32.CloseHandle(sei.hProcess)
        return True

    ret = ctypes.windll.shell32.ShellExecuteW(
        None,
        "runas",
        lp_file,
        lp_params,
        cwd,
        1,  # SW_SHOWNORMAL
    )
    return int(ret) > 32


def _download_file(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=45) as resp:
        if (resp.getcode() or 200) != 200:
            raise RuntimeError(f"HTTP {resp.getcode()}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as f:
            shutil.copyfileobj(resp, f)


def _safe_extract_zip(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    base = dest.resolve()
    with zipfile.ZipFile(archive, "r") as zf:
        for info in zf.infolist():
            if info.filename.startswith("/") or info.filename.startswith("\\") or ".." in Path(info.filename).parts:
                raise RuntimeError(f"Unsafe path in archive: {info.filename}")
        zf.extractall(dest)
        for p in dest.rglob("*"):
            res = p.resolve()
            if res != base and base not in res.parents:
                raise RuntimeError("Archive escapes destination.")


def _stage_bundled_unity_capture(dest: Path) -> Path | None:
    """Copy bundled modernized Unity Capture files into a permanent AppData folder."""
    src = bundled_unity_capture_dir()
    if not (src / "Install.bat").is_file():
        return None
    dest.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            try:
                shutil.copy2(item, target)
            except PermissionError:
                # If a DLL is currently locked by an active video call app, keep the existing copy
                if not target.is_file():
                    raise
    install_bat = dest / "Install.bat"
    return install_bat if install_bat.is_file() else None


def _install_via_winget(
    package_id: str,
    display_name: str,
    fallback_url: str,
    on_status: Callable[[str], None] | None = None,
) -> InstallResult:
    if not has_winget():
        webbrowser.open(fallback_url)
        return InstallResult(
            ok=True,
            message=f"winget not found — opened {display_name} download page in your browser.",
            opened_browser=True,
        )
    if on_status:
        on_status(f"Installing {display_name} via winget (approve UAC prompt if shown)…")
    try:
        proc = subprocess.run(
            [
                "winget",
                "install",
                "--id",
                package_id,
                "--exact",
                "--accept-source-agreements",
                "--accept-package-agreements",
            ],
            capture_output=True,
            text=True,
            timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out_txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
        low = out_txt.lower()
        if proc.returncode == 0 or "already installed" in low or "no available upgrade" in low:
            return InstallResult(
                ok=True,
                message=f"{display_name} is installed. Click Check again / Refresh devices (or restart your call app).",
            )
        webbrowser.open(fallback_url)
        return InstallResult(
            ok=False,
            message=f"winget returned code {proc.returncode}. Opened {display_name} download page instead.",
            opened_browser=True,
        )
    except Exception as exc:
        webbrowser.open(fallback_url)
        return InstallResult(
            ok=False,
            message=f"Could not run winget ({exc}). Opened {display_name} download page.",
            opened_browser=True,
        )


def install_voicemeeter(on_status: Callable[[str], None] | None = None) -> InstallResult:
    """Install VB-Audio VoiceMeeter via winget, with browser fallback."""
    return _install_via_winget(VOICEMEETER_WINGET_ID, "VoiceMeeter", VOICEMEETER_PAGE_URL, on_status=on_status)


def install_unity_capture(
    on_status: Callable[[str], None] | None = None,
    camera_name: str = SIGNALVUE_VCAM_NAME,
) -> InstallResult:
    """Install bundled SignalVue Virtual Camera (BugglesStudio / UnityCapture Modern: Win11 MF + DirectShow, or Linux v4l2loopback)."""
    if sys.platform.startswith("linux"):
        script = bundled_unity_capture_dir() / "Linux" / "install_v4l2loopback.sh"
        if not script.is_file():
            return InstallResult(ok=False, message="Linux v4l2loopback installer script not found.")
        pkexec = shutil.which("pkexec")
        if pkexec:
            if on_status:
                on_status("Installing Linux v4l2loopback virtual camera (approve polkit prompt)…")
            proc = subprocess.run([pkexec, "bash", str(script), "1", "10", "--persist"], capture_output=True, text=True)
            if proc.returncode == 0:
                return InstallResult(ok=True, message="Linux virtual camera (/dev/video10) installed.")
            return InstallResult(ok=False, message=f"Install failed: {(proc.stderr or proc.stdout).strip()}")
        return InstallResult(
            ok=False,
            message=f"Run in a terminal: sudo bash \"{script}\" 1 10 --persist",
        )

    dest = unity_capture_install_dir()
    try:
        if on_status:
            on_status("Copying bundled SignalVue Virtual Camera drivers (Media Foundation + DirectShow)…")
        install_bat = _stage_bundled_unity_capture(dest)
        if install_bat is None:
            raise RuntimeError(
                f"Bundled SignalVue Virtual Camera files not found in {bundled_unity_capture_dir()}."
            )

        if on_status:
            on_status("Registering SignalVue Virtual Camera (approve the Windows UAC prompt)…")
        params = f'/s /name "{camera_name}"'
        log_file = drivers_root() / "vcam_install.log"
        log_file.unlink(missing_ok=True)
        launched = _run_elevated(
            install_bat,
            parameters=params,
            working_dir=install_bat.parent,
            wait=True,
            log_path=log_file,
        )
        if not launched:
            return InstallResult(
                ok=False,
                message="Administrator approval was cancelled. You can re-run Install SignalVue Virtual Camera anytime.",
            )
        if detect_installed_cameras():
            return InstallResult(
                ok=True,
                message=(
                    f"Installed '{camera_name}' Virtual Camera (Windows 11 Media Foundation + DirectShow). "
                    "Ready to use (restart Zoom/Teams/Meet if already open)."
                ),
            )
        detail = ""
        if log_file.is_file():
            txt = log_file.read_text(encoding="utf-8", errors="ignore").strip()
            if txt:
                detail = f" Details: {txt.splitlines()[-1]}"
        return InstallResult(
            ok=False,
            message=(
                f"Installer finished, but virtual camera registration was not detected.{detail}"
            ),
        )
    except Exception as exc:
        return InstallResult(
            ok=False,
            message=f"Virtual camera install failed ({exc}).",
        )


def uninstall_unity_capture(on_status: Callable[[str], None] | None = None) -> InstallResult:
    """Unregister SignalVue Virtual Camera (both DirectShow and Windows 11 Media Foundation, or Linux v4l2loopback)."""
    script = unity_capture_uninstall_script()
    if script is None:
        return InstallResult(ok=False, message="Virtual camera uninstaller script not found.")

    if sys.platform.startswith("linux"):
        pkexec = shutil.which("pkexec")
        if pkexec:
            proc = subprocess.run([pkexec, "bash", str(script)], capture_output=True, text=True)
            if proc.returncode == 0:
                return InstallResult(ok=True, message="Removed Linux v4l2loopback virtual camera.")
            return InstallResult(ok=False, message=f"Uninstall failed: {(proc.stderr or proc.stdout).strip()}")
        return InstallResult(ok=False, message=f"Run in a terminal: sudo bash \"{script}\"")

    if on_status:
        on_status("Unregistering SignalVue Virtual Camera (approve the Windows UAC prompt)…")
    ok = _run_elevated(script, working_dir=script.parent, wait=True)
    if not ok:
        return InstallResult(ok=False, message="Administrator approval was cancelled.")
    if not detect_installed_cameras():
        return InstallResult(ok=True, message="SignalVue Virtual Camera uninstalled.")
    return InstallResult(ok=True, message="SignalVue Virtual Camera uninstaller finished. Click Check again to verify.")


def install_vb_cable(on_status: Callable[[str], None] | None = None) -> InstallResult:
    """Download official VB-Cable driver pack and launch VBCABLE_Setup_x64.exe elevated."""
    dest = drivers_root() / "VBCable"
    zip_path = drivers_root() / "VBCable.zip"
    last_err: Exception | None = None
    try:
        if on_status:
            on_status("Downloading VB-Cable driver pack from vb-audio.com…")
        downloaded = False
        for url in VBCABLE_ZIP_URLS:
            try:
                _download_file(url, zip_path)
                downloaded = True
                break
            except Exception as exc:
                last_err = exc
        if not downloaded:
            raise RuntimeError(str(last_err or "Download failed"))

        if on_status:
            on_status("Extracting VB-Cable installer…")
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        _safe_extract_zip(zip_path, dest)
        zip_path.unlink(missing_ok=True)

        setup_exe = next(dest.rglob("VBCABLE_Setup_x64.exe"), None) or next(dest.rglob("VBCABLE_Setup.exe"), None)
        if setup_exe is None:
            raise RuntimeError("VBCABLE_Setup_x64.exe not found in archive.")

        if on_status:
            on_status("Launching VB-Cable Setup (approve UAC prompt, then click Install Driver)…")
        launched = _run_elevated(setup_exe, working_dir=setup_exe.parent)
        if not launched:
            return InstallResult(ok=False, message="Administrator approval was cancelled.")
        return InstallResult(
            ok=True,
            message="VB-Cable Setup launched. After installing (and rebooting if prompted), click Refresh audio devices.",
        )
    except Exception as exc:
        zip_path.unlink(missing_ok=True)
        webbrowser.open(VBCABLE_PAGE_URL)
        return InstallResult(
            ok=False,
            message=f"Could not launch VB-Cable Setup ({exc}). Opened vb-audio.com/Cable in your browser.",
            opened_browser=True,
        )
