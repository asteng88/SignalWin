"""Centralized application icon & SVG artwork loader for SignalWin.

Uses:
- ``assets/Artwork/SignalVue.ico`` for native multi-resolution Windows titlebar,
  taskbar, Alt-Tab, and dialog icons (16..256 px).
- ``assets/Artwork/SignalVue.svg`` (rendered via ``resvg_py`` with automatic fallback
  to ``SignalVue.ico``) for crisp arbitrary-size in-app branding artwork (header logo,
  Settings -> About emblem, and non-Windows ``iconphoto``).
"""

from __future__ import annotations

import ctypes
import io
import sys
import tkinter as tk
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageTk

from ..core.settings_store import assets_root

APP_USER_MODEL_ID = "SignalWin.BroadcastSwitcher"


def set_windows_app_user_model_id() -> None:
    """Associate the running process with SignalWin's own AppUserModelID on Windows.

    Must be called before creating the Tk root window so Windows 10/11 displays
    ``SignalVue.ico`` in the taskbar instead of grouping under the Python icon.
    """
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def app_ico_path() -> Path | None:
    """Return path to ``assets/Artwork/SignalVue.ico`` if present."""
    p = assets_root() / "Artwork" / "SignalVue.ico"
    return p if p.is_file() else None


def app_svg_path() -> Path | None:
    """Return path to ``assets/Artwork/SignalVue.svg`` if present."""
    p = assets_root() / "Artwork" / "SignalVue.svg"
    return p if p.is_file() else None


@lru_cache(maxsize=16)
def _load_cached_icon_bytes(size: int) -> bytes | None:
    """Rasterize ``SignalVue.svg`` (preferred) or ``SignalVue.ico`` to PNG bytes at ``size`` px."""
    px = max(1, int(size))
    svg = app_svg_path()
    if svg is not None:
        try:
            import resvg_py

            return bytes(resvg_py.svg_to_bytes(svg_path=str(svg), width=px, height=px))
        except Exception:
            pass

    ico = app_ico_path()
    if ico is not None:
        try:
            with Image.open(ico) as im:
                rgba = im.convert("RGBA")
                if rgba.size != (px, px):
                    rgba = rgba.resize((px, px), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgba.save(buf, format="PNG")
                return buf.getvalue()
        except Exception:
            pass
    return None


def load_app_icon_image(size: int) -> Image.Image | None:
    """Return a crisp RGBA PIL image of the SignalWin icon at ``size x size`` pixels."""
    raw = _load_cached_icon_bytes(size)
    if not raw:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as im:
            return im.convert("RGBA").copy()
    except Exception:
        return None


def load_app_icon_photo(size: int, master: tk.Misc | None = None) -> ImageTk.PhotoImage | None:
    """Return a Tk PhotoImage of the SignalWin icon at ``size x size`` pixels."""
    im = load_app_icon_image(size)
    if im is None:
        return None
    try:
        return ImageTk.PhotoImage(im, master=master)
    except Exception:
        return None


def apply_app_icon(window: tk.Misc, *, is_root: bool = False) -> bool:
    """Apply the native SignalVue.ico (Windows) and/or SVG-rendered iconphoto to a window.

    Returns True if an icon was successfully applied.
    """
    applied = False
    ico = app_ico_path()

    # On Windows, native multi-size .ico gives crisp 16/20/24/32/48/256px icons in the
    # titlebar, Alt-Tab switcher, and taskbar. Using iconbitmap(default=...) on root also
    # propagates automatically to child Toplevels.
    if sys.platform == "win32" and ico is not None:
        try:
            if is_root and hasattr(window, "iconbitmap"):
                window.iconbitmap(default=str(ico))  # type: ignore[call-arg]
                applied = True
            elif hasattr(window, "wm_iconbitmap"):
                window.wm_iconbitmap(str(ico))  # type: ignore[attr-defined]
                applied = True
        except Exception:
            try:
                if hasattr(window, "wm_iconbitmap"):
                    window.wm_iconbitmap(str(ico))  # type: ignore[attr-defined]
                    applied = True
            except Exception:
                pass

    # Non-Windows (or fallback if .ico is missing): rasterize multi-size photos from SVG/ICO
    if not applied and hasattr(window, "iconphoto"):
        sizes = (64, 32, 16) if is_root else (32, 16)
        photos: list[ImageTk.PhotoImage] = []
        for s in sizes:
            ph = load_app_icon_photo(s, master=window)
            if ph is not None:
                photos.append(ph)
        if photos:
            try:
                window.iconphoto(is_root, *photos)  # type: ignore[attr-defined]
                setattr(window, "_signalwin_icon_refs", photos)
                applied = True
            except Exception:
                pass

    return applied
