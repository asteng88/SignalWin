"""Tests for single-source VERSION loading and GitHub Releases auto-updater."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import tkinter as tk
from pathlib import Path
from unittest import mock

import pytest

import signalwin
from signalwin.core.settings_store import SettingsStore
from signalwin.core.updater import (
    GITHUB_REPO,
    CheckStatus,
    ReleaseInfo,
    check_for_updates,
    cleanup_old_executable,
    download_update_asset,
    find_asset_sha256,
    find_windows_asset,
    is_allowed_download_url,
    is_newer_version,
    old_backup_path,
    parse_github_release,
    parse_version,
    replace_executable_in_place,
)
from signalwin.ui.update_dialog import UpdateDialog
from signalwin.version import APP_VERSION, read_version, version_file


def test_version_file_is_single_source_of_truth(tmp_path: Path) -> None:
    vf = version_file()
    assert vf.is_file()
    assert vf.read_text(encoding="utf-8").strip() == "0.6.1"
    assert APP_VERSION == "0.6.1"
    assert signalwin.__version__ == "0.6.1"

    custom = tmp_path / "VERSION"
    custom.write_text("1.2.3\n", encoding="utf-8")
    assert read_version(custom) == "1.2.3"
    assert read_version(tmp_path / "MISSING_VERSION") == "0.0.0+unknown"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.6.1", (0, 6, 1)),
        ("v0.6.1", (0, 6, 1)),
        ("V1.10.2", (1, 10, 2)),
        ("v2.0.0-beta.1", (2, 0, 0, 1)),
        ("", (0,)),
    ],
)
def test_parse_version(raw: str, expected: tuple[int, ...]) -> None:
    assert parse_version(raw) == expected


@pytest.mark.parametrize(
    ("current", "candidate", "expected"),
    [
        ("0.6.1", "0.6.2", True),
        ("0.6.1", "v0.6.2", True),
        ("0.6.1", "0.7", True),
        ("0.6.1", "1.0.0", True),
        ("0.6.1", "0.6.1", False),
        ("0.6.1", "v0.6.1", False),
        ("0.6.1", "0.6.0", False),
        ("0.6.1", "0.5.99", False),
    ],
)
def test_is_newer_version(current: str, candidate: str, expected: bool) -> None:
    assert is_newer_version(current, candidate) is expected


def test_is_allowed_download_url() -> None:
    assert is_allowed_download_url("https://github.com/asteng88/SignalWin/releases/download/v0.6.2/SignalWin.exe")
    assert not is_allowed_download_url("http://github.com/asteng88/SignalWin/releases/download/v0.6.2/SignalWin.exe")
    assert not is_allowed_download_url("https://")
    assert not is_allowed_download_url("https://bad host/file.exe")
    assert not is_allowed_download_url("")


def test_parse_github_release_picks_signalwin_exe_and_sha256() -> None:
    digest_hex = "a" * 64
    payload = {
        "tag_name": "v0.7.0",
        "name": "SignalWin v0.7.0",
        "body": "## Changes\n- Auto-update support",
        "html_url": f"https://github.com/{GITHUB_REPO}/releases/tag/v0.7.0",
        "assets": [
            {
                "name": "other-tool.exe",
                "browser_download_url": "https://github.com/asteng88/SignalWin/releases/download/v0.7.0/other-tool.exe",
                "size": 100,
            },
            {
                "name": "SignalWin.exe",
                "browser_download_url": "https://github.com/asteng88/SignalWin/releases/download/v0.7.0/SignalWin.exe",
                "size": 42_000_000,
                "digest": f"sha256:{digest_hex}",
            },
        ],
    }
    info = parse_github_release(json.dumps(payload), current_version="0.6.1")
    assert info is not None
    assert info.version == "0.7.0"
    assert info.is_newer is True
    assert info.asset_name == "SignalWin.exe"
    assert info.asset_size == 42_000_000
    assert info.asset_sha256 == digest_hex
    assert find_windows_asset(payload["assets"])[0] == "SignalWin.exe"
    assert find_asset_sha256(payload["assets"], "SignalWin.exe") == digest_hex


class _FakeHTTPResponse(io.BytesIO):
    def __init__(self, data: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(data)
        self.headers = headers or {"Content-Length": str(len(data))}

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_check_for_updates_status_transitions() -> None:
    newer_json = json.dumps({"tag_name": "v0.6.2", "name": "v0.6.2", "body": "Fix", "assets": []}).encode("utf-8")
    same_json = json.dumps({"tag_name": "v0.6.1", "name": "v0.6.1", "body": "Same", "assets": []}).encode("utf-8")

    with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(newer_json)):
        res = check_for_updates(current_version="0.6.1")
        assert res.status == CheckStatus.UPDATE_AVAILABLE
        assert res.latest_version == "0.6.2"

    with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(same_json)):
        res = check_for_updates(current_version="0.6.1")
        assert res.status == CheckStatus.UP_TO_DATE
        assert res.latest_version == "0.6.1"


def test_download_update_asset_verifies_sha256_and_cancellation(tmp_path: Path) -> None:
    blob = b"MZ" + (b"SignalWinTestPayload" * 1024)
    good_sha = hashlib.sha256(blob).hexdigest()
    dest = tmp_path / "SignalWin.exe"
    url = "https://github.com/asteng88/SignalWin/releases/download/v0.6.2/SignalWin.exe"

    progress_events: list[tuple[int, int]] = []
    with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(blob)):
        out = download_update_asset(
            url,
            dest,
            expected_size=len(blob),
            expected_sha256=good_sha,
            on_progress=lambda d, t: progress_events.append((d, t)),
        )
    assert out == dest
    assert dest.read_bytes() == blob
    assert progress_events and progress_events[-1] == (len(blob), len(blob))

    # Reject bad SHA-256 and leave no temp file behind
    bad_dest = tmp_path / "bad.exe"
    with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(blob)):
        with pytest.raises(RuntimeError, match="SHA-256"):
            download_update_asset(url, bad_dest, expected_size=len(blob), expected_sha256="0" * 64)
    assert not bad_dest.exists()
    assert not bad_dest.with_suffix(".exe.tmp_download").exists()

    # Reject non-HTTPS
    with pytest.raises(ValueError, match="non-HTTPS"):
        download_update_asset("http://example.com/SignalWin.exe", tmp_path / "x.exe")

    # Cancellation
    ev = threading.Event()
    ev.set()
    with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(blob)):
        with pytest.raises(RuntimeError, match="cancelled"):
            download_update_asset(url, tmp_path / "cancel.exe", cancel_event=ev)


def test_replace_executable_in_place_and_cleanup(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    dl_dir = tmp_path / "dl"
    app_dir.mkdir()
    dl_dir.mkdir()

    cur_exe = app_dir / "SignalWin.exe"
    new_exe = dl_dir / "SignalWin.exe"
    cur_exe.write_bytes(b"OLD_BINARY_0.6.1")
    new_exe.write_bytes(b"NEW_BINARY_0.6.2")

    replaced = replace_executable_in_place(new_exe, current_exe=cur_exe, schedule_cleanup=False)
    assert replaced == cur_exe.resolve()
    assert cur_exe.read_bytes() == b"NEW_BINARY_0.6.2"
    backup = old_backup_path(cur_exe)
    assert backup.is_file()
    assert backup.read_bytes() == b"OLD_BINARY_0.6.1"
    assert not new_exe.exists()

    cleanup_old_executable(cur_exe)
    assert not backup.exists()


def test_update_dialog_renders_and_persists_skip_version(tmp_path: Path) -> None:
    root = tk.Tk()
    root.withdraw()
    try:
        settings = SettingsStore(tmp_path / "settings.json")
        rel = ReleaseInfo(
            tag_name="v0.6.2",
            version="0.6.2",
            name="SignalWin v0.6.2",
            body="## Highlights\n- Improved auto-update",
            html_url="https://github.com/asteng88/SignalWin/releases/tag/v0.6.2",
            asset_name="SignalWin.exe",
            asset_url="https://github.com/asteng88/SignalWin/releases/download/v0.6.2/SignalWin.exe",
            asset_size=50 * 1024 * 1024,
            asset_sha256=None,
            is_newer=True,
        )
        dlg = UpdateDialog(root, rel, settings)
        dlg.update_idletasks()
        assert "0.6.2" in dlg.title()
        dlg._skip_version()
        assert settings.get("updates.skippedVersion") == "0.6.2"
    finally:
        root.destroy()
