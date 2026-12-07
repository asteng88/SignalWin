"""SettingsStore and Windows path helpers (replaces macOS UserDefaults & Application Support)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..models.pointer_style import (
    CursorMode,
    IdleHide,
    PointerShape,
    PointerSize,
    PointerStyle,
    PointerTint,
)


def app_data_root() -> Path:
    """Return %LOCALAPPDATA%\\SignalWin (or fallback in home)."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        root = Path(local) / "SignalWin"
    else:
        root = Path.home() / ".signalwin"
    root.mkdir(parents=True, exist_ok=True)
    return root


def default_recordings_folder() -> Path:
    """Return ~/Videos/SignalWin on Windows."""
    videos = Path.home() / "Videos" / "SignalWin"
    return videos


def assets_root() -> Path:
    """Locate bundled assets directory (Backgrounds, Fonts, Artwork, docs, Drivers)."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mp = Path(meipass)
        candidates.extend([mp / "assets", mp / "signalwin" / "assets"])
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([exe_dir / "assets", exe_dir / "_internal" / "assets"])
    pkg_dir = Path(__file__).resolve().parent.parent
    candidates.extend(
        [
            pkg_dir.parent / "assets",
            pkg_dir / "assets",
            pkg_dir.parent.parent / "Support",
        ]
    )
    for c in candidates:
        if c.is_dir():
            return c
    return pkg_dir.parent / "assets"


def reveal_in_explorer(path: Path) -> None:
    """Reveal a file or open a folder in Windows Explorer."""
    try:
        if sys.platform == "win32":
            if path.is_file():
                subprocess.Popen(["explorer", "/select,", str(path)])
            elif path.is_dir():
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif path.parent.is_dir():
                os.startfile(str(path.parent))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path.parent if path.is_file() else path)])
    except Exception:
        pass


class SettingsStore:
    """Thread-safe JSON key-value settings store matching SignalVue UserDefaults keys."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (app_data_root() / "settings.json")
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self._pointer_cache: PointerStyle | None = None
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        with self._lock:
            if self._path.is_file():
                try:
                    raw = json.loads(self._path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._data = raw
                except Exception:
                    self._data = {}

    def _save(self) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self._data, indent=2, sort_keys=True, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, self._path)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            if value is None:
                self._data.pop(key, None)
            else:
                self._data[key] = value
            if key.startswith("screen.pointer."):
                self._pointer_cache = None
            self._save()

    def get_bool(self, key: str, default: bool = False) -> bool:
        val = self.get(key, default)
        if isinstance(val, bool):
            return val
        return default

    def get_int(self, key: str, default: int = 0) -> int:
        val = self.get(key, default)
        try:
            return int(val)
        except (TypeError, ValueError):
            return default

    def get_float(self, key: str, default: float = 0.0) -> float:
        val = self.get(key, default)
        try:
            return float(val)
        except (TypeError, ValueError):
            return default

    def get_str(self, key: str, default: str = "") -> str:
        val = self.get(key, default)
        return str(val) if val is not None else default

    def load_pointer_style(self) -> PointerStyle:
        with self._lock:
            cached = self._pointer_cache
            if cached is not None:
                return replace(cached)

            def _enum(cls: Any, key: str, default: Any) -> Any:
                raw = self._data.get(key)
                if raw is None:
                    return default
                try:
                    return cls(raw)
                except ValueError:
                    return default

            raw_clicks = self._data.get("screen.pointer.clicks", True)
            clicks = raw_clicks if isinstance(raw_clicks, bool) else True

            style = PointerStyle(
                shape=_enum(PointerShape, "screen.pointer.shape", PointerShape.HALO),
                tint=_enum(PointerTint, "screen.pointer.tint", PointerTint.YELLOW),
                size=_enum(PointerSize, "screen.pointer.size", PointerSize.MEDIUM),
                clicks=clicks,
                cursor=_enum(CursorMode, "screen.pointer.cursor", CursorMode.NORMAL),
                idle=_enum(IdleHide, "screen.pointer.idle", IdleHide.NEVER),
            )
            self._pointer_cache = style
            return replace(style)

    def save_pointer_style(self, style: PointerStyle) -> None:
        with self._lock:
            snap = replace(style)
            self._data["screen.pointer.shape"] = snap.shape.value
            self._data["screen.pointer.tint"] = snap.tint.value
            self._data["screen.pointer.size"] = snap.size.value
            self._data["screen.pointer.clicks"] = bool(snap.clicks)
            self._data["screen.pointer.cursor"] = snap.cursor.value
            self._data["screen.pointer.idle"] = snap.idle.value
            self._pointer_cache = snap
            self._save()


_shared_store: SettingsStore | None = None


def shared_settings() -> SettingsStore:
    global _shared_store
    if _shared_store is None:
        _shared_store = SettingsStore()
    return _shared_store
