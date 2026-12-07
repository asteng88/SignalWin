"""ScreenPickerDialog — ModernTtk Windows / Apps / Displays picker with live snapshots."""

from __future__ import annotations

import threading
import tkinter as tk
from typing import Callable

import modernttk as mtk
from PIL import Image, ImageTk

from ..core.screen_capture import (
    DisplaySnapshotInfo,
    WindowSnapshotInfo,
    list_capturable_displays,
    list_capturable_windows,
)
from ..models.screen_target import ScreenTarget, ScreenTargetKind
from .theme import apply_windows_titlebar, palette
from .widgets import safe_after


class ScreenPickerDialog(tk.Toplevel):
    """Modal picker for adding a Window, App, or Display live Screen cue."""

    def __init__(self, parent: tk.Misc, on_choose: Callable[[ScreenTarget], None]) -> None:
        super().__init__(parent)
        self._on_choose = on_choose
        self.title("Show a window, app or display")
        self.geometry("800x560")
        self.minsize(640, 460)
        self.transient(parent)
        self.grab_set()
        p = palette()
        self.configure(bg=p.bg)
        apply_windows_titlebar(self)

        self._thumb_refs: list[ImageTk.PhotoImage] = []

        root = mtk.Frame(self, surface_role="bg")
        root.pack(fill="both", expand=True, padx=16, pady=14)

        mtk.Label(root, text="Show a window, app or display", bold=True, font_size_delta=3, surface_role="bg").pack(
            anchor="w"
        )
        mtk.Label(
            root,
            text="Click a preview card to add it as a live Screen cue. SignalWin’s own windows are excluded.",
            muted=True,
            surface_role="bg",
        ).pack(anchor="w", pady=(2, 10))

        self.nb = mtk.Notebook(root, variant="pills", bootstyle="primary", tab_height=34, surface_role="bg")
        self.nb.pack(fill="both", expand=True)

        t_win = self.nb.add("Windows")
        t_app = self.nb.add("Apps")
        t_disp = self.nb.add("Displays")

        self.win_scroll = mtk.ScrollableFrame(t_win, surface_role="bg", padding=8)
        self.win_scroll.pack(fill="both", expand=True)
        self.app_scroll = mtk.ScrollableFrame(t_app, surface_role="bg", padding=8)
        self.app_scroll.pack(fill="both", expand=True)
        self.disp_scroll = mtk.ScrollableFrame(t_disp, surface_role="bg", padding=8)
        self.disp_scroll.pack(fill="both", expand=True)

        foot = mtk.Frame(root, surface_role="bg")
        foot.pack(fill="x", pady=(10, 0))
        self.status_lbl = mtk.Label(foot, text="Capturing previews…", muted=True, surface_role="bg")
        self.status_lbl.pack(side="left")
        mtk.Button(foot, text="Cancel", icon="close", bootstyle="danger-outline", height=32, command=self.destroy).pack(side="right")
        mtk.Button(
            foot,
            text="Refresh",
            icon="refresh_ccw",
            bootstyle="primary-subtle",
            height=32,
            command=self.reload,
        ).pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda _e: self.destroy())
        self.reload()

    def reload(self) -> None:
        self.status_lbl.configure(text="Capturing previews…")

        def _work() -> None:
            wins = list_capturable_windows(include_thumbnails=True)
            disps = list_capturable_displays(include_thumbnails=True)
            safe_after(self, lambda: self._populate(wins, disps))

        threading.Thread(target=_work, daemon=True).start()

    def _populate(self, wins: list[WindowSnapshotInfo], disps: list[DisplaySnapshotInfo]) -> None:
        if not self.winfo_exists():
            return
        self._thumb_refs.clear()
        self.status_lbl.configure(text=f"{len(wins)} window(s), {len(disps)} display(s)")

        self._fill_grid(
            self.win_scroll.body,
            [
                (
                    f"{w.app_name}: {w.title}" + (" · minimized" if w.is_minimized else ""),
                    w.thumbnail,
                    ScreenTarget(
                        kind=ScreenTargetKind.WINDOW,
                        bundle_id=w.exe_name,
                        app_name=w.app_name,
                        window_title=w.title,
                        window_id=w.hwnd,
                    ),
                )
                for w in wins
            ],
        )

        seen_apps: dict[str, WindowSnapshotInfo] = {}
        for w in wins:
            if w.exe_name and w.exe_name not in seen_apps:
                seen_apps[w.exe_name] = w
        self._fill_grid(
            self.app_scroll.body,
            [
                (
                    f"{w.app_name}\nAll windows of this app",
                    w.thumbnail,
                    ScreenTarget(kind=ScreenTargetKind.APP, bundle_id=w.exe_name, app_name=w.app_name),
                )
                for w in seen_apps.values()
            ],
        )

        self._fill_grid(
            self.disp_scroll.body,
            [
                (
                    f"{d.name} ({d.rect[2]} × {d.rect[3]})",
                    d.thumbnail,
                    ScreenTarget(kind=ScreenTargetKind.DISPLAY, display_id=d.display_id, display_name=d.name),
                )
                for d in disps
            ],
        )

    def _fill_grid(self, parent: tk.Misc, cards: list[tuple[str, Image.Image | None, ScreenTarget]]) -> None:
        for c in parent.winfo_children():
            c.destroy()
        if not cards:
            mtk.Label(parent, text="Nothing found.", muted=True, surface_role="bg").pack(pady=30)
            return
        p = palette()
        cols = 3
        for col in range(cols):
            parent.columnconfigure(col, weight=1, uniform="scpick")
        for idx, (label, thumb, target) in enumerate(cards):
            r, c = divmod(idx, cols)
            card = tk.Frame(
                parent,
                bg=p.surface,
                highlightthickness=1,
                highlightbackground=p.border,
                padx=8,
                pady=8,
                cursor="hand2",
            )
            card.grid(row=r, column=c, sticky="nsew", padx=6, pady=6)
            cv = tk.Canvas(card, width=212, height=118, bg="#0E1015", highlightthickness=0)
            cv.pack(fill="x")
            if thumb is not None:
                im = thumb.resize((212, 118), Image.Resampling.LANCZOS)
                tk_im = ImageTk.PhotoImage(im)
                self._thumb_refs.append(tk_im)
                cv.create_image(106, 59, image=tk_im)
            else:
                cv.create_text(106, 59, text="Display", fill="#888", font=("Segoe UI", 10))
            lbl = tk.Label(
                card,
                text=label,
                bg=p.surface,
                fg=p.fg,
                font=("Segoe UI", 9),
                wraplength=204,
                justify="left",
                anchor="w",
            )
            lbl.pack(fill="x", pady=(6, 0))
            for w in (card, cv, lbl):
                w.bind("<Button-1>", lambda _e, t=target: self._pick(t))

    def _pick(self, target: ScreenTarget) -> None:
        self._on_choose(target)
        self.destroy()
