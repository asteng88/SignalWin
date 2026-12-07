"""OutputWindowManager (full-screen secondary monitor outputs) & ViewerWindowManager (resizable 16:9 windows).

Ports: OutputWindowManager.swift, ViewerWindowManager.swift, MultiviewView.swift.
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from PIL import Image, ImageTk

from ..core.awake_hold import AwakeHold, AwakeLevel
from ..core.compositor import render_preview, render_program, scale_frame
from ..core.display_manager import DisplayInfo, OutputSource, ScreenRouter, ScreenSettings
from ..core.media_manager import MediaManager
from ..models.scaling import ScalingMode
from .theme import COLOR_GREEN, COLOR_RED, apply_windows_titlebar


class _OutputWindow(tk.Toplevel):
    """Borderless full-screen output window positioned on a secondary Windows display."""

    def __init__(self, root: tk.Misc, display: DisplayInfo, settings: ScreenSettings) -> None:
        super().__init__(root)
        self.display = display
        self.screen_settings = settings
        self.overrideredirect(True)
        self.configure(bg="#000000")
        self.geometry(f"{display.width}x{display.height}+{display.x}+{display.y}")
        self.attributes("-topmost", True)
        self.canvas = tk.Canvas(self, bg="#000000", highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self._photo: ImageTk.PhotoImage | None = None
        self._tile_photos: list[ImageTk.PhotoImage | None] = [None] * 4
        self._pvw_photo: ImageTk.PhotoImage | None = None
        self._pgm_photo: ImageTk.PhotoImage | None = None

    def render(self, media: MediaManager) -> None:
        w = max(1, self.canvas.winfo_width())
        h = max(1, self.canvas.winfo_height())
        src = self.screen_settings.source
        scaling = self.screen_settings.scaling

        if src is OutputSource.MULTIVIEW:
            self._render_multiview(media, w, h)
            return

        if src is OutputSource.PREVIEW:
            rgb = render_preview(media, w, h, scaling=scaling)
        else:
            rgb = render_program(media, w, h, scaling=scaling, hall=True)

        self._photo = ImageTk.PhotoImage(Image.fromarray(rgb))
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo)

    def _render_multiview(self, media: MediaManager, w: int, h: int) -> None:
        self.canvas.delete("all")
        self.canvas.configure(bg="#101012")
        gap = max(8, w // 160)
        top_h = int(h * 0.62)
        half_w = (w - 3 * gap) // 2

        # Preview (top-left) + Program (top-right)
        pvw_rgb = render_preview(media, max(16, half_w), max(16, top_h - 24))
        pgm_rgb = render_program(media, max(16, half_w), max(16, top_h - 24))
        self._pvw_photo = ImageTk.PhotoImage(Image.fromarray(pvw_rgb))
        self._pgm_photo = ImageTk.PhotoImage(Image.fromarray(pgm_rgb))

        self.canvas.create_text(gap + half_w // 2, 12, text="PREVIEW", fill=COLOR_GREEN, font=("Segoe UI", 11, "bold"))
        self.canvas.create_image(gap, 24, anchor="nw", image=self._pvw_photo)
        self.canvas.create_rectangle(gap, 24, gap + half_w, top_h, outline=COLOR_GREEN, width=3)

        x2 = 2 * gap + half_w
        self.canvas.create_text(x2 + half_w // 2, 12, text="PROGRAM", fill=COLOR_RED, font=("Segoe UI", 11, "bold"))
        self.canvas.create_image(x2, 24, anchor="nw", image=self._pgm_photo)
        self.canvas.create_rectangle(x2, 24, x2 + half_w, top_h, outline=COLOR_RED, width=3)

        # Bottom 4 camera tiles
        tile_y = top_h + gap
        tile_h = max(30, h - tile_y - gap)
        tile_w = max(40, (w - 5 * gap) // 4)
        slots = media.multiview.slots()
        pgm_cam = media.program_deck.cue.camera_id if media.program_deck.cue else None
        pvw_cam = media.preview_deck.cue.camera_id if media.preview_deck.cue else None

        for i in range(4):
            tx = gap + i * (tile_w + gap)
            cid = slots[i]
            self.canvas.create_rectangle(tx, tile_y, tx + tile_w, tile_y + tile_h, fill="#0A0A0D", outline="#444")
            if cid:
                frame = media.hub.latest_frame(cid)
                if frame is not None:
                    scaled = scale_frame(frame, tile_w, tile_h, ScalingMode.FILL)
                    self._tile_photos[i] = ImageTk.PhotoImage(Image.fromarray(scaled))
                    self.canvas.create_image(tx, tile_y, anchor="nw", image=self._tile_photos[i])
                col = COLOR_RED if pgm_cam == cid else (COLOR_GREEN if pvw_cam == cid else "#444")
                self.canvas.create_rectangle(tx, tile_y, tx + tile_w, tile_y + tile_h, outline=col, width=3)
            else:
                self.canvas.create_text(tx + tile_w // 2, tile_y + tile_h // 2, text="No camera", fill="#777")


class OutputWindowManager:
    """Manages full-screen output windows synchronized with ScreenRouter."""

    def __init__(self, root: tk.Misc, media: MediaManager, screens: ScreenRouter) -> None:
        self.root = root
        self.media = media
        self.screens = screens
        self._windows: dict[str, _OutputWindow] = {}
        self.screens.on_change.append(self.reconcile)

    def reconcile(self) -> None:
        active = {disp.key: (disp, cfg) for disp, cfg in self.screens.active_outputs()}
        for key in list(self._windows.keys()):
            if key not in active:
                win = self._windows.pop(key)
                try:
                    win.destroy()
                except Exception:
                    pass
        for key, (disp, cfg) in active.items():
            if key in self._windows:
                self._windows[key].screen_settings = cfg
            else:
                self._windows[key] = _OutputWindow(self.root, disp, cfg)

        if self._windows:
            AwakeHold.set("output_windows", AwakeLevel.DISPLAY)
        else:
            AwakeHold.release("output_windows")

    def render_tick(self) -> None:
        for win in list(self._windows.values()):
            try:
                if win.winfo_exists():
                    win.render(self.media)
            except Exception:
                pass

    def close_all(self) -> None:
        if self.reconcile in self.screens.on_change:
            self.screens.on_change.remove(self.reconcile)
        for win in list(self._windows.values()):
            try:
                win.destroy()
            except Exception:
                pass
        self._windows.clear()
        AwakeHold.release("output_windows")


class ViewerWindowManager:
    """Manages resizable 16:9 Program / Preview viewer windows for video-call window sharing."""

    def __init__(self, root: tk.Misc, media: MediaManager, on_change: Callable[[], None] | None = None) -> None:
        self.root = root
        self.media = media
        self._on_change = on_change
        self._windows: dict[str, tuple[tk.Toplevel, tk.Canvas]] = {}
        self._photos: dict[str, ImageTk.PhotoImage] = {}

    def is_open(self, kind: str) -> bool:
        pair = self._windows.get(kind)
        return pair is not None and bool(pair[0].winfo_exists())

    def toggle(self, kind: str) -> None:
        if self.is_open(kind):
            self.close(kind)
        else:
            self.open(kind)

    def open(self, kind: str) -> None:
        if self.is_open(kind):
            self._windows[kind][0].lift()
            return
        win = tk.Toplevel(self.root)
        win.title(f"{kind} Viewer — SignalWin")
        win.configure(bg="#000000")
        apply_windows_titlebar(win)
        offset = 0 if kind == "Program" else 40
        win.geometry(f"640x360+{120 + offset}+{120 + offset}")
        win.minsize(320, 180)
        cv = tk.Canvas(win, bg="#000000", highlightthickness=0, bd=0)
        cv.pack(fill="both", expand=True)
        win.protocol("WM_DELETE_WINDOW", lambda k=kind: self.close(k))
        self._windows[kind] = (win, cv)
        if self._on_change:
            self._on_change()

    def close(self, kind: str) -> None:
        pair = self._windows.pop(kind, None)
        self._photos.pop(kind, None)
        if pair is not None:
            try:
                pair[0].destroy()
            except Exception:
                pass
        if self._on_change:
            self._on_change()

    def render_tick(self) -> None:
        for kind, (win, cv) in list(self._windows.items()):
            try:
                if not win.winfo_exists():
                    self._windows.pop(kind, None)
                    continue
                w = cv.winfo_width()
                h = cv.winfo_height()
                if w < 20 or h < 20:
                    continue
                if kind == "Preview":
                    rgb = render_preview(self.media, w, h, scaling=self.media.call_scaling_mode)
                else:
                    rgb = render_program(self.media, w, h, scaling=self.media.call_scaling_mode, hall=False)
                photo = ImageTk.PhotoImage(Image.fromarray(rgb))
                self._photos[kind] = photo
                cv.delete("all")
                cv.create_image(0, 0, anchor="nw", image=photo)
            except Exception:
                pass

    def close_all(self) -> None:
        for kind in list(self._windows.keys()):
            self.close(kind)
