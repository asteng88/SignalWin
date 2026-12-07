"""UpdateDialog — ModernTtk GitHub Releases auto-update dialog for SignalWin."""

from __future__ import annotations

import tempfile
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from typing import Callable

import modernttk as mtk

from ..core.settings_store import SettingsStore
from ..core.updater import (
    GITHUB_RELEASES_PAGE,
    ReleaseInfo,
    download_update_asset,
    is_frozen_executable,
    relaunch_executable,
    replace_executable_in_place,
)
from ..version import APP_VERSION
from .markdown_view import MarkdownView
from .theme import apply_windows_titlebar, install_smooth_resize, palette
from .widgets import safe_after


def _fmt_mb(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 MB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


class UpdateDialog(tk.Toplevel):
    """Modal/non-blocking dialog presenting a new SignalWin GitHub release with 1-click self-update."""

    def __init__(
        self,
        parent: tk.Misc,
        release: ReleaseInfo,
        settings: SettingsStore,
        *,
        on_prepare_relaunch: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.release = release
        self.settings = settings
        self._on_prepare_relaunch = on_prepare_relaunch
        self._cancel_ev = threading.Event()
        self._downloading = False

        self.title(f"Update Available — SignalWin v{release.version}")
        self.geometry("560x440")
        self.minsize(480, 360)
        self.transient(parent)
        self.configure(bg=palette().bg)
        apply_windows_titlebar(self)

        outer = mtk.Frame(self, surface_role="bg")
        outer.pack(fill="both", expand=True, padx=16, pady=14)

        # Header
        hdr = mtk.Frame(outer, surface_role="bg")
        hdr.pack(fill="x", pady=(0, 10))
        mtk.Label(
            hdr,
            text="A new version of SignalWin is available",
            bold=True,
            font_size_delta=3,
            surface_role="bg",
        ).pack(anchor="w")

        ver_row = mtk.Frame(hdr, surface_role="bg")
        ver_row.pack(fill="x", pady=(4, 0))
        mtk.Badge(ver_row, text=f"Current: v{APP_VERSION}", bootstyle="secondary-subtle").pack(side="left", padx=(0, 6))
        mtk.Badge(ver_row, text=f"Latest: v{release.version}", bootstyle="success-subtle").pack(side="left", padx=(0, 8))
        if release.asset_size > 0:
            mtk.Label(
                ver_row,
                text=_fmt_mb(release.asset_size),
                muted=True,
                font_size_delta=-1,
                surface_role="bg",
            ).pack(side="left")

        # Release notes card
        notes_card = mtk.Card(
            outer,
            title=release.name or f"SignalWin {release.tag_name}",
            padding=12,
        )
        notes_card.pack(fill="both", expand=True, pady=(0, 10))
        notes_md = release.body.strip() or "Includes bug fixes and improvements."
        md_view = MarkdownView(notes_card.body, markdown_text=notes_md)
        md_view.pack(fill="both", expand=True)

        # Progress & status area
        self._status_lbl = mtk.Label(
            outer,
            text=(
                "Click “Download & Install” to update automatically and restart SignalWin."
                if (is_frozen_executable() and release.asset_url)
                else "Download the latest compiled SignalWin.exe from GitHub Releases."
            ),
            muted=True,
            font_size_delta=-1,
            surface_role="bg",
            wraplength=520,
            justify="left",
            anchor="w",
        )
        self._status_lbl.pack(fill="x", pady=(0, 6))

        self._pb = mtk.ProgressBar(outer, value=0.0, bootstyle="primary", show_percent=True, width=520)

        # Footer action bar
        foot = mtk.Frame(outer, surface_role="bg")
        foot.pack(fill="x", pady=(4, 0))

        self._skip_btn = mtk.Button(
            foot,
            text="Skip Version",
            icon="close",
            bootstyle="primary-ghost",
            height=30,
            padx=10,
            command=self._skip_version,
        )
        self._skip_btn.pack(side="left")

        mtk.Button(
            foot,
            text="GitHub Releases",
            icon="external_link",
            bootstyle="primary-link",
            height=30,
            padx=8,
            command=lambda: webbrowser.open(release.html_url or GITHUB_RELEASES_PAGE),
        ).pack(side="left", padx=(4, 0))

        can_self_update = is_frozen_executable() and bool(release.asset_url)
        self._install_btn = mtk.Button(
            foot,
            text="Download & Install" if can_self_update else "Open Release Page",
            icon="cloud_download" if can_self_update else "external_link",
            bootstyle="primary-pill",
            height=32,
            padx=14,
            command=self._start_install if can_self_update else self._open_release_page,
        )
        self._install_btn.pack(side="right")

        self._later_btn = mtk.Button(
            foot,
            text="Later",
            bootstyle="primary-outline",
            height=32,
            padx=12,
            command=self._on_close,
        )
        self._later_btn.pack(side="right", padx=(0, 8))

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())
        install_smooth_resize(self)

    def _open_release_page(self) -> None:
        webbrowser.open(self.release.html_url or GITHUB_RELEASES_PAGE)
        self.destroy()

    def _skip_version(self) -> None:
        self.settings.set("updates.skippedVersion", self.release.version)
        self.destroy()

    def _on_close(self) -> None:
        if self._downloading:
            self._cancel_ev.set()
        self.destroy()

    def _start_install(self) -> None:
        if self._downloading or not self.release.asset_url:
            return
        self._downloading = True
        self._cancel_ev.clear()
        self._install_btn.configure_button(text="Downloading…", state="disabled")
        self._skip_btn.configure_button(state="disabled")
        self._later_btn.configure_button(text="Cancel")
        self._pb.pack(fill="x", pady=(0, 8), before=self._later_btn.master)
        self._status_lbl.configure(text=f"Downloading {self.release.asset_name or 'SignalWin.exe'}…")

        asset_url = self.release.asset_url
        exp_size = self.release.asset_size
        exp_sha = self.release.asset_sha256

        def _worker() -> None:
            tmp_dir = Path(tempfile.gettempdir()) / "SignalWinUpdate"
            dest = tmp_dir / (self.release.asset_name or "SignalWin.exe")
            try:
                def _prog(done: int, total: int) -> None:
                    pct = (done * 100.0 / total) if total > 0 else 0.0
                    txt = (
                        f"Downloading {self.release.asset_name or 'SignalWin.exe'} — {_fmt_mb(done)} / {_fmt_mb(total)}"
                        if total > 0
                        else f"Downloading… {_fmt_mb(done)}"
                    )
                    safe_after(self, lambda p=pct, t=txt: self._set_progress(p, t))

                download_update_asset(
                    asset_url,
                    dest,
                    expected_size=exp_size,
                    expected_sha256=exp_sha,
                    cancel_event=self._cancel_ev,
                    on_progress=_prog,
                )
                safe_after(self, lambda: self._finish_install(dest))
            except Exception as exc:
                err_msg = str(exc)
                safe_after(self, lambda m=err_msg: self._on_error(m))

        threading.Thread(target=_worker, name="signalwin-updater", daemon=True).start()

    def _set_progress(self, pct: float, status: str) -> None:
        if not self.winfo_exists():
            return
        try:
            self._pb.set(max(0.0, min(100.0, pct)))
            self._status_lbl.configure(text=status)
        except tk.TclError:
            pass

    def _on_error(self, message: str) -> None:
        if not self.winfo_exists():
            return
        self._downloading = False
        self._status_lbl.configure(text=f"Update failed: {message}")
        self._install_btn.configure_button(text="Retry Download", state="normal")
        self._skip_btn.configure_button(state="normal")
        self._later_btn.configure_button(text="Close")

    def _finish_install(self, downloaded_exe: Path) -> None:
        if not self.winfo_exists():
            return
        try:
            self._status_lbl.configure(text="Installing update and restarting SignalWin…")
            self.update_idletasks()
            new_exe = replace_executable_in_place(downloaded_exe)
            if self._on_prepare_relaunch is not None:
                self._on_prepare_relaunch()
            relaunch_executable(new_exe)
            self.winfo_toplevel().after(50, lambda: self.master.winfo_toplevel().destroy())
        except Exception as exc:
            self._on_error(str(exc))
