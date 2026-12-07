"""MonitorCanvas & MultiviewPanel — studio-grade 16:9 monitors and 4-slot camera tiles on ModernTtk."""

from __future__ import annotations

import tkinter as tk
from typing import Callable

import modernttk as mtk
from modernttk.icons import create_icon_image
from PIL import Image, ImageDraw, ImageFont, ImageTk

from ..core.compositor import render_preview, render_program, scale_frame
from ..core.media_manager import MediaManager
from ..models.camera_box import CameraBox, CameraBoxCorner, CameraBoxPlacement
from ..models.scaling import ScalingMode
from .theme import COLOR_BLUE, COLOR_GREEN, COLOR_ORANGE, COLOR_RED, monitor_stage_bg, palette


class MonitorCanvas(tk.Canvas):
    """Crisp live Preview or Program viewport with tally border, Enlarge button, and Camera Box drag/resize."""

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        is_program: bool,
        on_toggle_large: Callable[[], None],
    ) -> None:
        super().__init__(
            parent,
            bg="#08090C",
            highlightthickness=2,
            highlightbackground="#2E323D",
            bd=0,
        )
        self.media = media
        self.is_program = is_program
        self._on_toggle_large = on_toggle_large
        self._photo: ImageTk.PhotoImage | None = None
        self._hovered = False
        self._last_border_col = ""

        self._drag_mode: str | None = None
        self._drag_corner: CameraBoxCorner | None = None
        self._drag_start_xy: tuple[float, float] = (0.0, 0.0)
        self._drag_start_place: CameraBoxPlacement | None = None

        self.bind("<Enter>", lambda _e: setattr(self, "_hovered", True))
        self.bind("<Leave>", lambda _e: setattr(self, "_hovered", False))
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_motion)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _can_edit_box(self) -> bool:
        cb = self.media.camera_box
        if not cb.is_on or cb.active_camera_id is None:
            return False
        cue = self.media.program_deck.cue if self.is_program else self.media.preview_deck.cue
        if not CameraBox.shows(
            cb.active_camera_id,
            cue,
            self.media.fading_to_black if self.is_program else False,
            False,
            cb.on_hall,
        ):
            return False
        return cb.layout.program_unlocked if self.is_program else True

    def _current_box_rect(self) -> tuple[float, float, float, float]:
        w = max(1, self.winfo_width())
        h = max(1, self.winfo_height())
        place = self.media.camera_box.layout.live if self.is_program else self.media.camera_box.layout.preview_place
        return CameraBox.frame(float(w), float(h), place)

    def _hit_corner(self, x: float, y: float, fx: float, fy: float, fw: float, fh: float) -> CameraBoxCorner | None:
        tol = 12.0
        for corner, cx, cy in (
            (CameraBoxCorner.TOP_LEFT, fx, fy),
            (CameraBoxCorner.TOP_RIGHT, fx + fw, fy),
            (CameraBoxCorner.BOTTOM_LEFT, fx, fy + fh),
            (CameraBoxCorner.BOTTOM_RIGHT, fx + fw, fy + fh),
        ):
            if abs(x - cx) <= tol and abs(y - cy) <= tol:
                return corner
        return None

    def _on_press(self, e: tk.Event) -> None:
        if 8 <= e.x <= 36 and 8 <= e.y <= 36:
            self._on_toggle_large()
            return
        if not self._can_edit_box():
            return
        fx, fy, fw, fh = self._current_box_rect()
        corner = self._hit_corner(e.x, e.y, fx, fy, fw, fh)
        place = self.media.camera_box.layout.live if self.is_program else self.media.camera_box.layout.preview_place
        if corner is not None:
            self._drag_mode = "resize"
            self._drag_corner = corner
            self._drag_start_xy = (float(e.x), float(e.y))
            self._drag_start_place = place
        elif fx <= e.x <= fx + fw and fy <= e.y <= fy + fh:
            self._drag_mode = "move"
            self._drag_start_xy = (float(e.x), float(e.y))
            self._drag_start_place = place

    def _on_motion(self, e: tk.Event) -> None:
        if self._drag_mode is None or self._drag_start_place is None:
            return
        w = float(max(1, self.winfo_width()))
        h = float(max(1, self.winfo_height()))
        dx = float(e.x) - self._drag_start_xy[0]
        dy = float(e.y) - self._drag_start_xy[1]
        if self._drag_mode == "move":
            new_place = CameraBox.moved(self._drag_start_place, dx, dy, w, h)
        elif self._drag_mode == "resize" and self._drag_corner is not None:
            new_place = CameraBox.resized(self._drag_start_place, self._drag_corner, dx, dy, w, h)
        else:
            return
        if self.is_program:
            self.media.camera_box.layout.set_everywhere(new_place)
        else:
            self.media.camera_box.layout.arrange(new_place)

    def _on_release(self, _e: tk.Event) -> None:
        self._drag_mode = None
        self._drag_corner = None
        self._drag_start_place = None

    def render_tick(self, is_enlarged: bool = False) -> None:
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 24 or h < 24:
            return

        active = (self.media.current_id is not None) if self.is_program else (self.media.preview_id is not None)
        inactive_col = "#343844" if palette().mode == "dark" else "#B4BAC6"
        border_col = (COLOR_RED if self.is_program else COLOR_GREEN) if active else inactive_col
        if border_col != self._last_border_col:
            self._last_border_col = border_col
            self.configure(highlightbackground=border_col, highlightcolor=border_col)

        rgb = render_program(self.media, w, h) if self.is_program else render_preview(self.media, w, h)
        img = Image.fromarray(rgb)
        if self._photo is None or self._photo.width() != w or self._photo.height() != h:
            self._photo = ImageTk.PhotoImage(img)
            self.delete("bg_frame")
            self.create_image(0, 0, anchor="nw", image=self._photo, tags=("bg_frame",))
            self.tag_lower("bg_frame")
        else:
            self._photo.paste(img)
        self.delete("ov")

        # Subtle empty hint when Preview has no cue staged
        if not self.is_program and not active:
            self.create_text(
                w // 2,
                h // 2,
                text="Click a cue to stage on Preview",
                fill="#525866",
                font=("Segoe UI", 9),
                tags=("ov",),
            )

        # Interactive Camera Box handles
        if self._can_edit_box():
            fx, fy, fw, fh = self._current_box_rect()
            show_outline = False
            col = "#FFFFFF"
            dash = ()
            if self.is_program and self.media.camera_box.layout.program_unlocked:
                show_outline, col, dash = True, COLOR_RED, (5, 3)
            elif not self.is_program and self.media.camera_box.layout.staged is not None:
                show_outline, col, dash = True, COLOR_ORANGE, (5, 3)
            elif self._hovered or self._drag_mode is not None:
                show_outline, col = True, "#FFFFFF"
            if show_outline:
                self.create_rectangle(fx, fy, fx + fw, fy + fh, outline=col, width=2, dash=dash, tags=("ov",))
                for cx, cy in ((fx, fy), (fx + fw, fy), (fx, fy + fh), (fx + fw, fy + fh)):
                    self.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill="#FFFFFF", outline=col, width=1.5, tags=("ov",))

        if self._hovered or is_enlarged:
            self.create_rectangle(8, 8, 36, 36, fill="#181B22", outline="#5A6170", width=1, tags=("ov",))
            ico_name = "minimize" if is_enlarged else "maximize"
            self._ov_ico = create_icon_image(ico_name, size=15, color="#FFFFFF", accent="#4CC2FF")
            self.create_image(22, 22, image=self._ov_ico, anchor="center", tags=("ov",))


class MultiviewPanel(tk.Frame):
    """Collapsible CAMERAS row with 4 supersampled 16:9 rounded camera tiles."""

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        on_enlarge_camera: Callable[[str], None],
        on_layout_change: Callable[[], None] | None = None,
    ) -> None:
        bg = monitor_stage_bg()
        super().__init__(parent, bg=bg)
        self.media = media
        self._on_enlarge_camera = on_enlarge_camera
        self._on_layout_change = on_layout_change
        self._photos: list[ImageTk.PhotoImage | None] = [None] * 4
        self._tiles: list[tk.Canvas] = []
        self._empty_cache: dict[tuple[int, int, str], ImageTk.PhotoImage] = {}
        self._tile_size: tuple[int, int] = (224, 126)

        self.media.multiview.retain()

        hdr = tk.Frame(self, bg=bg)
        hdr.pack(fill="x", pady=(6, 4))
        self._hdr = hdr

        p = palette()
        self.toggle_lbl = tk.Label(
            hdr,
            text="▾  CAMERAS",
            bg=bg,
            fg=p.fg_muted,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
        )
        self.toggle_lbl.pack(side="left")
        self.toggle_lbl.bind("<Button-1>", lambda _e: self._toggle_collapse())

        self.grid_frame = tk.Frame(self, bg=bg)
        self.grid_frame.pack(fill="x")
        for i in range(4):
            self.grid_frame.columnconfigure(i, weight=1, uniform="camtile")
            c = tk.Canvas(
                self.grid_frame,
                width=self._tile_size[0],
                height=self._tile_size[1],
                bg=bg,
                highlightthickness=0,
                bd=0,
                cursor="hand2",
            )
            c.grid(row=0, column=i, padx=4)
            c.bind("<Button-1>", lambda e, idx=i: self._on_tile_click(idx, e))
            c.bind("<Double-Button-1>", lambda _e, idx=i: self._on_tile_double_click(idx))
            c.bind("<Button-3>", lambda e, idx=i: self._open_slot_menu(idx, e))
            self._tiles.append(c)

        self._last_tile_sig: list[tuple | None] = [None] * 4
        self._font_cache: dict[int, object] = {}
        self._unsub = mtk.ThemeManager.instance().subscribe(self._on_theme)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._sync_collapse()

    def set_tile_size(self, tile_w: int, tile_h: int) -> None:
        """Apply exact 16:9 pixel dimensions to all 4 camera tiles."""
        tile_w = max(96, int(tile_w))
        tile_h = max(54, int(tile_h))
        if (tile_w, tile_h) == self._tile_size:
            return
        self._tile_size = (tile_w, tile_h)
        for c in self._tiles:
            c.configure(width=tile_w, height=tile_h)
        self._empty_cache.clear()
        self._last_tile_sig = [None] * 4

    def _on_theme(self, p: mtk.ThemePalette) -> None:
        try:
            bg = monitor_stage_bg()
            self.configure(bg=bg)
            self._hdr.configure(bg=bg)
            self.grid_frame.configure(bg=bg)
            self.toggle_lbl.configure(bg=bg, fg=p.fg_muted)
            for c in self._tiles:
                c.configure(bg=bg)
            self._empty_cache.clear()
            self._last_tile_sig = [None] * 4
        except tk.TclError:
            pass

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        self.media.multiview.release()
        if self._unsub:
            self._unsub()
            self._unsub = None

    def _toggle_collapse(self) -> None:
        self.media.multiview.set_show_cameras(not self.media.multiview.show_cameras)
        self._sync_collapse()
        if self._on_layout_change is not None:
            self._on_layout_change()

    def _sync_collapse(self) -> None:
        if self.media.multiview.show_cameras:
            self.toggle_lbl.configure(text="▾  CAMERAS")
            self.grid_frame.pack(fill="x")
        else:
            self.toggle_lbl.configure(text="▸  CAMERAS")
            self.grid_frame.pack_forget()

    def _on_tile_click(self, idx: int, e: tk.Event) -> None:
        slots = self.media.multiview.slots()
        cam_id = slots[idx]
        w = max(1, self._tiles[idx].winfo_width())
        h = max(1, self._tiles[idx].winfo_height())

        if cam_id is None:
            self._open_slot_menu(idx, e)
            return
        if 6 <= e.x <= 28 and 6 <= e.y <= 28:
            self._on_enlarge_camera(cam_id)
            return
        if w - 28 <= e.x <= w - 6 and 6 <= e.y <= 28:
            self._open_slot_menu(idx, e)
            return
        if h - 26 <= e.y <= h - 4:
            if w - 82 <= e.x <= w - 44:
                self.media.send_camera(cam_id, to_program=False)
                return
            if w - 42 <= e.x <= w - 6:
                self.media.send_camera(cam_id, to_program=True)
                return
        self.media.choose_camera(cam_id)

    def _on_tile_double_click(self, idx: int) -> None:
        cam_id = self.media.multiview.slots()[idx]
        if cam_id:
            self.media.send_camera(cam_id, to_program=True)

    def _open_slot_menu(self, idx: int, e: tk.Event) -> None:
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=230)
        slots = self.media.multiview.slots()
        cur = slots[idx]
        used = {c for c in slots if c}

        if cur is not None:
            menu.add_command("Send to Preview", command=lambda: self.media.send_camera(cur, False), icon="monitor_play", bootstyle="success")
            menu.add_command("Send to Program", command=lambda: self.media.send_camera(cur, True), icon="zap", bootstyle="danger")
            menu.add_separator()

        if idx == 0:
            menu.add_command("Main: None (media only)", command=lambda: self.media.set_main_camera("none"))
            for d in self.media.hub.devices:
                menu.add_command(
                    f"Main: {d.name}",
                    command=lambda cid=d.unique_id: self.media.set_main_camera(cid),
                    icon="check" if cur == d.unique_id else None,
                )
        else:
            avail = [d for d in self.media.hub.devices if d.unique_id not in used or d.unique_id == cur]
            for d in avail:
                menu.add_command(
                    d.name,
                    command=lambda cid=d.unique_id: self.media.multiview.set_extra(idx, cid),
                    icon="check" if cur == d.unique_id else None,
                )
            if cur is not None:
                menu.add_separator()
                menu.add_command(
                    "Remove from multiview",
                    command=lambda: self.media.multiview.set_extra(idx, None),
                    icon="trash_2",
                    bootstyle="danger",
                )

        menu.add_separator()
        menu.add_command("Rescan cameras", command=self.media.hub.refresh_devices_async, icon="refresh_ccw")
        menu.popup(e.x_root, e.y_root)

    def _get_empty_tile(self, w: int, h: int, bg_hex: str) -> ImageTk.PhotoImage:
        key = (w, h, bg_hex)
        if key in self._empty_cache:
            return self._empty_cache[key]
        sc = 2
        W, H = w * sc, h * sc
        p = palette()
        card_fill = "#1B1E26" if p.mode == "dark" else "#EBEEF4"
        border = "#2D323E" if p.mode == "dark" else "#C2C9D6"
        fg_muted = "#8B93A4" if p.mode == "dark" else "#5A6270"

        img = Image.new("RGB", (W, H), bg_hex)
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([2, 2, W - 3, H - 3], radius=18, fill=card_fill, outline=border, width=2)

        r = max(18, min(28, H // 8))
        cx, cy = W // 2, H // 2 - int(r * 0.72)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=COLOR_BLUE)
        arm = max(7, int(r * 0.42))
        draw.line([(cx - arm, cy), (cx + arm, cy)], fill="#FFFFFF", width=4)
        draw.line([(cx, cy - arm), (cx, cy + arm)], fill="#FFFFFF", width=4)

        f_sz = max(18, min(24, H // 11))
        fnt = self._font_cache.get(f_sz)
        if fnt is None:
            try:
                fnt = ImageFont.truetype("segoeui.ttf", f_sz)
            except Exception:
                fnt = ImageFont.load_default()
            self._font_cache[f_sz] = fnt
        draw.text((W // 2, cy + r + max(16, int(r * 0.85))), "Add camera", fill=fg_muted, font=fnt, anchor="mm")

        photo = ImageTk.PhotoImage(img.resize((w, h), Image.Resampling.BILINEAR))
        if len(self._empty_cache) > 16:
            self._empty_cache.clear()
        self._empty_cache[key] = photo
        return photo

    def render_tick(self) -> None:
        if not self.media.multiview.show_cameras:
            return
        bg = monitor_stage_bg()
        slots = self.media.multiview.slots()
        pgm_cam = self.media.program_deck.cue.camera_id if self.media.program_deck.cue else None
        pvw_cam = self.media.preview_deck.cue.camera_id if self.media.preview_deck.cue else None

        for idx, canvas in enumerate(self._tiles):
            w = canvas.winfo_width()
            h = canvas.winfo_height()
            if w < 40 or h < 24:
                continue
            cam_id = slots[idx]

            if cam_id is None:
                empty_sig = ("empty", w, h, bg)
                if self._last_tile_sig[idx] == empty_sig:
                    continue
                self._last_tile_sig[idx] = empty_sig
                canvas.delete("all")
                photo = self._get_empty_tile(w, h, bg)
                canvas.create_image(0, 0, anchor="nw", image=photo)
                continue

            self._last_tile_sig[idx] = None
            canvas.delete("all")

            on_pgm = pgm_cam == cam_id
            on_pvw = pvw_cam == cam_id
            border_col = COLOR_RED if on_pgm else (COLOR_GREEN if on_pvw else "#383D4A")

            frame = self.media.hub.latest_frame(cam_id)
            dev = self.media.hub.device_by_id(cam_id)
            label = (f"MAIN · {dev.name}" if idx == 0 else dev.name) if dev else "Not connected"

            raw = Image.new("RGB", (w, h), "#0E1015")
            if frame is not None:
                raw = Image.fromarray(scale_frame(frame, w, h, ScalingMode.FILL))
            else:
                rdraw = ImageDraw.Draw(raw)
                try:
                    fnt = ImageFont.truetype("segoeui.ttf", 10)
                except Exception:
                    fnt = ImageFont.load_default()
                cam_err = self.media.hub.error_for(cam_id)
                if not dev:
                    status_txt = "Not connected"
                elif cam_err and "another app" in cam_err.lower():
                    status_txt = "In use by another app"
                elif cam_id in self.media.hub.silent:
                    status_txt = "No picture yet"
                else:
                    status_txt = "Starting camera…"
                rdraw.text((w // 2, h // 2), status_txt, fill="#8B93A4", font=fnt, anchor="mm")

            # Clean rounded-corner mask against stage bg so active tiles match empty cards
            mask = Image.new("L", (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=9, fill=255)
            img = Image.new("RGB", (w, h), bg)
            img.paste(raw, (0, 0), mask)
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle([1, 1, w - 2, h - 2], radius=9, outline=border_col, width=2 if (on_pgm or on_pvw) else 1)

            try:
                sfnt = ImageFont.truetype("segoeuib.ttf", 9)
            except Exception:
                sfnt = ImageFont.load_default()

            # Top-right subtle slot-menu pill (matches _on_tile_click hit target)
            draw.rounded_rectangle([w - 26, 6, w - 6, 22], radius=4, fill="#111318")
            draw.text((w - 16, 14), "•••", fill="#C8CEDB", font=sfnt, anchor="mm")

            # Bottom-left caption
            short = label[:18] + "…" if len(label) > 18 else label
            draw.rounded_rectangle([6, h - 22, min(w - 86, 14 + len(short) * 6), h - 5], radius=4, fill="#111318")
            draw.text((10, h - 14), short, fill="#FFFFFF", font=sfnt, anchor="lm")

            # Bottom-right PVW / PGM pills
            if w >= 135:
                draw.rounded_rectangle([w - 78, h - 22, w - 44, h - 5], radius=4, fill=COLOR_GREEN)
                draw.text((w - 61, h - 14), "PVW", fill="#FFFFFF", font=sfnt, anchor="mm")
                draw.rounded_rectangle([w - 40, h - 22, w - 6, h - 5], radius=4, fill=COLOR_RED)
                draw.text((w - 23, h - 14), "PGM", fill="#FFFFFF", font=sfnt, anchor="mm")

            self._photos[idx] = ImageTk.PhotoImage(img)
            canvas.create_image(0, 0, anchor="nw", image=self._photos[idx])
