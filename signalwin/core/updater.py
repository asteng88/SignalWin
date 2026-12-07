"""Direct GitHub Releases auto-updater for SignalWin (public repository asteng88/SignalWin).

Queries the GitHub Releases API directly, compares semantic versions against the
packaged ``VERSION`` file, streams verified HTTPS downloads (exact byte count +
SHA-256 digest when provided by GitHub), and replaces the running ``SignalWin.exe``
in-place with automatic ``.exe.old`` cleanup and clean relaunch.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from ..version import APP_VERSION

GITHUB_REPO = "asteng88/SignalWin"
GITHUB_LATEST_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"


@dataclass(frozen=True)
class ReleaseInfo:
    tag_name: str
    version: str
    name: str
    body: str
    html_url: str
    asset_name: str | None
    asset_url: str | None
    asset_size: int
    asset_sha256: str | None
    is_newer: bool


class CheckStatus(str, Enum):
    UPDATE_AVAILABLE = "update_available"
    UP_TO_DATE = "up_to_date"
    NO_RELEASES = "no_releases"
    ERROR = "error"


@dataclass(frozen=True)
class CheckResult:
    status: CheckStatus
    current_version: str
    latest_version: str | None = None
    release: ReleaseInfo | None = None
    error: str | None = None


def parse_version(version_str: str) -> tuple[int, ...]:
    """Extract an integer version tuple from a tag/version string like ``v0.6.1`` -> ``(0, 6, 1)``."""
    clean = (version_str or "").strip().lstrip("vV")
    nums: list[int] = []
    cur: list[str] = []
    for ch in clean:
        if ch.isdigit():
            cur.append(ch)
        elif cur:
            nums.append(int("".join(cur)))
            cur.clear()
    if cur:
        nums.append(int("".join(cur)))
    return tuple(nums) if nums else (0,)


def is_newer_version(current: str, candidate: str) -> bool:
    """Return True if ``candidate`` is strictly newer than ``current`` (zero-padded tuple compare)."""
    v_curr = parse_version(current)
    v_cand = parse_version(candidate)
    max_len = max(len(v_curr), len(v_cand))
    for i in range(max_len):
        a = v_curr[i] if i < len(v_curr) else 0
        b = v_cand[i] if i < len(v_cand) else 0
        if b != a:
            return b > a
    return False


def is_allowed_download_url(url: str) -> bool:
    """Allow update downloads strictly over HTTPS with a non-empty host."""
    trimmed = (url or "").strip()
    if not trimmed.startswith("https://"):
        return False
    rest = trimmed[len("https://") :]
    host = rest.split("/", 1)[0]
    return bool(host) and not any(ch.isspace() for ch in host)


def find_asset_sha256(assets: list[dict[str, Any]], asset_name: str) -> str | None:
    """Extract a 64-char hex SHA-256 digest for ``asset_name`` if provided by GitHub's API."""
    for asset in assets:
        if asset.get("name") != asset_name:
            continue
        digest = str(asset.get("digest") or "").strip()
        if digest.lower().startswith("sha256:"):
            hex_part = digest[7:].strip().lower()
            if len(hex_part) == 64 and all(c in "0123456789abcdef" for c in hex_part):
                return hex_part
    return None


def find_windows_asset(assets: list[dict[str, Any]]) -> tuple[str | None, str | None, int]:
    """Select the best Windows ``.exe`` release asset (prioritizing ``SignalWin*.exe``)."""
    # 1. Prefer an .exe whose name contains "signalwin"
    for asset in assets:
        name = str(asset.get("name") or "")
        low = name.lower()
        if low.endswith(".exe") and "signalwin" in low:
            url = asset.get("browser_download_url")
            size = int(asset.get("size") or 0)
            return (name, str(url) if url else None, size)

    # 2. Fallback: any .exe asset
    for asset in assets:
        name = str(asset.get("name") or "")
        if name.lower().endswith(".exe"):
            url = asset.get("browser_download_url")
            size = int(asset.get("size") or 0)
            return (name, str(url) if url else None, size)

    return (None, None, 0)


def parse_github_release(raw_json: str, current_version: str = APP_VERSION) -> ReleaseInfo | None:
    """Parse a GitHub Releases ``/releases/latest`` JSON payload into :class:`ReleaseInfo`."""
    try:
        data = json.loads(raw_json)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name:
        return None

    version = tag_name.lstrip("vV")
    raw_name = str(data.get("name") or "").strip()
    name = raw_name or tag_name
    body = str(data.get("body") or "")
    html_url = str(data.get("html_url") or GITHUB_RELEASES_PAGE)

    raw_assets = data.get("assets")
    assets: list[dict[str, Any]] = [a for a in raw_assets if isinstance(a, dict)] if isinstance(raw_assets, list) else []
    asset_name, asset_url, asset_size = find_windows_asset(assets)
    asset_sha256 = find_asset_sha256(assets, asset_name) if asset_name else None
    is_newer = is_newer_version(current_version, version)

    return ReleaseInfo(
        tag_name=tag_name,
        version=version,
        name=name,
        body=body,
        html_url=html_url,
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=asset_size,
        asset_sha256=asset_sha256,
        is_newer=is_newer,
    )


def check_for_updates(
    current_version: str = APP_VERSION,
    *,
    api_url: str = GITHUB_LATEST_API_URL,
    timeout: float = 10.0,
) -> CheckResult:
    """Query GitHub Releases API for the latest SignalWin release."""
    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": f"SignalWin/{current_version}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return CheckResult(status=CheckStatus.NO_RELEASES, current_version=current_version)
        return CheckResult(
            status=CheckStatus.ERROR,
            current_version=current_version,
            error=f"GitHub returned HTTP {exc.code}.",
        )
    except Exception as exc:
        return CheckResult(
            status=CheckStatus.ERROR,
            current_version=current_version,
            error=f"Could not reach GitHub: {exc}",
        )

    info = parse_github_release(raw, current_version=current_version)
    if info is None:
        return CheckResult(
            status=CheckStatus.ERROR,
            current_version=current_version,
            error="Could not parse GitHub release metadata.",
        )
    if info.is_newer:
        return CheckResult(
            status=CheckStatus.UPDATE_AVAILABLE,
            current_version=current_version,
            latest_version=info.version,
            release=info,
        )
    return CheckResult(
        status=CheckStatus.UP_TO_DATE,
        current_version=current_version,
        latest_version=info.version,
        release=info,
    )


def download_update_asset(
    asset_url: str,
    dest_path: Path,
    *,
    expected_size: int = 0,
    expected_sha256: str | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    timeout: float = 30.0,
) -> Path:
    """Stream ``asset_url`` to ``dest_path`` with progress, cancellation, size, and SHA-256 checks."""
    if not is_allowed_download_url(asset_url):
        raise ValueError("Refusing non-HTTPS update download URL.")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    temp_file = dest_path.with_suffix(dest_path.suffix + ".tmp_download")
    req = urllib.request.Request(
        asset_url,
        headers={
            "User-Agent": f"SignalWin/{APP_VERSION}",
            "Accept": "application/octet-stream",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            cl_hdr = resp.headers.get("Content-Length")
            content_len = int(cl_hdr) if (cl_hdr and cl_hdr.isdigit()) else expected_size
            hasher = hashlib.sha256()
            downloaded = 0
            with temp_file.open("wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Download cancelled.")
                    chunk = resp.read(65_536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, content_len)

        if downloaded == 0:
            raise RuntimeError("Downloaded file was empty.")
        if content_len > 0 and downloaded != content_len:
            raise RuntimeError(f"Incomplete download ({downloaded} of {content_len} bytes).")
        if expected_size > 0 and downloaded != expected_size:
            raise RuntimeError(f"Size mismatch ({downloaded} bytes, expected {expected_size}).")
        if expected_sha256:
            actual = hasher.hexdigest().lower()
            if actual != expected_sha256.strip().lower():
                raise RuntimeError("SHA-256 verification failed.")

        os.replace(temp_file, dest_path)
        return dest_path
    except Exception:
        try:
            if temp_file.exists():
                temp_file.unlink()
        except OSError:
            pass
        raise


def is_frozen_executable() -> bool:
    """True when running from a compiled PyInstaller Windows ``.exe``."""
    return bool(getattr(sys, "frozen", False)) and Path(sys.executable).suffix.lower() == ".exe"


def old_backup_path(exe_path: Path) -> Path:
    return exe_path.with_name(exe_path.name + ".old")


def cleanup_old_executable(exe_path: Path | None = None) -> None:
    """Remove leftover ``SignalWin.exe.old`` from a previous in-place update."""
    target = exe_path if exe_path is not None else (Path(sys.executable) if is_frozen_executable() else None)
    if target is None:
        return
    old = old_backup_path(target)
    if old.exists():
        try:
            old.unlink()
        except OSError:
            pass


def _schedule_delete_old_backup(old_path: Path) -> None:
    if sys.platform != "win32":
        return
    try:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        escaped = str(old_path).replace("'", "''")
        ps_cmd = f"Start-Sleep -Seconds 2; Remove-Item -LiteralPath '{escaped}' -Force -ErrorAction SilentlyContinue"
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            creationflags=creation_flags,
            close_fds=True,
        )
    except Exception:
        pass


def replace_executable_in_place(
    new_exe_path: Path,
    current_exe: Path | None = None,
    *,
    schedule_cleanup: bool = True,
) -> Path:
    """Replace the running executable in-place on Windows NTFS with automatic rollback.

    Stages ``new_exe_path`` onto the target volume first so cross-drive updates
    (e.g. ``%TEMP%`` on ``C:`` -> ``SignalWin.exe`` on ``D:`` or ``P:``) always
    complete via an atomic same-volume ``os.replace``.
    """
    src = Path(new_exe_path)
    if not src.is_file():
        raise FileNotFoundError("Downloaded update executable does not exist.")

    target = (current_exe if current_exe is not None else Path(sys.executable)).resolve()
    backup = old_backup_path(target)
    staged = target.with_name(target.name + ".new")

    # Stage onto target volume before touching the running binary so cross-drive
    # moves or write-protected directories fail early with zero risk to target.
    created_staged = False
    try:
        if src.resolve().parent == target.parent:
            staged_src = src.resolve()
        else:
            shutil.copy2(src, staged)
            staged_src = staged
            created_staged = True
    except PermissionError as exc:
        raise PermissionError(
            "SignalWin is in a write-protected folder. Move SignalWin.exe to a writable folder or download the update manually."
        ) from exc

    if backup.exists():
        try:
            backup.unlink()
        except OSError:
            pass

    try:
        os.replace(target, backup)
    except PermissionError as exc:
        if created_staged and staged.exists():
            try:
                staged.unlink()
            except OSError:
                pass
        raise PermissionError(
            "SignalWin is in a write-protected folder. Move SignalWin.exe to a writable folder or download the update manually."
        ) from exc

    try:
        os.replace(staged_src, target)
    except Exception:
        # Roll back so the user is never left without an executable
        if not target.exists() and backup.exists():
            try:
                os.replace(backup, target)
            except OSError:
                pass
        if created_staged and staged.exists():
            try:
                staged.unlink()
            except OSError:
                pass
        raise

    if created_staged and src.exists():
        try:
            src.unlink()
        except OSError:
            pass

    if schedule_cleanup:
        _schedule_delete_old_backup(backup)
    return target


def relaunch_executable(exe_path: Path) -> None:
    """Launch the newly updated executable detached from the current process."""
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    subprocess.Popen([str(exe_path)], creationflags=flags, close_fds=True)
