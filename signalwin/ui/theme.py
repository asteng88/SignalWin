"""ModernTtk theme bridge for SignalWin using the user's P:\\ModernTtk library."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import tkinter as tk

import modernttk as mtk

from ..models.appearance import AppearanceMode
from .app_icon import apply_app_icon

# Broadcast semantic accent constants (for canvases & video overlays)
COLOR_RED = "#EF4444"
COLOR_BLUE = "#3B82F6"
COLOR_GREEN = "#22C55E"
COLOR_ORANGE = "#F97316"


def theme_name_for_mode(mode: AppearanceMode) -> str:
    if mode is AppearanceMode.DARK:
        return "fluent_dark"
    if mode is AppearanceMode.LIGHT:
        return "fluent_light"
    return "fluent_dark" if mode.resolve_dark() else "fluent_light"


def palette() -> mtk.ThemePalette:
    return mtk.ThemeManager.instance().palette


def is_dark() -> bool:
    return palette().mode == "dark"


def monitor_stage_bg() -> str:
    return palette().bg


def apply_windows_titlebar(window: tk.Misc, dark: bool | None = None) -> None:
    """Apply Windows 11/10 DWM immersive dark titlebar attribute and SignalWin window icon."""
    if not getattr(window, "_signalwin_icon_set", False):
        if apply_app_icon(window, is_root=isinstance(window, tk.Tk)):
            setattr(window, "_signalwin_icon_set", True)
    if sys.platform != "win32":
        return
    use_dark = is_dark() if dark is None else dark
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
        val = ctypes.c_int(1 if use_dark else 0)
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)
            )
    except Exception:
        pass


def apply_modernttk_theme(root: tk.Misc, mode: AppearanceMode) -> mtk.ThemePalette:
    """Apply ModernTtk theme live across all widgets and native DWM titlebar."""
    name = theme_name_for_mode(mode)
    mtk.set_theme(name, root=root)
    p = mtk.ThemeManager.instance().palette
    apply_windows_titlebar(root, p.mode == "dark")
    return p


_GWLP_WNDPROC = -4
_WM_SIZE = 0x0005
_WM_PAINT = 0x000F
_WM_ERASEBKGND = 0x0014
_WM_SIZING = 0x0214
_WM_EXITSIZEMOVE = 0x0232
_WM_NCDESTROY = 0x0082
_SW_HIDE = 0
_SW_SHOW = 5
_SRCCOPY = 0x00CC0020
_PW_CLIENTONLY = 1
_PW_RENDERFULLCONTENT = 2
_RDW_INVALIDATE = 0x0001
_RDW_ALLCHILDREN = 0x0080
_RDW_UPDATENOW = 0x0100
_WNDPROC_TYPE = (
    ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    if sys.platform == "win32"
    else None
)


class _WinRect(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _WinPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _PaintStruct(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", _WinRect),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


def _hex_to_colorref(hex_color: str) -> int:
    s = hex_color.lstrip("#")
    if len(s) != 6:
        return 0x00221E1E
    r = int(s[0:2], 16)
    g = int(s[2:4], 16)
    b = int(s[4:6], 16)
    return (b << 16) | (g << 8) | r


def install_smooth_resize(window: tk.Misc) -> None:
    """Eliminate Windows 11 DWM + Tkinter multi-HWND drag-resize lag.

    On Windows 11, Tkinter creates a separate Win32 child HWND per widget and
    Windows DWM synchronizes MoveWindow/WM_PAINT across every visible child on
    each drag pixel (~240-500 ms/step).

    This hook uses 100% pure Win32/GDI inside the WndProc (zero Tkinter/Tcl
    re-entrancy): on ``WM_SIZING`` (resize only, never window move), it grabs a
    fast GDI bitmap snapshot of the Tk client HWND, hides the client HWND via
    ``ShowWindow(SW_HIDE)``, swallows intermediate ``WM_SIZE`` messages, and
    paints the cached snapshot + theme background in ``WM_ERASEBKGND``/``WM_PAINT``
    so border dragging runs at ~2-4 ms/frame (100× faster). On ``WM_EXITSIZEMOVE``
    it restores ``ShowWindow(SW_SHOW)`` and dispatches one final ``WM_SIZE`` so
    Tk lays out the entire window cleanly in a single pass.
    """
    if sys.platform != "win32" or _WNDPROC_TYPE is None:
        return
    if getattr(window, "_smooth_resize_installed", False):
        return
    setattr(window, "_smooth_resize_installed", True)

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    get_ancestor = user32.GetAncestor
    get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
    get_ancestor.restype = wintypes.HWND

    set_wndproc = user32.SetWindowLongPtrW
    set_wndproc.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    set_wndproc.restype = ctypes.c_void_p

    call_wndproc = user32.CallWindowProcW
    call_wndproc.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    call_wndproc.restype = ctypes.c_ssize_t

    show_window = user32.ShowWindow
    show_window.argtypes = [wintypes.HWND, ctypes.c_int]
    show_window.restype = wintypes.BOOL

    get_client_rect = user32.GetClientRect
    get_client_rect.argtypes = [wintypes.HWND, ctypes.POINTER(_WinRect)]
    get_client_rect.restype = wintypes.BOOL

    client_to_screen = user32.ClientToScreen
    client_to_screen.argtypes = [wintypes.HWND, ctypes.POINTER(_WinPoint)]
    client_to_screen.restype = wintypes.BOOL

    get_dc = user32.GetDC
    get_dc.argtypes = [wintypes.HWND]
    get_dc.restype = wintypes.HDC

    release_dc = user32.ReleaseDC
    release_dc.argtypes = [wintypes.HWND, wintypes.HDC]
    release_dc.restype = ctypes.c_int

    begin_paint = user32.BeginPaint
    begin_paint.argtypes = [wintypes.HWND, ctypes.POINTER(_PaintStruct)]
    begin_paint.restype = wintypes.HDC

    end_paint = user32.EndPaint
    end_paint.argtypes = [wintypes.HWND, ctypes.POINTER(_PaintStruct)]
    end_paint.restype = wintypes.BOOL

    fill_rect = user32.FillRect
    fill_rect.argtypes = [wintypes.HDC, ctypes.POINTER(_WinRect), wintypes.HBRUSH]
    fill_rect.restype = ctypes.c_int

    print_window = user32.PrintWindow
    print_window.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    print_window.restype = wintypes.BOOL

    redraw_window = user32.RedrawWindow
    redraw_window.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    redraw_window.restype = wintypes.BOOL

    create_compat_dc = gdi32.CreateCompatibleDC
    create_compat_dc.argtypes = [wintypes.HDC]
    create_compat_dc.restype = wintypes.HDC

    create_compat_bmp = gdi32.CreateCompatibleBitmap
    create_compat_bmp.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    create_compat_bmp.restype = wintypes.HBITMAP

    select_object = gdi32.SelectObject
    select_object.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    select_object.restype = wintypes.HGDIOBJ

    bit_blt = gdi32.BitBlt
    bit_blt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
    ]
    bit_blt.restype = wintypes.BOOL

    create_solid_brush = gdi32.CreateSolidBrush
    create_solid_brush.argtypes = [wintypes.COLORREF]
    create_solid_brush.restype = wintypes.HBRUSH

    delete_dc = gdi32.DeleteDC
    delete_dc.argtypes = [wintypes.HDC]
    delete_dc.restype = wintypes.BOOL

    delete_object = gdi32.DeleteObject
    delete_object.argtypes = [wintypes.HGDIOBJ]
    delete_object.restype = wintypes.BOOL

    state: dict[str, object] = {
        "active": False,
        "destroyed": False,
        "hooked_hwnd": 0,
        "client_hwnd": 0,
        "prev_proc": None,
        "bg_colorref": _hex_to_colorref(palette().bg),
        "mem_dc": 0,
        "hbmp": 0,
        "old_bmp": 0,
        "snap_w": 0,
        "snap_h": 0,
        "brush": 0,
    }

    def _free_gdi() -> None:
        mem_dc = int(state["mem_dc"] or 0)
        hbmp = int(state["hbmp"] or 0)
        old_bmp = int(state["old_bmp"] or 0)
        brush = int(state["brush"] or 0)
        state["mem_dc"] = 0
        state["hbmp"] = 0
        state["old_bmp"] = 0
        state["snap_w"] = 0
        state["snap_h"] = 0
        state["brush"] = 0
        if mem_dc:
            if old_bmp:
                select_object(mem_dc, old_bmp)
            delete_dc(mem_dc)
        if hbmp:
            delete_object(hbmp)
        if brush:
            delete_object(brush)

    def _paint_snapshot(h: int, hdc: int) -> None:
        if not hdc:
            return
        rc = _WinRect()
        if get_client_rect(h, ctypes.byref(rc)):
            brush = int(state["brush"] or 0)
            if brush:
                fill_rect(hdc, ctypes.byref(rc), brush)
        mem_dc = int(state["mem_dc"] or 0)
        sw = int(state["snap_w"] or 0)
        sh = int(state["snap_h"] or 0)
        if mem_dc and sw > 0 and sh > 0:
            bit_blt(hdc, 0, 0, sw, sh, mem_dc, 0, 0, _SRCCOPY)

    def _enter_resize(top_hwnd: int) -> None:
        if state["active"] or state["destroyed"]:
            return
        client_hwnd = int(state["client_hwnd"] or 0)
        if not client_hwnd or not top_hwnd:
            return
        _free_gdi()
        state["brush"] = int(create_solid_brush(int(state["bg_colorref"] or 0)) or 0)
        rc = _WinRect()
        if get_client_rect(top_hwnd, ctypes.byref(rc)):
            w = max(0, rc.right - rc.left)
            hh = max(0, rc.bottom - rc.top)
            if w > 0 and hh > 0:
                src_dc = get_dc(top_hwnd)
                if src_dc:
                    mem_dc = create_compat_dc(src_dc)
                    hbmp = create_compat_bmp(src_dc, w, hh) if mem_dc else 0
                    if mem_dc and hbmp:
                        old = select_object(mem_dc, hbmp)
                        # PrintWindow on the TOP-LEVEL HWND with PW_CLIENTONLY|PW_RENDERFULLCONTENT
                        # captures all child Tk Canvases, buttons, cards, and labels cleanly before hiding.
                        ok = print_window(top_hwnd, mem_dc, _PW_CLIENTONLY | _PW_RENDERFULLCONTENT)
                        if not ok:
                            pt = _WinPoint(0, 0)
                            if client_to_screen(top_hwnd, ctypes.byref(pt)):
                                screen_dc = get_dc(0)
                                if screen_dc:
                                    bit_blt(mem_dc, 0, 0, w, hh, screen_dc, pt.x, pt.y, _SRCCOPY)
                                    release_dc(0, screen_dc)
                        state["mem_dc"] = int(mem_dc)
                        state["hbmp"] = int(hbmp)
                        state["old_bmp"] = int(old or 0)
                        state["snap_w"] = w
                        state["snap_h"] = hh
                    else:
                        if mem_dc:
                            delete_dc(mem_dc)
                        if hbmp:
                            delete_object(hbmp)
                    release_dc(top_hwnd, src_dc)
        state["active"] = True
        show_window(client_hwnd, _SW_HIDE)

    def _exit_resize(h: int, prev: object) -> None:
        if not state["active"]:
            return
        state["active"] = False
        client_hwnd = int(state["client_hwnd"] or 0)
        _free_gdi()
        if client_hwnd:
            show_window(client_hwnd, _SW_SHOW)
        if prev:
            rc = _WinRect()
            if get_client_rect(h, ctypes.byref(rc)):
                w = max(1, rc.right - rc.left)
                hh = max(1, rc.bottom - rc.top)
                lparam = (hh << 16) | (w & 0xFFFF)
                call_wndproc(prev, h, _WM_SIZE, 0, lparam)
        redraw_window(h, None, None, _RDW_INVALIDATE | _RDW_ALLCHILDREN | _RDW_UPDATENOW)

    def _unhook() -> None:
        h = int(state["hooked_hwnd"] or 0)
        prev = state["prev_proc"]
        state["hooked_hwnd"] = 0
        state["prev_proc"] = None
        state["active"] = False
        _free_gdi()
        if h and prev:
            try:
                set_wndproc(h, _GWLP_WNDPROC, prev)
            except Exception:
                pass

    def _wndproc(h: int, msg: int, wp: int, lp: int) -> int:
        # IMPORTANT: Pure Win32/GDI ONLY inside _wndproc — never invoke Tkinter/Tcl here!
        prev = state["prev_proc"]
        try:
            if msg == _WM_SIZING and not state["active"]:
                _enter_resize(int(h))
            elif state["active"]:
                if msg == _WM_SIZE:
                    return 0
                if msg == _WM_ERASEBKGND:
                    _paint_snapshot(h, int(wp))
                    return 1
                if msg == _WM_PAINT:
                    ps = _PaintStruct()
                    hdc = begin_paint(h, ctypes.byref(ps))
                    _paint_snapshot(h, int(hdc))
                    end_paint(h, ctypes.byref(ps))
                    return 0
                if msg == _WM_EXITSIZEMOVE:
                    _exit_resize(h, prev)
            elif msg == _WM_NCDESTROY:
                _unhook()
        except Exception:
            pass
        if prev:
            return int(call_wndproc(prev, h, msg, wp, lp))
        return 0

    cb = _WNDPROC_TYPE(_wndproc)
    cb_ptr = ctypes.cast(cb, ctypes.c_void_p)
    setattr(window, "_smooth_resize_ref", (cb, state))

    def _resolve_hwnds() -> tuple[int, int]:
        try:
            if not window.winfo_exists():
                return 0, 0
            client_hwnd = int(window.winfo_id())
            if not client_hwnd:
                return 0, 0
            top_hwnd = int(get_ancestor(client_hwnd, 2) or 0)
            if not top_hwnd and hasattr(window, "wm_frame"):
                frm = str(window.wm_frame() or "")
                if frm.startswith("0x"):
                    top_hwnd = int(frm, 16)
            return top_hwnd, client_hwnd
        except Exception:
            return 0, 0

    def _ensure_attached(_event: tk.Event | None = None) -> None:
        if _event is not None and _event.widget is not window:
            return
        if state["destroyed"]:
            return
        try:
            if not window.winfo_exists():
                return
            state["bg_colorref"] = _hex_to_colorref(palette().bg)
            top_hwnd, client_hwnd = _resolve_hwnds()
            if not top_hwnd or not client_hwnd or top_hwnd == client_hwnd:
                return
            state["client_hwnd"] = client_hwnd
            if top_hwnd == state["hooked_hwnd"]:
                return
            _unhook()
            prev_proc = set_wndproc(top_hwnd, _GWLP_WNDPROC, cb_ptr)
            if not prev_proc:
                return
            state["hooked_hwnd"] = top_hwnd
            state["prev_proc"] = prev_proc
        except Exception:
            pass

    def _on_theme_change(p: mtk.ThemePalette) -> None:
        state["bg_colorref"] = _hex_to_colorref(p.bg)

    unsub = mtk.ThemeManager.instance().subscribe(_on_theme_change)

    def _on_destroy(e: tk.Event) -> None:
        if e.widget is window:
            state["destroyed"] = True
            _unhook()
            try:
                unsub()
            except Exception:
                pass

    window.bind("<Map>", _ensure_attached, add="+")
    window.bind("<Configure>", _ensure_attached, add="+")
    window.bind("<Destroy>", _on_destroy, add="+")
    if window.winfo_ismapped():
        _ensure_attached()
    # Re-check after Tk finishes wm_frame creation/recreation (transient/iconphoto/minsize).
    try:
        window.after(25, _ensure_attached)
        window.after(150, _ensure_attached)
    except Exception:
        pass
