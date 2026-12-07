"""Application entry point for SignalWin (single-instance Windows mutex, ModernTtk, MainWindow)."""

from __future__ import annotations

import ctypes
import os
import sys
import tkinter as tk
from tkinter import messagebox

os.environ["OPENCV_LOG_LEVEL"] = "SILENT"

from .core.driver_installer import install_unity_capture
from .core.updater import cleanup_old_executable
from .ui.app_icon import set_windows_app_user_model_id
from .ui.main_window import MainWindow
from .ui.theme import apply_windows_titlebar

_MUTEX_HANDLE: object | None = None


def release_single_instance_mutex() -> None:
    """Release the Windows single-instance mutex (called before relaunching after self-update)."""
    global _MUTEX_HANDLE
    handle = _MUTEX_HANDLE
    _MUTEX_HANDLE = None
    if sys.platform == "win32" and isinstance(handle, int):
        try:
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _acquire_single_instance_mutex() -> object | None:
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\SignalWinSingleInstanceMutex")
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            if handle:
                kernel32.CloseHandle(handle)
            return None
        return handle
    except Exception:
        return True


def _create_tk_root() -> tk.Tk:
    try:
        from tkinterdnd2 import TkinterDnD

        root = TkinterDnD.Tk()
    except Exception:
        root = tk.Tk()
    # Hide immediately so the default 200x200 Tk window never flashes before MainWindow is ready
    root.withdraw()
    try:
        root.attributes("-alpha", 0.0)
    except tk.TclError:
        pass
    return root


def _reveal_zoomed(root: tk.Tk, app: MainWindow) -> None:
    """Present the fully constructed MainWindow directly maximized ('zoomed') with zero flash."""
    try:
        root.update_idletasks()
        root.deiconify()
        if sys.platform == "win32":
            root.state("zoomed")
        else:
            try:
                root.attributes("-zoomed", True)
            except tk.TclError:
                pass
        apply_windows_titlebar(root)
        root.update_idletasks()
        app._layout_stage()
        root.update_idletasks()
        root.attributes("-alpha", 1.0)
        root.lift()
    except tk.TclError:
        try:
            root.attributes("-alpha", 1.0)
            root.deiconify()
        except Exception:
            pass


def install_camera_cli() -> int:
    """Install/register the bundled BugglesStudio SignalVue Virtual Camera driver from the CLI."""
    res = install_unity_capture(on_status=lambda msg: print(msg, flush=True))
    print(res.message, flush=True)
    return 0 if res.ok else 1


def main() -> None:
    if "--install-camera" in sys.argv[1:]:
        raise SystemExit(install_camera_cli())

    _enable_windows_dpi_awareness()
    set_windows_app_user_model_id()
    cleanup_old_executable()

    global _MUTEX_HANDLE
    mutex = _acquire_single_instance_mutex()
    if mutex is None:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("SignalWin", "SignalWin is already running.")
        root.destroy()
        return
    _MUTEX_HANDLE = mutex

    root = _create_tk_root()
    app = MainWindow(root, on_prepare_relaunch=release_single_instance_mutex)
    _reveal_zoomed(root, app)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        if app._alive:
            app.shutdown()
        try:
            if root.winfo_exists():
                root.destroy()
        except Exception:
            pass
        release_single_instance_mutex()


if __name__ == "__main__":
    main()
