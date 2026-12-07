"""CueListPanel — Professional ModernTtk cue list sidebar (replaces legacy Tk widgets)."""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog
from typing import Callable

import modernttk as mtk
from modernttk.icons import create_icon_image
from modernttk.utils import blend_colors, create_rounded_rect_image, hex_to_rgb
from PIL import Image, ImageDraw, ImageFont, ImageTk

from ..core.media_manager import MediaManager, SwitchTransition
from ..jw.songs_and_videos import VideoDownloadManager
from ..models.cue_filter import CueFilter
from ..models.media_item import EndAction, MediaItem, MediaType
from .meeting_sections import MeetingSectionStyle, get_section_badge_photo, section_for_cue_source
from .theme import COLOR_GREEN, COLOR_ORANGE, COLOR_RED, apply_windows_titlebar, palette
from .widgets import Divider, DownloadingIndicator, ThumbnailCache, draw_downloading_glyph, format_time, safe_after

_END_ROLE_MAP: dict[EndAction, str] = {
    EndAction.FREEZE: "primary",
    EndAction.STOP: "danger",
    EndAction.NEXT: "success",
    EndAction.LOOP: "primary",
    EndAction.CAMERA: "primary",
}

CARD_HEIGHT = 72
CONN_HEIGHT = 44
THUMB_W = 76
THUMB_H = 44


def _ellipsize(text: str, font: tkfont.Font, max_width: int) -> str:
    """Truncate text with an ellipsis so its rendered width never exceeds max_width."""
    if max_width <= 12 or not text:
        return ""
    if font.measure(text) <= max_width:
        return text
    ell = "…"
    ell_w = font.measure(ell)
    if ell_w >= max_width:
        return ell
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid]) + ell_w <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ell


def _render_thumbnail_badge(
    pil_img: Image.Image | None,
    item: MediaItem,
    is_pgm: bool,
    is_pvw: bool,
    width: int = THUMB_W,
    height: int = THUMB_H,
) -> Image.Image:
    """Render a 2x supersampled crisp 16:9 rounded cue thumbnail with optional PGM/PRV pill."""
    sc = 2
    W, H = width * sc, height * sc
    canvas = Image.new("RGBA", (W, H), (22, 24, 30, 255))

    if pil_img is not None:
        src = pil_img.convert("RGBA")
        sw, sh = src.size
        ratio = max(W / max(1, sw), H / max(1, sh))
        nw, nh = int(round(sw * ratio)), int(round(sh * ratio))
        res = src.resize((nw, nh), Image.Resampling.LANCZOS)
        canvas.paste(res, ((W - nw) // 2, (H - nh) // 2))
    else:
        draw_bg = ImageDraw.Draw(canvas)
        tag = "DL" if item.needs_download else ("!" if item.is_missing else (
            "AUD" if item.is_audio else item.type.value[:3].upper()
        ))
        col = COLOR_ORANGE if (item.needs_download or item.is_missing) else item.tint_hex
        try:
            fnt = ImageFont.truetype("segoeuib.ttf", 22)
        except Exception:
            fnt = ImageFont.load_default()
        draw_bg.text((W // 2, H // 2), tag, fill=col, font=fnt, anchor="mm")

    draw = ImageDraw.Draw(canvas)
    if is_pgm or is_pvw:
        bcol = COLOR_RED if is_pgm else COLOR_GREEN
        btxt = "PGM" if is_pgm else "PRV"
        draw.rounded_rectangle([10, H - 34, 70, H - 8], radius=10, fill=bcol)
        try:
            bfnt = ImageFont.truetype("segoeuib.ttf", 17)
        except Exception:
            bfnt = ImageFont.load_default()
        draw.text((40, H - 21), btxt, fill="#FFFFFF", font=bfnt, anchor="mm")

    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, W - 1, H - 1], radius=14, fill=255)
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    out.paste(canvas, (0, 0), mask)
    ImageDraw.Draw(out).rounded_rectangle(
        [0, 0, W - 1, H - 1],
        radius=14,
        outline=(255, 255, 255, 42),
        width=2,
    )
    return out.resize((width, height), Image.Resampling.LANCZOS)


def _composite_rgba_on_hex(rgba: Image.Image, bg_hex: str) -> Image.Image:
    """Composite a small RGBA image onto an opaque hex color for crisp Tk rendering."""
    bg = Image.new("RGBA", rgba.size, (*hex_to_rgb(bg_hex), 255))
    return Image.alpha_composite(bg, rgba).convert("RGB")


class _CueDashboardCard(tk.Canvas):
    """ModernTtk dashboard-card style cue row.

    Renders the rounded elevated card, 4px left vertical semantic accent pill,
    optional checkbox, cue number, 16:9 thumbnail, full-width ellipsized
    title/detail, and subtle hover-only up/down playlist reorder buttons.
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        number: int,
        item: MediaItem,
        detail: str,
        thumb_rgba: Image.Image,
        is_sel: bool,
        is_pgm: bool,
        is_pvw: bool,
        selecting: bool,
        can_move_up: bool,
        can_move_down: bool,
        on_card_click: Callable[[MediaItem, tk.Event], None],
        on_double_click: Callable[[MediaItem], None],
        on_context_menu: Callable[[MediaItem, tk.Event], None],
        on_toggle_check: Callable[[MediaItem], None],
        on_move_up: Callable[[MediaItem], None],
        on_move_down: Callable[[MediaItem], None],
        dl_state: str = "",  # "", "active", "queued"
        dl_progress: float = 0.0,
        dl_phase: int = 0,
        parent_bg_override: str | None = None,
    ) -> None:
        self._parent_bg_override = parent_bg_override
        super().__init__(
            parent,
            height=CARD_HEIGHT,
            width=320,
            bd=0,
            highlightthickness=0,
            bg=parent_bg_override or palette().bg,
            cursor="hand2",
        )
        self.number = number
        self.item = item
        self.detail = detail
        self._thumb_rgba = thumb_rgba
        self.is_sel = is_sel
        self.is_pgm = is_pgm
        self.is_pvw = is_pvw
        self.selecting = selecting
        self._can_move_up = can_move_up
        self._can_move_down = can_move_down
        self.dl_state = dl_state
        self.dl_progress = dl_progress
        self.dl_phase = dl_phase

        self._on_card_click = on_card_click
        self._on_double_click = on_double_click
        self._on_context_menu = on_context_menu
        self._on_toggle_check = on_toggle_check
        self._on_move_up = on_move_up
        self._on_move_down = on_move_down

        self._hover_zone: str | None = None
        self._chk_rect: tuple[int, int, int, int] | None = None
        self._up_rect: tuple[int, int, int, int] | None = None
        self._dn_rect: tuple[int, int, int, int] | None = None
        self._thumb_center: tuple[float, float] = (0.0, 0.0)
        self._det_item_id: int | None = None
        self._avail_w: int = 120
        self._img_refs: list[ImageTk.PhotoImage] = []
        self._last_w: int = 0
        self._cfg_job: str | None = None

        self._font_num = tkfont.Font(family="Segoe UI Semibold", size=10)
        self._font_title = tkfont.Font(family="Segoe UI Semibold", size=10)
        self._font_detail = tkfont.Font(family="Segoe UI", size=8)

        self.bind("<Configure>", self._on_configure)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Double-Button-1>", self._on_dbl_click)
        self.bind("<Button-3>", self._on_right_click)

        self._redraw()

    @staticmethod
    def _hit(rect: tuple[int, int, int, int] | None, x: int, y: int) -> bool:
        if rect is None:
            return False
        return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]

    def _zone_at(self, x: int, y: int) -> str:
        if self._hit(self._chk_rect, x, y):
            return "chk"
        if self._hit(self._up_rect, x, y):
            return "up"
        if self._hit(self._dn_rect, x, y):
            return "dn"
        return "card"

    def _on_configure(self, event: tk.Event) -> None:
        if event.width != self._last_w and event.width > 20 and self._cfg_job is None:
            try:
                self._cfg_job = self.after_idle(self._flush_configure)
            except tk.TclError:
                self._cfg_job = None

    def _flush_configure(self) -> None:
        self._cfg_job = None
        if self.winfo_exists() and self.winfo_width() != self._last_w:
            self._redraw()

    def _on_motion(self, event: tk.Event) -> None:
        zone = self._zone_at(event.x, event.y)
        if zone != self._hover_zone:
            self._hover_zone = zone
            self._redraw()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._hover_zone is not None:
            self._hover_zone = None
            self._redraw()

    def _on_click(self, event: tk.Event) -> None:
        zone = self._zone_at(event.x, event.y)
        if zone == "chk":
            self._on_toggle_check(self.item)
        elif zone == "up" and self._can_move_up:
            self._on_move_up(self.item)
        elif zone == "dn" and self._can_move_down:
            self._on_move_down(self.item)
        else:
            self._on_card_click(self.item, event)

    def _on_dbl_click(self, event: tk.Event) -> None:
        zone = self._zone_at(event.x, event.y)
        if zone == "card":
            self._on_double_click(self.item)

    def _on_right_click(self, event: tk.Event) -> None:
        self._on_context_menu(self.item, event)

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        p = palette()
        dark = p.mode == "dark"
        parent_bg = self._parent_bg_override or p.bg
        self.configure(bg=parent_bg)
        self.delete("all")
        self._img_refs.clear()
        self._chk_rect = None
        self._up_rect = None
        self._dn_rect = None

        w = max(self.winfo_width(), 240)
        h = CARD_HEIGHT
        self._last_w = w

        # 1. Dashboard card surface & semantic border
        card_fill = p.surface
        border_col = p.border
        border_w = 1

        if self.is_pgm:
            card_fill = blend_colors(p.surface, p.danger, 0.11 if dark else 0.06)
            border_col = blend_colors(p.border, p.danger, 0.78)
        elif self.is_pvw:
            card_fill = blend_colors(p.surface, p.success, 0.09 if dark else 0.05)
            border_col = blend_colors(p.border, p.success, 0.68)

        if self.is_sel:
            card_fill = blend_colors(card_fill, p.primary, 0.15 if dark else 0.10)
            border_col = p.primary
            border_w = 2

        if self._hover_zone is not None:
            card_fill = blend_colors(card_fill, p.fg if dark else p.primary, 0.045)
            if not (self.is_sel or self.is_pgm or self.is_pvw):
                border_col = p.border_strong

        bg_img = create_rounded_rect_image(
            w,
            h,
            p.radius_lg,
            fill_hex=card_fill,
            border_hex=border_col,
            border_width=border_w,
            bg_hex=parent_bg,
        )
        self._img_refs.append(bg_img)
        self.create_image(0, 0, image=bg_img, anchor="nw")

        # 2. ModernTtk signature 4px left vertical accent pill bar
        if self.is_pgm:
            accent_col = p.danger
        elif self.is_pvw:
            accent_col = p.success
        elif self.is_sel or self.dl_state == "active":
            accent_col = p.primary
        elif self.dl_state == "queued":
            accent_col = blend_colors(card_fill, p.primary, 0.72)
        elif self.item.is_missing or self.item.needs_download:
            accent_col = p.warning
        else:
            accent_col = self.item.tint_hex

        bar_h = h - 22
        bar_img = create_rounded_rect_image(
            4,
            bar_h,
            2,
            fill_hex=accent_col,
            bg_hex=card_fill,
        )
        self._img_refs.append(bar_img)
        self.create_image(10, (h - bar_h) // 2, image=bar_img, anchor="nw")

        cx = 22

        # 3. Optional multi-select checkbox
        if self.selecting:
            cb_s = 16
            cb_y = (h - cb_s) // 2
            chk_fill = p.primary if self.is_sel else p.input_bg
            chk_border = p.primary if self.is_sel else (
                p.primary if self._hover_zone == "chk" else p.border_strong
            )
            chk_img = create_rounded_rect_image(
                cb_s,
                cb_s,
                4,
                fill_hex=chk_fill,
                border_hex=chk_border,
                border_width=1,
                bg_hex=card_fill,
            )
            self._img_refs.append(chk_img)
            self.create_image(cx, cb_y, image=chk_img, anchor="nw")
            if self.is_sel:
                chk_fg = p.role_text("primary")
                self.create_line(
                    cx + 3.5, cb_y + 8.5,
                    cx + 6.5, cb_y + 11.5,
                    cx + 12.5, cb_y + 4.5,
                    fill=chk_fg,
                    width=2,
                    capstyle="round",
                    joinstyle="round",
                )
            self._chk_rect = (cx - 4, cb_y - 4, cx + cb_s + 4, cb_y + cb_s + 4)
            cx += cb_s + 8

        # 4. 1-based cue index
        num_col = (
            p.primary if self.is_sel else (
                p.danger if self.is_pgm else (p.success if self.is_pvw else p.fg_muted)
            )
        )
        num_w = 20 if self.number < 100 else 26
        self.create_text(
            cx + num_w - 4,
            h // 2,
            text=str(self.number),
            fill=num_col,
            font=self._font_num,
            anchor="e",
        )
        cx += num_w + 4

        # 5. Rounded 16:9 thumbnail (or live animated downloading emblem when actively downloading)
        thumb_y = (h - THUMB_H) // 2
        self._thumb_center = (cx + THUMB_W / 2.0, thumb_y + THUMB_H / 2.0)
        if self.dl_state in ("active", "queued"):
            tile_fill = "#121722" if dark else "#E6EEF8"
            tile_bdr = p.primary if self.dl_state == "active" else blend_colors(tile_fill, p.primary, 0.45)
            tile_img = create_rounded_rect_image(
                THUMB_W,
                THUMB_H,
                8,
                fill_hex=tile_fill,
                border_hex=tile_bdr,
                border_width=1,
                bg_hex=card_fill,
            )
            self._img_refs.append(tile_img)
            self.create_image(cx, thumb_y, image=tile_img, anchor="nw")
            self._draw_dl_thumb_glyph()
        else:
            thumb_rgb = _composite_rgba_on_hex(self._thumb_rgba, card_fill)
            tk_thumb = ImageTk.PhotoImage(thumb_rgb)
            self._img_refs.append(tk_thumb)
            self.create_image(cx, thumb_y, image=tk_thumb, anchor="nw")
        cx += THUMB_W + 12

        # 6. Hover-only compact ↑ / ↓ playlist reorder buttons on far right
        right_limit = w - 14
        if self._hover_zone is not None and (self._can_move_up or self._can_move_down):
            bw, bh = 22, 22
            bx = w - 10 - bw
            right_limit = bx - 8
            for kind, enabled, by, ico_name in (
                ("up", self._can_move_up, 11, "chevron_up"),
                ("dn", self._can_move_down, h - 11 - bh, "chevron_down"),
            ):
                if not enabled:
                    continue
                is_hov = self._hover_zone == kind
                bfill = blend_colors(card_fill, p.primary, 0.24 if is_hov else 0.10)
                bbdr = blend_colors(card_fill, p.primary, 0.65 if is_hov else 0.30)
                bimg = create_rounded_rect_image(bw, bh, 6, fill_hex=bfill, border_hex=bbdr, border_width=1, bg_hex=card_fill)
                self._img_refs.append(bimg)
                self.create_image(bx, by, image=bimg, anchor="nw")
                ico = create_icon_image(ico_name, size=12, color=p.primary if is_hov else p.fg_muted)
                self._img_refs.append(ico)
                self.create_image(bx + bw // 2, by + bh // 2, image=ico, anchor="center")
                if kind == "up":
                    self._up_rect = (bx - 2, by - 2, bx + bw + 2, by + bh + 2)
                else:
                    self._dn_rect = (bx - 2, by - 2, bx + bw + 2, by + bh + 2)

        # 7. Crisp full-width single-line ellipsized Title + Detail subtitle
        avail_w = max(48, right_limit - cx)
        self._avail_w = avail_w
        self._det_item_id = None
        title_txt = _ellipsize(self.item.name, self._font_title, avail_w)
        detail_str = self._downloading_detail_text() if self.dl_state in ("active", "queued") else self.detail
        if detail_str:
            self.create_text(
                cx,
                25,
                text=title_txt,
                fill=p.fg,
                font=self._font_title,
                anchor="w",
            )
            if self.dl_state == "active":
                det_col = p.primary
            elif self.dl_state == "queued":
                det_col = blend_colors(p.fg_muted, p.primary, 0.55)
            elif self.item.is_missing or self.item.needs_download:
                det_col = p.warning
            else:
                det_col = p.fg_muted
            det_txt = _ellipsize(detail_str, self._font_detail, avail_w)
            self._det_item_id = self.create_text(
                cx,
                47,
                text=det_txt,
                fill=det_col,
                font=self._font_detail,
                anchor="w",
            )
        else:
            self.create_text(
                cx,
                h // 2,
                text=title_txt,
                fill=p.fg,
                font=self._font_title,
                anchor="w",
            )

    def _downloading_detail_text(self) -> str:
        dots = "." * ((self.dl_phase // 6) % 3 + 1)
        if self.dl_state == "active":
            pct = int(round(max(0.0, min(1.0, self.dl_progress)) * 100))
            if pct > 0:
                return f"Downloading{dots} {pct}%"
            return f"Downloading{dots}"
        return f"Downloading (queued){dots}"

    def _draw_dl_thumb_glyph(self) -> None:
        self.delete("dl_anim")
        p = palette()
        tile_fill = "#121722" if p.mode == "dark" else "#E6EEF8"
        tcx, tcy = self._thumb_center
        if self.dl_state == "active":
            draw_downloading_glyph(
                self,
                tcx,
                tcy,
                14.0,
                self.dl_phase,
                accent_hex=p.primary,
                track_hex=blend_colors(tile_fill, p.primary, 0.26),
                bg_hex=tile_fill,
                progress=self.dl_progress,
                tag="dl_anim",
            )
        elif self.dl_state == "queued":
            draw_downloading_glyph(
                self,
                tcx,
                tcy,
                13.0,
                self.dl_phase // 2,
                accent_hex=blend_colors(p.fg_muted, p.primary, 0.65),
                track_hex=blend_colors(tile_fill, p.primary, 0.18),
                bg_hex=tile_fill,
                tag="dl_anim",
            )

    def tick_download_anim(self, phase: int, progress: float) -> None:
        """Lightweight in-place animation tick (zero full-card rebuild)."""
        if not self.winfo_exists() or self.dl_state not in ("active", "queued"):
            return
        self.dl_phase = phase
        if self.dl_state == "active":
            self.dl_progress = progress
        try:
            self._draw_dl_thumb_glyph()
            if self._det_item_id is not None:
                det_txt = _ellipsize(self._downloading_detail_text(), self._font_detail, self._avail_w)
                self.itemconfigure(self._det_item_id, text=det_txt)
        except tk.TclError:
            pass


class _CueTransitionConnector(tk.Canvas):
    """Visual playlist flow connector box rendered between cues showing what happens next.

    Displays a vertical flow stem, rounded transition pill (e.g. 'Fade to Next Cue',
    'Fade to Black', 'Cut to Main Camera', 'Loop Continuously', or quiet 'Stay on Screen'),
    an inline 1-click Fade/Cut switch when applicable, and a downward flow arrow into the
    next cue whenever the cue automatically advances.
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        item: MediaItem,
        next_item: MediaItem | None,
        on_open_menu: Callable[[MediaItem, MediaItem | None, tuple[int, int]], None],
        on_toggle_fade: Callable[[MediaItem], None],
        is_after_loop: bool = False,
        chains_to_after_loop: bool = False,
        parent_bg_override: str | None = None,
    ) -> None:
        self._is_after_loop = is_after_loop
        self._chains_to_after_loop = chains_to_after_loop
        self._parent_bg_override = parent_bg_override
        self._conn_h = 38 if (is_after_loop or chains_to_after_loop) else CONN_HEIGHT
        super().__init__(
            parent,
            height=self._conn_h,
            width=320,
            bd=0,
            highlightthickness=0,
            bg=parent_bg_override or palette().bg,
            cursor="hand2",
        )
        self.item = item
        self.next_item = next_item
        self._on_open_menu = on_open_menu
        self._on_toggle_fade = on_toggle_fade

        self._hover_zone: str | None = None
        self._box_rect: tuple[int, int, int, int] | None = None
        self._fade_rect: tuple[int, int, int, int] | None = None
        self._img_refs: list[ImageTk.PhotoImage] = []
        self._last_w: int = 0
        self._cfg_job: str | None = None

        self._font_main = tkfont.Font(family="Segoe UI Semibold", size=8)
        self._font_badge = tkfont.Font(family="Segoe UI Semibold", size=8)

        self.bind("<Configure>", self._on_configure)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Button-3>", self._on_click)
        self._redraw()

    @staticmethod
    def _hit(rect: tuple[int, int, int, int] | None, x: int, y: int) -> bool:
        if rect is None:
            return False
        return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]

    def _zone_at(self, x: int, y: int) -> str | None:
        if self._hit(self._fade_rect, x, y):
            return "fade"
        if self._hit(self._box_rect, x, y):
            return "box"
        return None

    def _on_configure(self, event: tk.Event) -> None:
        if event.width != self._last_w and event.width > 20 and self._cfg_job is None:
            try:
                self._cfg_job = self.after_idle(self._flush_configure)
            except tk.TclError:
                self._cfg_job = None

    def _flush_configure(self) -> None:
        self._cfg_job = None
        if self.winfo_exists() and self.winfo_width() != self._last_w:
            self._redraw()

    def _on_motion(self, event: tk.Event) -> None:
        z = self._zone_at(event.x, event.y)
        if z != self._hover_zone:
            self._hover_zone = z
            self._redraw()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._hover_zone is not None:
            self._hover_zone = None
            self._redraw()

    def _can_inline_fade(self) -> bool:
        if self._is_after_loop:
            return self.item.after_loop.can_fade
        return self.item.on_end.can_fade

    def _on_click(self, event: tk.Event) -> None:
        zone = self._zone_at(event.x, event.y)
        if zone == "fade" and self._can_inline_fade():
            self._on_toggle_fade(self.item)
            return
        if self._box_rect is not None:
            ax = self.winfo_rootx() + self._box_rect[0]
            ay = self.winfo_rooty() + self._box_rect[3] + 2
        else:
            ax, ay = event.x_root, event.y_root
        self._on_open_menu(self.item, self.next_item, (ax, ay))

    def _describe_transition(self) -> tuple[str, str, str, bool]:
        """Return (label, icon_name, role, flows_to_next)."""
        if self._is_after_loop:
            act = self.item.after_loop
            verb = "Fade" if self.item.end_fade else "Cut"
            hold_s = int(round(self.item.hold_seconds)) if act.can_wait else 0
            hold_tag = f" · after {hold_s}s" if hold_s > 0 else ""
            if act is EndAction.NEXT:
                if self.next_item is not None:
                    return (f"Then: {verb} to Next Cue{hold_tag}", "skip_forward", "success", True)
                return (f"Then: {verb} to Next (add cue below){hold_tag}", "skip_forward", "muted", False)
            if act is EndAction.STOP:
                return (f"Then: {verb} to Black{hold_tag}", "moon", "danger", False)
            if act is EndAction.CAMERA:
                return (f"Then: {verb} to Main Camera{hold_tag}", "webcam", "primary", False)
            return ("Then: Freeze Last Frame (click to chain…)", "pause", "muted", False)

        act = self.item.on_end
        is_img = self.item.type is MediaType.IMAGE
        verb = "Fade" if self.item.end_fade else "Cut"
        hold_s = int(round(self.item.hold_seconds)) if act.can_wait else 0
        hold_tag = f" · after {hold_s}s" if hold_s > 0 else (" · set wait" if (is_img and act.can_wait) else "")

        if act is EndAction.NEXT:
            if self.next_item is not None:
                return (f"{verb} to Next Cue{hold_tag}", "skip_forward", "success", True)
            return (f"{verb} to Next (add cue below){hold_tag}", "skip_forward", "muted", False)
        if act is EndAction.STOP:
            return (f"{verb} to Black{hold_tag}", "moon", "danger", False)
        if act is EndAction.CAMERA:
            return (f"{verb} to Main Camera{hold_tag}", "webcam", "primary", False)
        if act is EndAction.LOOP:
            n = int(getattr(self.item, "loop_count", 0) or 0)
            if n > 0:
                lbl = "Loop 1 time" if n == 1 else f"Loop {n} times"
                return (lbl, "repeat_1", "primary", False)
            return ("Loop Continuously", "repeat", "primary", False)
        # EndAction.FREEZE (manual)
        lbl = "Stay on Screen (manual)" if is_img else "Freeze Last Frame (manual)"
        return (lbl, "pause", "muted", False)

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        p = palette()
        dark = p.mode == "dark"
        bg = self._parent_bg_override or p.bg
        self.configure(bg=bg)
        self.delete("all")
        self._img_refs.clear()
        self._box_rect = None
        self._fade_rect = None

        w = max(self.winfo_width(), 240)
        h = self._conn_h
        self._last_w = w
        mid_x = w // 2

        label, ico_name, role, flows_to_next = self._describe_transition()
        is_muted = role == "muted"
        hovered_box = self._hover_zone == "box"
        hovered_fade = self._hover_zone == "fade"

        if is_muted:
            stem_col = p.border_strong if (hovered_box or hovered_fade) else p.border
            box_fill = blend_colors(p.surface, p.fg if dark else p.primary, 0.06 if hovered_box else 0.0)
            box_border = p.border_strong if hovered_box else p.border
            fg_col = p.fg if hovered_box else p.fg_muted
        else:
            rcol = p.role_color(role)
            stem_col = blend_colors(bg, rcol, 0.72)
            box_fill = blend_colors(
                p.surface,
                rcol,
                (0.20 if hovered_box else 0.13) if dark else (0.14 if hovered_box else 0.09),
            )
            box_border = blend_colors(
                p.surface,
                rcol,
                (0.75 if hovered_box else 0.48) if dark else (0.58 if hovered_box else 0.34),
            )
            fg_col = blend_colors(rcol, "#ffffff", 0.24) if dark else rcol

        box_x0 = 18
        box_x1 = w - 18
        box_y0 = 4 if self._is_after_loop else 7
        box_h = 26
        box_y1 = box_y0 + box_h
        box_w = max(120, box_x1 - box_x0)

        # 1. Top vertical stem coming out of the previous cue card (or Loop box above)
        if is_muted and not self._is_after_loop:
            self.create_line(mid_x, 0, mid_x, box_y0, fill=stem_col, width=2, dash=(2, 2))
        else:
            top_col = blend_colors(bg, p.primary, 0.72) if (self._is_after_loop and is_muted) else stem_col
            self.create_line(mid_x, 0, mid_x, box_y0, fill=top_col, width=2)

        # 2. Bottom flow line + crisp arrowhead pointing into the next cue card (or straight down into Then box)
        if self._chains_to_after_loop:
            self.create_line(mid_x, box_y1, mid_x, h, fill=stem_col, width=2)
        elif flows_to_next:
            self.create_line(mid_x, box_y1, mid_x, h - 5, fill=stem_col, width=2)
            self.create_polygon(
                mid_x - 5, h - 6,
                mid_x + 5, h - 6,
                mid_x, h - 1,
                fill=stem_col,
                outline="",
            )
        elif self.next_item is not None and not is_muted:
            # Small quiet stop-cap dot underneath box when sequence branches/stops before next cue
            self.create_line(mid_x, box_y1, mid_x, box_y1 + 4, fill=stem_col, width=2)
            self.create_oval(mid_x - 2, box_y1 + 3, mid_x + 2, box_y1 + 7, fill=stem_col, outline="")

        # 3. Rounded transition box between cues
        box_img = create_rounded_rect_image(
            box_w,
            box_h,
            box_h // 2,
            fill_hex=box_fill,
            border_hex=box_border,
            border_width=1,
            bg_hex=bg,
        )
        self._img_refs.append(box_img)
        self.create_image(box_x0, box_y0, image=box_img, anchor="nw")
        self._box_rect = (box_x0, box_y0, box_x1, box_y1)

        cy = box_y0 + box_h // 2

        # 4. Left semantic icon inside transition box
        ico = create_icon_image(ico_name, size=12, color=fg_col)
        self._img_refs.append(ico)
        self.create_image(box_x0 + 14, cy, image=ico, anchor="center")

        # 5. Right dropdown chevron + optional 1-click [Fade]/[Cut] inline toggle badge
        chev = create_icon_image("chevron_down", size=11, color=fg_col)
        self._img_refs.append(chev)
        self.create_image(box_x1 - 13, cy, image=chev, anchor="center")
        text_right = box_x1 - 24

        if self._can_inline_fade():
            badge_txt = "Fade" if self.item.end_fade else "Cut"
            bw = max(42, self._font_badge.measure(badge_txt) + 14)
            bh = 18
            bx0 = text_right - bw - 4
            by0 = cy - bh // 2
            if self.item.end_fade:
                f_fill = blend_colors(box_fill, p.primary, 0.30 if hovered_fade else 0.20)
                f_bdr = blend_colors(box_fill, p.primary, 0.72 if hovered_fade else 0.48)
                f_fg = blend_colors(p.primary, "#ffffff", 0.25) if dark else p.primary
            else:
                f_fill = blend_colors(box_fill, p.fg, 0.18 if hovered_fade else 0.10)
                f_bdr = p.border_strong if hovered_fade else p.border
                f_fg = p.fg if hovered_fade else p.fg_muted
            b_img = create_rounded_rect_image(bw, bh, bh // 2, fill_hex=f_fill, border_hex=f_bdr, border_width=1, bg_hex=box_fill)
            self._img_refs.append(b_img)
            self.create_image(bx0, by0, image=b_img, anchor="nw")
            self.create_text(bx0 + bw // 2, cy, text=badge_txt, fill=f_fg, font=self._font_badge, anchor="center")
            self._fade_rect = (bx0, by0, bx0 + bw, by0 + bh)
            text_right = bx0 - 6

        # 6. Plain-English ellipsized transition description
        text_left = box_x0 + 25
        avail_w = max(40, text_right - text_left)
        txt = _ellipsize(label, self._font_main, avail_w)
        self.create_text(text_left, cy, text=txt, fill=fg_col, font=self._font_main, anchor="w")


class _CueSectionHeader(tk.Canvas):
    """Official JW Meeting colored section header bar with workbook graphic and expand/collapse arrow."""

    HEADER_H = 34

    def __init__(
        self,
        parent: tk.Misc,
        section: MeetingSectionStyle,
        count: int = 0,
        *,
        expanded: bool = True,
        status_tag: str = "",
        on_toggle: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            height=self.HEADER_H,
            bd=0,
            highlightthickness=0,
            bg=palette().bg,
            cursor="hand2",
        )
        self.section = section
        self.count = count
        self.expanded = expanded
        self._status_tag = status_tag
        self._on_toggle = on_toggle
        self._hovered = False
        self._last_w: int = 0
        self._cfg_job: str | None = None
        self._img_refs: list[object] = []
        self._font_title = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        self._font_cnt = tkfont.Font(family="Segoe UI", size=8)
        self._font_tag = tkfont.Font(family="Segoe UI", size=7, weight="bold")
        self.bind("<Configure>", self._on_configure)
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<Button-1>", self._handle_click)
        self._redraw()

    def _set_hover(self, hov: bool) -> None:
        if self._hovered != hov:
            self._hovered = hov
            self._redraw()

    def _handle_click(self, _event: tk.Event | None = None) -> None:
        if self._on_toggle is not None:
            self._on_toggle()

    def set_expanded(self, expanded: bool) -> None:
        self.expanded = expanded
        self._redraw()

    def _on_configure(self, event: tk.Event) -> None:
        if event.width != self._last_w and event.width > 40 and self._cfg_job is None:
            try:
                self._cfg_job = self.after_idle(self._flush_configure)
            except tk.TclError:
                self._cfg_job = None

    def _flush_configure(self) -> None:
        self._cfg_job = None
        if self.winfo_exists() and self.winfo_width() != self._last_w:
            self._redraw()

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        p = palette()
        dark = p.mode == "dark"
        sec = self.section
        tint_strength = (0.23 if self._hovered else 0.18) if dark else (0.14 if self._hovered else 0.10)
        fill = blend_colors(p.surface, sec.badge_bg, tint_strength)
        bdr = blend_colors(p.border, sec.badge_bg, 0.58 if dark else 0.44)
        parent_bg = p.bg

        w = max(self.winfo_width(), 240)
        h = self.HEADER_H
        self._last_w = w
        self.delete("all")
        self._img_refs.clear()

        if self.expanded:
            # Flush header band at the top of the tinted section box with a subtle tinted divider below
            self.configure(bg=fill)
            self.create_rectangle(0, 0, w, h, fill=fill, outline="")
            div_col = blend_colors(fill, sec.badge_bg, 0.42 if dark else 0.30)
            self.create_line(0, h - 1, w, h - 1, fill=div_col, width=1)
        else:
            # Self-contained rounded banner pill when collapsed
            self.configure(bg=parent_bg)
            bg_img = create_rounded_rect_image(
                w,
                h,
                8,
                fill_hex=fill,
                border_hex=bdr,
                border_width=1,
                bg_hex=parent_bg,
            )
            self._img_refs.append(bg_img)
            self.create_image(0, 0, image=bg_img, anchor="nw")

        # Left vertical workbook accent stripe
        bar_img = create_rounded_rect_image(4, h - 10, 2, fill_hex=sec.badge_bg, bg_hex=fill)
        self._img_refs.append(bar_img)
        self.create_image(6, 5, image=bar_img, anchor="nw")

        # Crisp 6x supersampled workbook graphic badge
        ico = get_section_badge_photo(self, sec, size=22, bg_hex=fill)
        self._img_refs.append(ico)
        self.create_image(16, (h - 22) // 2, image=ico, anchor="nw")

        # Right-side subtle count (and LIVE/PVW status pill when collapsed)
        right_x = w - 10
        if self.count > 0:
            cnt_txt = f"{self.count} cue" if self.count == 1 else f"{self.count} cues"
            self.create_text(
                right_x,
                h // 2,
                text=cnt_txt,
                fill=p.fg_muted,
                font=self._font_cnt,
                anchor="e",
            )
            right_x -= self._font_cnt.measure(cnt_txt) + 8

        if (not self.expanded) and self._status_tag:
            tag_col = p.danger if self._status_tag == "LIVE" else p.success
            tag_fill = blend_colors(fill, tag_col, 0.28 if dark else 0.18)
            tw = self._font_tag.measure(self._status_tag) + 12
            th = 16
            tx0 = right_x - tw
            ty0 = (h - th) // 2
            t_img = create_rounded_rect_image(tw, th, th // 2, fill_hex=tag_fill, border_hex=tag_col, border_width=1, bg_hex=fill)
            self._img_refs.append(t_img)
            self.create_image(tx0, ty0, image=t_img, anchor="nw")
            self.create_text(tx0 + tw // 2, h // 2, text=self._status_tag, fill=tag_col, font=self._font_tag, anchor="center")
            right_x = tx0 - 8

        # Uppercase official section title + small expand/collapse arrow immediately after title
        tx = 46
        arrow_space = 20
        avail_w = max(40, right_x - tx - arrow_space)
        title_txt = _ellipsize(sec.title, self._font_title, avail_w)
        txt_col = sec.text_dark if dark else sec.text_light
        self.create_text(
            tx,
            h // 2,
            text=title_txt,
            fill=txt_col,
            font=self._font_title,
            anchor="w",
        )
        title_w = self._font_title.measure(title_txt)
        arrow_name = "chevron_down" if self.expanded else "chevron_right"
        arrow_ico = create_icon_image(arrow_name, size=13, color=txt_col)
        self._img_refs.append(arrow_ico)
        self.create_image(tx + title_w + 11, h // 2, image=arrow_ico, anchor="center")


class _CueSectionBox(tk.Frame):
    """Expandable/collapsible translucent-tinted section container holding all cues for a meeting section."""

    def __init__(
        self,
        parent: tk.Misc,
        section: MeetingSectionStyle,
        count: int,
        *,
        expanded: bool = True,
        status_tag: str = "",
        on_toggle: Callable[[str, bool], None] | None = None,
        on_mousewheel: Callable[[tk.Event], str | None] | None = None,
    ) -> None:
        self.section = section
        self.expanded = expanded
        self._on_toggle = on_toggle
        p = palette()
        dark = p.mode == "dark"
        self.body_bg = blend_colors(p.bg, section.badge_bg, 0.08 if dark else 0.055)
        self.border_col = blend_colors(p.border, section.badge_bg, 0.55 if dark else 0.42)

        super().__init__(
            parent,
            bg=self.body_bg if expanded else p.bg,
            bd=0,
            highlightthickness=1 if expanded else 0,
            highlightbackground=self.border_col,
            highlightcolor=self.border_col,
        )

        self.header = _CueSectionHeader(
            self,
            section,
            count=count,
            expanded=expanded,
            status_tag=status_tag,
            on_toggle=self.toggle,
        )
        self.header.pack(fill="x")

        self.body = tk.Frame(self, bg=self.body_bg, bd=0, highlightthickness=0)
        if expanded:
            self.body.pack(fill="x", padx=6, pady=(6, 4))

        if on_mousewheel is not None:
            self.bind("<MouseWheel>", on_mousewheel)
            self.header.bind("<MouseWheel>", on_mousewheel)
            self.body.bind("<MouseWheel>", on_mousewheel)

    def toggle(self) -> None:
        self.set_expanded(not self.expanded)
        if self._on_toggle is not None:
            self._on_toggle(self.section.key, self.expanded)

    def set_expanded(self, expanded: bool) -> None:
        self.expanded = expanded
        p = palette()
        if expanded:
            self.configure(
                bg=self.body_bg,
                highlightthickness=1,
                highlightbackground=self.border_col,
                highlightcolor=self.border_col,
            )
            if not self.body.winfo_ismapped():
                self.body.pack(fill="x", padx=6, pady=(6, 4))
        else:
            if self.body.winfo_ismapped():
                self.body.pack_forget()
            self.configure(bg=p.bg, highlightthickness=0)
        self.header.set_expanded(expanded)


class _CueActionTabBar(tk.Canvas):
    """Equal-width ModernTtk tab strip across the top of the Cues panel (Media | Camera | Screen | JW)."""

    BAR_H = 38

    def __init__(
        self,
        parent: tk.Misc,
        tabs: list[tuple[str, str, str, str, Callable[[tuple[int, int]], None]]],
    ) -> None:
        """Each tab tuple is (key, label, icon_name, role, on_click_with_anchor_xy)."""
        super().__init__(
            parent,
            height=self.BAR_H,
            width=340,
            bd=0,
            highlightthickness=0,
            bg=palette().surface,
            cursor="hand2",
        )
        self._all_tabs = tabs
        self._tabs = list(tabs)
        self._hover_idx: int | None = None
        self._pressed_idx: int | None = None
        self._last_w: int = 0
        self._cfg_job: str | None = None
        self._img_refs: list[ImageTk.PhotoImage] = []
        self._font = tkfont.Font(family="Segoe UI Semibold", size=9)

        self.bind("<Configure>", self._on_configure)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._redraw()

    def set_show_jw(self, show_jw: bool) -> None:
        new_tabs = list(self._all_tabs) if show_jw else [t for t in self._all_tabs if t[0] not in ("jw", "meetings")]
        if [t[0] for t in new_tabs] != [t[0] for t in self._tabs]:
            self._tabs = new_tabs
            self._hover_idx = None
            self._pressed_idx = None
            self._redraw()

    def tab_anchor_xy(self, key: str) -> tuple[int, int]:
        """Return screen (x_root, y_root) directly below the specified tab for dropdown menus."""
        w = max(self.winfo_width(), 240)
        n = max(1, len(self._tabs))
        seg_w = w / n
        idx = next((i for i, t in enumerate(self._tabs) if t[0] == key), 0)
        x_root = self.winfo_rootx() + int(idx * seg_w)
        y_root = self.winfo_rooty() + self.BAR_H + 2
        return (x_root, y_root)

    def _index_at(self, x: int, y: int) -> int | None:
        if not self._tabs or y < 0 or y > self.BAR_H:
            return None
        w = max(self.winfo_width(), 240)
        seg_w = w / len(self._tabs)
        idx = int(x // seg_w)
        if 0 <= idx < len(self._tabs):
            return idx
        return None

    def _on_configure(self, event: tk.Event) -> None:
        if event.width != self._last_w and event.width > 40 and self._cfg_job is None:
            try:
                self._cfg_job = self.after_idle(self._flush_configure)
            except tk.TclError:
                self._cfg_job = None

    def _flush_configure(self) -> None:
        self._cfg_job = None
        if self.winfo_exists() and self.winfo_width() != self._last_w:
            self._redraw()

    def _on_motion(self, event: tk.Event) -> None:
        idx = self._index_at(event.x, event.y)
        if idx != self._hover_idx:
            self._hover_idx = idx
            self._redraw()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._hover_idx is not None or self._pressed_idx is not None:
            self._hover_idx = None
            self._pressed_idx = None
            self._redraw()

    def _on_press(self, event: tk.Event) -> None:
        self._pressed_idx = self._index_at(event.x, event.y)
        self._redraw()

    def _on_release(self, event: tk.Event) -> None:
        idx = self._index_at(event.x, event.y)
        was = self._pressed_idx
        self._pressed_idx = None
        self._redraw()
        if idx is not None and idx == was:
            key, _lbl, _ico, _role, cb = self._tabs[idx]
            cb(self.tab_anchor_xy(key))

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        p = palette()
        dark = p.mode == "dark"
        bg = p.surface
        self.configure(bg=bg)
        self.delete("all")
        self._img_refs.clear()

        w = max(self.winfo_width(), 240)
        h = self.BAR_H
        self._last_w = w
        n = len(self._tabs)
        if n == 0:
            return

        seg_w = w / n
        for i, (_key, label, icon_name, role, _cb) in enumerate(self._tabs):
            x1 = int(round(i * seg_w))
            x2 = int(round((i + 1) * seg_w))
            tw = max(20, x2 - x1)
            accent = p.role_color(role)
            is_hov = i == self._hover_idx
            is_prs = i == self._pressed_idx

            # Subtle hover/press tab surface fill
            if is_prs or is_hov:
                fill_col = blend_colors(
                    bg,
                    accent,
                    (0.18 if is_prs else 0.11) if dark else (0.14 if is_prs else 0.08),
                )
                self.create_rectangle(x1, 0, x2, h - 1, fill=fill_col, outline="")

            # Bottom semantic indicator bar on hover/press (ModernNotebook underline tab style)
            if is_hov or is_prs:
                ind_w = max(20, tw - 16)
                ind_x = x1 + (tw - ind_w) // 2
                ind_img = create_rounded_rect_image(ind_w, 3, 2, fill_hex=accent, bg_hex=bg)
                self._img_refs.append(ind_img)
                self.create_image(ind_x, h - 4, image=ind_img, anchor="nw")

            # Subtle vertical divider between tabs
            if i > 0:
                self.create_line(x1, 8, x1, h - 9, fill=p.divider, width=1)

            # Icon + label centered inside the tab cell
            icon_col = accent
            text_col = p.fg if (is_hov or is_prs) else blend_colors(p.fg, p.fg_muted, 0.28)
            ico_sz = 14
            gap = 6
            lbl_w = self._font.measure(label)
            total_w = ico_sz + gap + lbl_w
            start_x = x1 + (tw - total_w) // 2
            cy = (h - 1) // 2

            ico_img = create_icon_image(icon_name, size=ico_sz, color_hex=text_col, accent=icon_col)
            self._img_refs.append(ico_img)
            self.create_image(start_x, cy, image=ico_img, anchor="w")
            self.create_text(
                start_x + ico_sz + gap,
                cy,
                text=label,
                fill=text_col,
                font=self._font,
                anchor="w",
            )

        # Clean bottom border across the tab strip
        self.create_line(0, h - 1, w, h - 1, fill=p.divider, width=1)


class CueListPanel(mtk.Frame):
    """Left cue list panel built with ModernTtk 4x supersampled components."""

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        downloads: VideoDownloadManager,
        callbacks: dict[str, Callable],
    ) -> None:
        super().__init__(parent, surface_role="surface")
        self.media = media
        self.downloads = downloads
        self.cb = callbacks

        self.selecting: bool = False
        self.selection: set[str] = set()
        self.thumb_cache = ThumbnailCache()
        self._thumb_refs: list[ImageTk.PhotoImage] = []
        self._pending_refresh: bool = False
        self._dl_cards: list[_CueDashboardCard] = []
        self._section_headers: list[_CueSectionHeader] = []
        self._section_boxes: list[_CueSectionBox] = []
        self._collapsed_sections: set[str] = set()
        self._dl_anim_phase: int = 0
        self._dl_anim_job: str | None = None
        self._dl_banner_pb: mtk.ProgressBar | None = None
        self._dl_banner_status: mtk.Label | None = None
        self._dl_banner_indicator: DownloadingIndicator | None = None
        self._dl_last_sig: tuple[bool, str | None, int] | None = None

        # --- Header bar ---
        hdr = mtk.Frame(self, surface_role="surface")
        hdr.pack(fill="x", padx=12, pady=(10, 8))

        self.add_btn = mtk.Button(
            hdr,
            text="",
            icon="plus",
            bootstyle="primary-pill",
            width=32,
            height=30,
            padx=0,
            command=self._show_add_menu,
        )
        self.add_btn.pack(side="left", padx=(0, 5))
        mtk.Tooltip(self.add_btn, "Add cue (Media, Countdown, Camera, Screen, JW)")

        self.timer_btn = mtk.Button(
            hdr,
            text="",
            icon="timer",
            bootstyle="primary-subtle",
            pill=True,
            width=32,
            height=30,
            padx=0,
            command=lambda: self.cb["open_countdown_dialog"]() if "open_countdown_dialog" in self.cb else None,
        )
        self.timer_btn.pack(side="left", padx=(0, 5))
        mtk.Tooltip(self.timer_btn, "Add Countdown Timer")

        self.filter_btn = mtk.Button(
            hdr,
            text="",
            icon="list_filter",
            bootstyle="primary-subtle",
            pill=True,
            width=32,
            height=30,
            padx=0,
            command=self._show_filter_menu,
        )
        self.filter_btn.pack(side="left", padx=(0, 8))
        mtk.Tooltip(self.filter_btn, "Filter cues by type")

        self.del_btn = mtk.Button(
            hdr,
            text="Delete",
            icon="trash_2",
            bootstyle="danger-subtle",
            pill=True,
            height=28,
            padx=9,
            state="disabled",
            command=self.remove_selected,
        )
        self.del_btn.pack(side="right", padx=(4, 0))

        self.all_btn = mtk.Button(
            hdr,
            text="All",
            icon="check_all",
            bootstyle="primary-subtle",
            pill=True,
            height=28,
            padx=9,
            command=self.select_all_toggle,
        )
        self.all_btn.pack(side="right", padx=(4, 0))

        self.select_btn = mtk.Button(
            hdr,
            text="Select",
            icon="list_checks",
            bootstyle="primary-subtle",
            pill=True,
            height=28,
            padx=9,
            command=self._toggle_select_mode,
        )
        self.select_btn.pack(side="right", padx=(6, 0))

        self.title_lbl = mtk.Label(
            hdr,
            text="Cues",
            bold=True,
            font_size_delta=1,
            surface_role="surface",
            anchor="w",
        )
        self.title_lbl.pack(side="left", fill="x", expand=True)

        Divider(self).pack(fill="x")

        # --- Quick-add tab bar across the top of Cues (Media | Camera | Screen | JW | Meetings) ---
        self.action_tabs = _CueActionTabBar(
            self,
            tabs=[
                ("media", "Media", "film", "primary", lambda _xy: self._pick_media_files()),
                ("camera", "Camera", "webcam", "primary", lambda xy: self._show_camera_menu(xy)),
                ("screen", "Screen", "screen_share", "primary", lambda _xy: self.cb["open_screen_picker"]()),
                ("jw", "JW", "book_marked", "primary", lambda xy: self._show_jw_menu(xy)),
                (
                    "meetings",
                    "Meetings",
                    "calendar_days",
                    "primary",
                    lambda _xy: self.cb["open_meetings"]() if "open_meetings" in self.cb else None,
                ),
            ],
        )
        self.action_tabs.pack(fill="x")

        # --- Banners ---
        self.banner_frame = mtk.Frame(self, surface_role="surface")
        self.banner_frame.pack(fill="x")

        # --- Scrollable dashboard cue cards ---
        self.scroll = mtk.ScrollableFrame(self, surface_role="bg", padding=8)
        self.scroll.pack(fill="both", expand=True)

        self._unsub = mtk.ThemeManager.instance().subscribe(lambda _p: self.after(10, self.refresh))
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._setup_dnd()
        self.refresh()

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        self._stop_dl_anim()
        if self._unsub:
            self._unsub()
            self._unsub = None

    def _setup_dnd(self) -> None:
        try:
            if hasattr(self, "drop_target_register"):
                self.drop_target_register("DND_Files")  # type: ignore[attr-defined]
                self.dnd_bind("<<Drop>>", self._on_file_drop)  # type: ignore[attr-defined]
        except Exception:
            pass

    def _on_file_drop(self, event: tk.Event) -> None:
        data = str(getattr(event, "data", "") or "")
        paths = self.tk.splitlist(data)
        self._handle_dropped_paths([Path(p) for p in paths])

    def _handle_dropped_paths(self, paths: list[Path]) -> None:
        jw_mode = self.media.settings.get_bool("jw.mode", False)
        normal: list[Path] = []
        for p in paths:
            ext = p.suffix.lower()
            if jw_mode and ext == ".jwpub":
                self.cb["import_jwpub"](p)
            elif jw_mode and ext == ".jwlplaylist":
                self.cb["import_playlist"](p)
            else:
                normal.append(p)
        if normal:
            self.media.add_files(normal)

    @property
    def selected_single_item(self) -> MediaItem | None:
        if len(self.selection) != 1:
            return None
        return self.media.item_by_id(next(iter(self.selection)))

    def _notify_selection(self) -> None:
        cb = self.cb.get("on_selection_change")
        if cb:
            cb()

    def _toggle_select_mode(self) -> None:
        self.selecting = not self.selecting
        if not self.selecting:
            self.selection.clear()
        self.refresh()
        self._notify_selection()

    def select_all_toggle(self) -> None:
        shown = {i.id for i in self.media.media_items if self.media.cue_filter.matches(i)}
        if not shown:
            return
        self.selecting = True
        if self.selection == shown:
            self.selection.clear()
        else:
            self.selection = shown
        self.refresh()
        self._notify_selection()

    def remove_selected(self) -> None:
        if not self.selection:
            return
        n = len(self.selection)
        if n > 1:
            dlg = mtk.Dialog(
                self.winfo_toplevel(),
                title=f"Remove {n} cues?",
                message="Your original media files on disk are never deleted.",
                confirm_text=f"Remove {n} Cues",
                cancel_text="Cancel",
                bootstyle="danger",
            )
            self.winfo_toplevel().wait_window(dlg)
            if not dlg.result:
                return
        to_remove = set(self.selection)
        self.selection.clear()
        self.media.remove_cues(to_remove)
        self._notify_selection()

    def move_selection_step(self, delta: int) -> None:
        keep = set(self.selection)
        if self.media.current_id:
            keep.add(self.media.current_id)
        if self.media.preview_id:
            keep.add(self.media.preview_id)
        rows = self.media.cue_filter.rows(self.media.media_items, keeping=keep)
        if not rows:
            return
        ids = [r.item.id for r in rows]
        cur_idx = 0
        if len(self.selection) == 1:
            only = next(iter(self.selection))
            if only in ids:
                cur_idx = ids.index(only)
        nxt_idx = max(0, min(len(rows) - 1, cur_idx + delta))
        item = rows[nxt_idx].item
        self.selection = {item.id}
        if not self.selecting:
            self.media.choose(item)
        self.refresh()
        self._notify_selection()

    # --- Themed ModernTtk Menus ---

    def _pick_media_files(self) -> None:
        files = filedialog.askopenfilenames(
            parent=self.winfo_toplevel(),
            title="Add Media Files",
            filetypes=[
                (
                    "Media files",
                    "*.mp4 *.mov *.m4v *.mkv *.avi *.webm *.wmv *.mp3 *.m4a *.wav *.aac *.png *.jpg *.jpeg *.webp *.bmp *.gif",
                ),
                ("All files", "*.*"),
            ],
        )
        if files:
            self.media.add_files([Path(f) for f in files])

    def _show_add_menu(self) -> None:
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=250)
        jw_mode = self.media.settings.get_bool("jw.mode", False)
        menu.add_command("Media files…", command=self._pick_media_files, icon="folder_open")
        if "open_countdown_dialog" in self.cb:
            menu.add_command("Countdown timer…", command=lambda: self.cb["open_countdown_dialog"](), icon="timer")
        if "add_welcome_cue" in self.cb:
            menu.add_command("Welcome tile", command=lambda: self.cb["add_welcome_cue"](), icon="sparkles")
        if jw_mode:
            menu.add_command("JWPUB file…", command=lambda: self.cb["import_jwpub"](None), icon="book_marked")
            menu.add_command("JW Library playlist…", command=lambda: self.cb["import_playlist"](None), icon="list_music")
        menu.add_separator()
        if self.media.hub.devices:
            for dev in self.media.hub.devices:
                menu.add_command(
                    f"Camera: {dev.name}",
                    command=lambda d=dev: self.media.add_camera_cue(d.unique_id, d.name),
                    icon="webcam",
                )
        else:
            menu.add_command("No cameras found", command=self.media.hub.refresh_devices_async, icon="refresh_ccw")
        menu.add_command("Screen: Window, app or display…", command=lambda: self.cb["open_screen_picker"](), icon="screen_share")
        if jw_mode:
            menu.add_separator()
            menu.add_command("jw.org: Song…", command=lambda: self.cb["open_song_picker"](), icon="music")
            menu.add_command("jw.org: Video…", command=lambda: self.cb["open_video_picker"](), icon="video")
            menu.add_command("jw.org: Study Bible…", command=lambda: self.cb["open_study_bible"](), icon="book_text")
            menu.add_command("jw.org: Bible audio recording…", command=lambda: self.cb["open_bible_audio"](), icon="headphones")
            menu.add_command("Bible verse picture…", command=lambda: self.cb["open_bible_verse"](), icon="image_plus")
        menu.show_under(self.add_btn)

    def _show_filter_menu(self) -> None:
        if not self.media.media_items:
            return
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=210)
        for flt, count in CueFilter.choices(self.media.media_items):
            ico = "check" if flt is self.media.cue_filter else None
            menu.add_command(
                f"{flt.title} ({count})",
                command=lambda f=flt: self._set_filter(f),
                icon=ico,
                bootstyle="primary" if flt is self.media.cue_filter else None,
            )
        menu.show_under(self.filter_btn)

    def _defer_refresh(self) -> None:
        if not self._pending_refresh:
            self._pending_refresh = True
            safe_after(self, self._run_deferred_refresh)

    def _run_deferred_refresh(self) -> None:
        self._pending_refresh = False
        self.refresh()

    def _set_filter(self, flt: CueFilter) -> None:
        self.media.cue_filter = flt
        self._defer_refresh()

    def _show_camera_menu(self, anchor_xy: tuple[int, int] | None = None) -> None:
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=230)
        if self.media.hub.devices:
            for dev in self.media.hub.devices:
                menu.add_command(
                    dev.name,
                    command=lambda d=dev: self.media.add_camera_cue(d.unique_id, d.name),
                    icon="webcam",
                )
        else:
            menu.add_command("No cameras found", command=self.media.hub.refresh_devices_async, icon="info")
        menu.add_separator()
        menu.add_command("Rescan cameras", command=self.media.hub.refresh_devices_async, icon="refresh_ccw")
        x, y = anchor_xy or self.action_tabs.tab_anchor_xy("camera")
        menu.popup(x, y)

    def _show_jw_menu(self, anchor_xy: tuple[int, int] | None = None) -> None:
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=240)
        menu.add_command("Song…", command=lambda: self.cb["open_song_picker"](), icon="music")
        menu.add_command("Video…", command=lambda: self.cb["open_video_picker"](), icon="video")
        menu.add_command("Study Bible…", command=lambda: self.cb["open_study_bible"](), icon="book_text")
        menu.add_command("Bible audio recording…", command=lambda: self.cb["open_bible_audio"](), icon="headphones")
        menu.add_separator()
        menu.add_command("Bible verse picture…", command=lambda: self.cb["open_bible_verse"](), icon="image_plus")
        if "add_welcome_cue" in self.cb:
            menu.add_command("Welcome tile", command=lambda: self.cb["add_welcome_cue"](), icon="sparkles")
        if "open_countdown_dialog" in self.cb:
            menu.add_command("Countdown timer…", command=lambda: self.cb["open_countdown_dialog"](), icon="timer")
        menu.add_separator()
        menu.add_command("JWPUB file…", command=lambda: self.cb["import_jwpub"](None), icon="book_marked")
        menu.add_command("JW Library playlist…", command=lambda: self.cb["import_playlist"](None), icon="list_music")
        x, y = anchor_xy or self.action_tabs.tab_anchor_xy("jw")
        menu.popup(x, y)

    # --- Render ---

    def refresh(self) -> None:
        if not self.winfo_exists():
            return
        self.title_lbl.configure(text=self.media.list_name or "Cues")

        n_sel = len(self.selection)
        self.del_btn.configure_button(
            text=f"Delete ({n_sel})" if n_sel > 1 else "Delete",
            bootstyle="danger" if n_sel > 0 else "danger-subtle",
            state="normal" if n_sel > 0 else "disabled",
        )
        self.select_btn.configure_button(
            bootstyle="primary" if self.selecting else "primary-subtle",
            text="Done" if self.selecting else "Select",
            icon="check" if self.selecting else "list_checks",
        )
        self.all_btn.configure_button(state="normal" if self.media.media_items else "disabled")

        flt_active = self.media.cue_filter is not CueFilter.ALL
        self.filter_btn.configure_button(
            bootstyle="primary" if flt_active else "primary-subtle",
            state="normal" if self.media.media_items else "disabled",
        )

        jw_mode = self.media.settings.get_bool("jw.mode", False)
        self.action_tabs.set_show_jw(jw_mode)
        self.action_tabs._redraw()

        # Banners
        for child in self.banner_frame.winfo_children():
            child.destroy()
        self._dl_banner_pb = None
        self._dl_banner_status = None
        self._dl_banner_indicator = None

        if flt_active:
            bar = mtk.Frame(self.banner_frame, surface_role="surface_alt")
            bar.pack(fill="x", padx=8, pady=(6, 2))
            cnt = self.media.cue_filter.count(self.media.media_items)
            mtk.Badge(
                bar,
                text=f"{self.media.cue_filter.title}: {cnt} / {len(self.media.media_items)}",
                bootstyle="warning-subtle",
            ).pack(side="left", padx=6, pady=4)
            mtk.Button(
                bar,
                text="Show all",
                icon="close",
                bootstyle="primary-ghost",
                height=24,
                padx=8,
                command=lambda: self._set_filter(CueFilter.ALL),
            ).pack(side="right", padx=6, pady=4)

        if self.media.notice:
            nb = mtk.Frame(self.banner_frame, surface_role="surface")
            nb.pack(fill="x", padx=10, pady=(4, 2))
            mtk.Label(
                nb,
                text=self.media.notice,
                bootstyle="danger",
                surface_role="surface",
                font_size_delta=-1,
                wraplength=330,
                justify="left",
            ).pack(anchor="w")

        pending_dl = sum(1 for i in self.media.media_items if i.needs_download)
        self._dl_last_sig = (self.downloads.is_running, self.downloads.current_cue_id, pending_dl)
        if self.downloads.is_running:
            db = mtk.Frame(self.banner_frame, surface_role="surface_alt")
            db.pack(fill="x", padx=8, pady=4)
            dl_hdr = mtk.Frame(db, surface_role="surface_alt")
            dl_hdr.pack(fill="x", padx=8, pady=(8, 4))
            pct_overall = int(round(self.downloads.overall * 100.0))
            self._dl_banner_indicator = DownloadingIndicator(
                dl_hdr,
                text="Downloading",
                detail=f"{pct_overall}%" if pct_overall > 0 else "",
                surface_role="surface_alt",
                icon_size=18,
            )
            self._dl_banner_indicator.pack(side="left")
            mtk.Button(
                dl_hdr,
                text="Cancel",
                icon="close",
                bootstyle="danger-outline",
                height=24,
                padx=8,
                command=self.downloads.cancel,
            ).pack(side="right")
            self._dl_banner_pb = mtk.ProgressBar(
                db,
                value=self.downloads.overall * 100.0,
                bootstyle="primary",
                show_percent=True,
                width=280,
            )
            self._dl_banner_pb.pack(fill="x", padx=8, pady=(0, 4))
            self._dl_banner_status = mtk.Label(
                db,
                text=self.downloads.status,
                muted=True,
                surface_role="surface_alt",
                font_size_delta=-1,
                wraplength=340,
            )
            self._dl_banner_status.pack(anchor="w", padx=8, pady=(0, 6))
        elif pending_dl > 0 or self.downloads.status:
            db = mtk.Frame(self.banner_frame, surface_role="surface")
            db.pack(fill="x", padx=10, pady=4)
            if pending_dl > 0:
                noun = "video" if pending_dl == 1 else "videos"
                mtk.Button(
                    db,
                    text=f"Download {pending_dl} {noun}",
                    icon="cloud_download",
                    bootstyle="primary-pill",
                    height=30,
                    command=self.downloads.start,
                ).pack(fill="x", pady=(0, 3))
            if self.downloads.status:
                mtk.Label(
                    db,
                    text=self.downloads.status,
                    bootstyle="danger" if self.downloads.failures else None,
                    muted=not bool(self.downloads.failures),
                    surface_role="surface",
                    font_size_delta=-1,
                    wraplength=330,
                ).pack(anchor="w")

        # Cue rows
        for child in self.scroll.body.winfo_children():
            child.destroy()
        self._thumb_refs.clear()
        self._dl_cards.clear()
        self._section_headers.clear()
        self._section_boxes.clear()

        if not self.media.media_items:
            empty = mtk.Frame(self.scroll.body, surface_role="bg")
            empty.pack(fill="both", expand=True, pady=56)
            msg = (
                "Drop pictures, videos, a .jwpub\nor a JW Library playlist here"
                if jw_mode
                else "Drop pictures or videos here,\nor click Media / + above"
            )
            mtk.Label(
                empty,
                text=msg,
                muted=True,
                surface_role="bg",
                justify="center",
            ).pack(expand=True)
            return

        keep = set(self.selection)
        if self.media.current_id:
            keep.add(self.media.current_id)
        if self.media.preview_id:
            keep.add(self.media.preview_id)
        rows = self.media.cue_filter.rows(self.media.media_items, keeping=keep)

        def _mw_scroll(e: tk.Event) -> str:
            self.scroll._on_mousewheel(e)
            return "break"

        def _on_section_toggle(sec_key: str, is_expanded: bool) -> None:
            if is_expanded:
                self._collapsed_sections.discard(sec_key)
            else:
                self._collapsed_sections.add(sec_key)
            # Refresh scrollable region immediately after expanding/collapsing a section box
            try:
                self.scroll.update_idletasks()
                self.scroll._canvas.configure(scrollregion=self.scroll._canvas.bbox("all"))
            except Exception:
                pass

        idx_r = 0
        total_r = len(rows)
        while idx_r < total_r:
            r = rows[idx_r]
            sec = section_for_cue_source(r.item.source)
            if sec is None:
                next_item = rows[idx_r + 1].item if (idx_r + 1) < total_r else None
                self._build_row(r.number, r.item, next_item)
                idx_r += 1
                continue

            # Group all contiguous cues belonging to this section inside one collapsible tinted box
            run_end = idx_r + 1
            while run_end < total_r:
                nxt_sec = section_for_cue_source(rows[run_end].item.source)
                if nxt_sec is None or nxt_sec.key != sec.key:
                    break
                run_end += 1

            run_rows = rows[idx_r:run_end]
            status_tag = ""
            for rr in run_rows:
                if rr.item.id == self.media.current_id:
                    status_tag = "LIVE"
                    break
                if rr.item.id == self.media.preview_id and not status_tag:
                    status_tag = "PVW"

            box = _CueSectionBox(
                self.scroll.body,
                sec,
                count=len(run_rows),
                expanded=(sec.key not in self._collapsed_sections),
                status_tag=status_tag,
                on_toggle=_on_section_toggle,
                on_mousewheel=_mw_scroll,
            )
            box.pack(fill="x", padx=2, pady=(8 if idx_r > 0 else 2, 4))
            self._section_boxes.append(box)
            self._section_headers.append(box.header)

            for offset, rr in enumerate(run_rows):
                abs_i = idx_r + offset
                next_item = rows[abs_i + 1].item if (abs_i + 1) < total_r else None
                self._build_row(
                    rr.number,
                    rr.item,
                    next_item,
                    parent=box.body,
                    parent_bg_override=box.body_bg,
                )

            idx_r = run_end

        if self._dl_cards and self.downloads.is_running:
            self._start_dl_anim()
        else:
            self._stop_dl_anim()

    def on_download_change(self) -> None:
        """Update active download progress smoothly in place; rebuild list only when cue state changes."""
        if not self.winfo_exists():
            return
        pending_dl = sum(1 for i in self.media.media_items if i.needs_download)
        sig = (self.downloads.is_running, self.downloads.current_cue_id, pending_dl)
        if sig != self._dl_last_sig:
            self.refresh()
            return
        # Same cue still downloading: update banner + card progress in place without flicker
        pct = self.downloads.overall * 100.0
        if self._dl_banner_pb is not None and self._dl_banner_pb.winfo_exists():
            try:
                self._dl_banner_pb.set(pct)
            except Exception:
                pass
        if self._dl_banner_indicator is not None and self._dl_banner_indicator.winfo_exists():
            ipct = int(round(pct))
            self._dl_banner_indicator.set_detail(f"{ipct}%" if ipct > 0 else "")
        if self._dl_banner_status is not None and self._dl_banner_status.winfo_exists():
            try:
                self._dl_banner_status.configure(text=self.downloads.status)
            except tk.TclError:
                pass
        for card in self._dl_cards:
            if card.dl_state == "active":
                card.dl_progress = self.downloads.current_progress

    def _start_dl_anim(self) -> None:
        if self._dl_anim_job is not None or not self.winfo_exists():
            return
        self._tick_dl_anim()

    def _stop_dl_anim(self) -> None:
        if self._dl_anim_job is not None:
            try:
                self.after_cancel(self._dl_anim_job)
            except tk.TclError:
                pass
            self._dl_anim_job = None

    def _tick_dl_anim(self) -> None:
        self._dl_anim_job = None
        if not self.winfo_exists() or not self.downloads.is_running or not self._dl_cards:
            return
        self._dl_anim_phase = (self._dl_anim_phase + 1) % 3600
        prog = self.downloads.current_progress
        for card in list(self._dl_cards):
            if card.winfo_exists():
                card.tick_download_anim(self._dl_anim_phase, prog)
        try:
            self._dl_anim_job = self.after(55, self._tick_dl_anim)
        except tk.TclError:
            self._dl_anim_job = None

    @property
    def has_meetings_tab(self) -> bool:
        return any(t[0] == "meetings" for t in self.action_tabs._tabs)

    def _build_row(
        self,
        number: int,
        item: MediaItem,
        next_item: MediaItem | None,
        *,
        parent: tk.Misc | None = None,
        parent_bg_override: str | None = None,
    ) -> None:
        host = parent if parent is not None else self.scroll.body
        is_sel = item.id in self.selection
        is_pgm = item.id == self.media.current_id
        is_pvw = item.id == self.media.preview_id

        pil_im = None
        if item.is_file_backed and not item.is_missing:
            pil_im = self.thumb_cache.get(
                item.path,
                item.start_seconds,
                item.cover_path,
                on_ready=self._defer_refresh,
            )
        elif item.is_countdown and item.cover_path is not None and item.cover_path.is_file():
            pil_im = self.thumb_cache.get(
                item.cover_path,
                0.0,
                item.cover_path,
                on_ready=self._defer_refresh,
            )
        thumb_rgba = _render_thumbnail_badge(pil_im, item, is_pgm, is_pvw, width=THUMB_W, height=THUMB_H)
        detail = self._row_detail(item)

        can_reorder = self.media.cue_filter is CueFilter.ALL
        idx_full = self.media.index_of(item.id) if can_reorder else None
        can_up = idx_full is not None and idx_full > 0
        can_dn = idx_full is not None and idx_full < len(self.media.media_items) - 1

        dl_state = ""
        dl_progress = 0.0
        if self.downloads.is_running and item.needs_download:
            if self.downloads.current_cue_id == item.id:
                dl_state = "active"
                dl_progress = self.downloads.current_progress
            else:
                dl_state = "queued"

        card = _CueDashboardCard(
            host,
            number=number,
            item=item,
            detail=detail,
            thumb_rgba=thumb_rgba,
            is_sel=is_sel,
            is_pgm=is_pgm,
            is_pvw=is_pvw,
            selecting=self.selecting,
            can_move_up=can_up,
            can_move_down=can_dn,
            on_card_click=self._on_row_click,
            on_double_click=self.media.play_item,
            on_context_menu=self._show_row_context_menu,
            on_toggle_check=self._toggle_row_check,
            on_move_up=lambda i: self._move_cue_relative(i, -1),
            on_move_down=lambda i: self._move_cue_relative(i, 1),
            dl_state=dl_state,
            dl_progress=dl_progress,
            dl_phase=self._dl_anim_phase,
            parent_bg_override=parent_bg_override,
        )
        if dl_state in ("active", "queued"):
            self._dl_cards.append(card)
        card.bind("<MouseWheel>", lambda e: (self.scroll._on_mousewheel(e), "break")[1])

        if item.is_live:
            card.pack(fill="x", pady=(0, 8), padx=0)
            return

        card.pack(fill="x", pady=(0, 0), padx=0)
        has_after_loop = item.on_end is EndAction.LOOP and item.loop_count > 0
        conn = _CueTransitionConnector(
            host,
            item=item,
            next_item=next_item,
            on_open_menu=self._show_transition_menu,
            on_toggle_fade=lambda i: self.media.update_end_action(i.id, end_fade=not i.end_fade),
            chains_to_after_loop=has_after_loop,
            parent_bg_override=parent_bg_override,
        )
        conn.bind("<MouseWheel>", lambda e: (self.scroll._on_mousewheel(e), "break")[1])
        conn.pack(fill="x", pady=(0, 0), padx=0)

        if has_after_loop:
            then_conn = _CueTransitionConnector(
                host,
                item=item,
                next_item=next_item,
                on_open_menu=self._show_after_loop_menu,
                on_toggle_fade=lambda i: self.media.update_end_action(i.id, end_fade=not i.end_fade),
                is_after_loop=True,
                parent_bg_override=parent_bg_override,
            )
            then_conn.bind("<MouseWheel>", lambda e: (self.scroll._on_mousewheel(e), "break")[1])
            then_conn.pack(fill="x", pady=(0, 2), padx=0)

    def _move_cue_relative(self, item: MediaItem, delta: int) -> None:
        idx = self.media.index_of(item.id)
        if idx is None:
            return
        self.media.move_cue(idx, idx + delta)

    def _apply_transition(
        self,
        item: MediaItem,
        action: EndAction,
        end_fade: bool,
        loop_count: int | None = None,
        after_loop: EndAction | None = None,
    ) -> None:
        hold = item.hold_seconds
        if item.type is MediaType.IMAGE and action.can_wait and hold <= 0.0:
            # Give still pictures a helpful default wait time so playlist auto-advance works immediately
            hold = 5.0
        eff_act = after_loop if (action is EndAction.LOOP and (loop_count or 0) > 0 and after_loop is not None) else action
        self.media.update_end_action(
            item.id,
            action=action,
            hold_seconds=hold if eff_act.can_wait else 0.0,
            end_fade=end_fade if eff_act.can_fade else False,
            loop_count=loop_count,
            after_loop=after_loop,
        )

    def _show_after_loop_menu(
        self,
        item: MediaItem,
        next_item: MediaItem | None,
        anchor_xy: tuple[int, int],
    ) -> None:
        """Popup menu to pick the follow-up transition after N loops complete."""
        self.selection = {item.id}
        self._notify_selection()
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=270)
        cur_after = item.after_loop
        cur_fade = item.end_fade

        next_suffix = ""
        if next_item is not None:
            nm = next_item.name if len(next_item.name) <= 20 else next_item.name[:19].rstrip() + "…"
            next_suffix = f" ({nm})"

        def _ico(act: EndAction, fade_val: bool | None, default_ico: str) -> str:
            if cur_after is act and (fade_val is None or cur_fade == fade_val):
                return "check"
            return default_ico

        def _set_after(act: EndAction, fade_val: bool) -> None:
            self.media.update_end_action(
                item.id,
                action=EndAction.LOOP,
                loop_count=max(1, item.loop_count),
                after_loop=act,
                end_fade=fade_val,
            )

        menu.add_command(
            f"Then: Fade to Next Cue{next_suffix}",
            command=lambda: _set_after(EndAction.NEXT, True),
            icon=_ico(EndAction.NEXT, True, "skip_forward"),
            bootstyle="success",
        )
        menu.add_command(
            f"Then: Cut to Next Cue{next_suffix}",
            command=lambda: _set_after(EndAction.NEXT, False),
            icon=_ico(EndAction.NEXT, False, "zap"),
            bootstyle="success",
        )
        menu.add_separator()
        menu.add_command(
            "Then: Fade to Black",
            command=lambda: _set_after(EndAction.STOP, True),
            icon=_ico(EndAction.STOP, True, "moon"),
            bootstyle="danger",
        )
        menu.add_command(
            "Then: Cut to Black",
            command=lambda: _set_after(EndAction.STOP, False),
            icon=_ico(EndAction.STOP, False, "circle_stop"),
            bootstyle="danger",
        )
        menu.add_separator()
        menu.add_command(
            "Then: Fade to Main Camera",
            command=lambda: _set_after(EndAction.CAMERA, True),
            icon=_ico(EndAction.CAMERA, True, "webcam"),
            bootstyle="primary",
        )
        menu.add_command(
            "Then: Cut to Main Camera",
            command=lambda: _set_after(EndAction.CAMERA, False),
            icon=_ico(EndAction.CAMERA, False, "webcam"),
            bootstyle="primary",
        )
        menu.add_separator()
        menu.add_command(
            "Then: Freeze on Last Frame",
            command=lambda: _set_after(EndAction.FREEZE, False),
            icon=_ico(EndAction.FREEZE, None, "pause"),
        )
        menu.popup(anchor_xy[0], anchor_xy[1])

    def _prompt_loop_count(self, item: MediaItem) -> None:
        """Open a clean ModernTtk dialog to set loop count AND follow-up transition."""
        parent = self.winfo_toplevel()
        dlg = tk.Toplevel(parent)
        dlg.title("Loop N Times — SignalWin")
        dlg.geometry("410x286")
        dlg.resizable(False, False)
        dlg.transient(parent)
        dlg.configure(bg=palette().bg)
        apply_windows_titlebar(dlg)

        card = mtk.Frame(dlg, surface_role="surface")
        card.pack(fill="both", expand=True, padx=14, pady=14)

        mtk.Label(
            card,
            text="Loop a set number of times",
            bold=True,
            font_size_delta=1,
            anchor="w",
            surface_role="surface",
        ).pack(anchor="w", padx=12, pady=(10, 2))
        mtk.Label(
            card,
            text=f"Set how many times “{item.name}” plays, and what happens next.",
            muted=True,
            font_size_delta=-1,
            anchor="w",
            wraplength=354,
            justify="left",
            surface_role="surface",
        ).pack(anchor="w", padx=12, pady=(0, 10))

        init_n = item.loop_count if item.loop_count > 0 else 3
        row = mtk.Frame(card, surface_role="surface")
        row.pack(fill="x", padx=12, pady=(0, 8))
        mtk.Label(row, text="Play", surface_role="surface").pack(side="left", padx=(0, 8))
        spin = mtk.Spinbox(row, from_=1, to=999, step=1, value=init_n, width=108, height=32)
        spin.pack(side="left", padx=(0, 8))
        mtk.Label(row, text="times", muted=True, surface_role="surface").pack(side="left")

        pres = mtk.Frame(card, surface_role="surface")
        pres.pack(fill="x", padx=12, pady=(0, 12))
        for n_val in (2, 3, 5, 10):
            mtk.Button(
                pres,
                text=f"{n_val}×",
                icon="repeat_1",
                bootstyle="primary-subtle",
                pill=True,
                height=26,
                padx=9,
                command=lambda nv=n_val: spin.set(nv),
            ).pack(side="left", padx=(0, 6))

        # Follow-up transition selector right inside the Loop N times dialog
        after_choices: list[tuple[str, EndAction, bool]] = [
            ("Fade to Next Cue", EndAction.NEXT, True),
            ("Cut to Next Cue", EndAction.NEXT, False),
            ("Fade to Black", EndAction.STOP, True),
            ("Cut to Black", EndAction.STOP, False),
            ("Fade to Main Camera", EndAction.CAMERA, True),
            ("Cut to Main Camera", EndAction.CAMERA, False),
            ("Freeze on Last Frame", EndAction.FREEZE, False),
        ]
        # Default intelligently: keep existing after_loop if already set, else Fade to Next Cue if a next cue exists
        idx = self.media.index_of(item.id)
        has_next = idx is not None and (idx + 1) < len(self.media.media_items)
        if item.on_end is EndAction.LOOP and item.loop_count > 0:
            def_lbl = next(
                (lbl for lbl, a, f in after_choices if a is item.after_loop and (not a.can_fade or f == item.end_fade)),
                "Freeze on Last Frame",
            )
        else:
            def_lbl = "Fade to Next Cue" if has_next else "Freeze on Last Frame"

        then_row = mtk.Frame(card, surface_role="surface")
        then_row.pack(fill="x", padx=12, pady=(0, 14))
        mtk.Label(then_row, text="Then:", bold=True, surface_role="surface").pack(side="left", padx=(0, 8))
        then_val = [def_lbl]
        then_combo = mtk.Combobox(
            then_row,
            values=[lbl for lbl, _, _ in after_choices],
            default=def_lbl,
            width=260,
            height=32,
            command=lambda v: then_val.__setitem__(0, v),
        )
        then_combo.pack(side="left", fill="x", expand=True)

        btns = mtk.Frame(card, surface_role="surface")
        btns.pack(fill="x", padx=12, pady=(0, 10))

        def _confirm() -> None:
            try:
                val = max(1, min(999, int(round(float(spin.get())))))
            except Exception:
                val = init_n
            chosen_act, chosen_fade = next(
                ((a, f) for lbl, a, f in after_choices if lbl == then_val[0]),
                (EndAction.FREEZE, False),
            )
            self._apply_transition(
                item,
                EndAction.LOOP,
                chosen_fade,
                loop_count=val,
                after_loop=chosen_act,
            )
            dlg.destroy()

        mtk.Button(
            btns,
            text="Apply",
            icon="check",
            bootstyle="primary-pill",
            height=30,
            padx=14,
            command=_confirm,
        ).pack(side="right")
        mtk.Button(
            btns,
            text="Cancel",
            icon="close",
            bootstyle="danger-outline",
            pill=True,
            height=30,
            padx=12,
            command=dlg.destroy,
        ).pack(side="right", padx=(0, 8))

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.bind("<Return>", lambda _e: _confirm())
        dlg.grab_set()

    def _show_transition_menu(
        self,
        item: MediaItem,
        next_item: MediaItem | None,
        anchor_xy: tuple[int, int],
    ) -> None:
        self.selection = {item.id}
        self._notify_selection()

        menu = mtk.ContextMenu(self.winfo_toplevel(), width=265)
        is_img = item.type is MediaType.IMAGE
        cur_act = item.on_end
        cur_fade = item.end_fade

        next_suffix = ""
        if next_item is not None:
            nm = next_item.name if len(next_item.name) <= 22 else next_item.name[:21].rstrip() + "…"
            next_suffix = f" ({nm})"

        def _ico(act: EndAction, fade_val: bool | None, default_ico: str) -> str:
            if cur_act is act and (fade_val is None or cur_fade == fade_val):
                return "check"
            return default_ico

        # 1. Flow to Next Cue
        menu.add_command(
            f"Fade to Next Cue{next_suffix}",
            command=lambda: self._apply_transition(item, EndAction.NEXT, True),
            icon=_ico(EndAction.NEXT, True, "skip_forward"),
            bootstyle="success",
        )
        menu.add_command(
            f"Cut to Next Cue{next_suffix}",
            command=lambda: self._apply_transition(item, EndAction.NEXT, False),
            icon=_ico(EndAction.NEXT, False, "zap"),
            bootstyle="success",
        )
        menu.add_separator()

        # 2. Stop to Black
        menu.add_command(
            "Fade to Black",
            command=lambda: self._apply_transition(item, EndAction.STOP, True),
            icon=_ico(EndAction.STOP, True, "moon"),
            bootstyle="danger",
        )
        menu.add_command(
            "Cut to Black",
            command=lambda: self._apply_transition(item, EndAction.STOP, False),
            icon=_ico(EndAction.STOP, False, "circle_stop"),
            bootstyle="danger",
        )
        menu.add_separator()

        # 3. Route to Main Camera
        menu.add_command(
            "Fade to Main Camera",
            command=lambda: self._apply_transition(item, EndAction.CAMERA, True),
            icon=_ico(EndAction.CAMERA, True, "webcam"),
            bootstyle="primary",
        )
        menu.add_command(
            "Cut to Main Camera",
            command=lambda: self._apply_transition(item, EndAction.CAMERA, False),
            icon=_ico(EndAction.CAMERA, False, "webcam"),
            bootstyle="primary",
        )
        menu.add_separator()

        # 4. Loop / Manual hold
        if EndAction.LOOP.is_available(item.type):
            is_loop_inf = cur_act is EndAction.LOOP and item.loop_count <= 0
            is_loop_n = cur_act is EndAction.LOOP and item.loop_count > 0
            menu.add_command(
                "Loop Continuously",
                command=lambda: self._apply_transition(item, EndAction.LOOP, False, loop_count=0),
                icon="check" if is_loop_inf else "repeat",
                bootstyle="primary",
            )
            n_lbl = f"Loop {item.loop_count} times…" if is_loop_n else "Loop N times…"
            menu.add_command(
                n_lbl,
                command=lambda: self._prompt_loop_count(item),
                icon="check" if is_loop_n else "repeat_1",
                bootstyle="primary",
            )
        menu.add_command(
            "Stay on Screen (manual)" if is_img else "Freeze Last Frame (manual)",
            command=lambda: self._apply_transition(item, EndAction.FREEZE, False),
            icon=_ico(EndAction.FREEZE, None, "pause"),
        )

        # 5. Quick wait / hold presets when auto-advancing
        if cur_act.can_wait:
            menu.add_separator()
            presets = (5, 10, 30, 60) if is_img else (0, 3, 5, 10)
            for sec in presets:
                lbl = "Wait: Immediate (0s)" if sec == 0 else (f"Wait: {sec // 60} min" if sec >= 60 else f"Wait: {sec}s")
                active_hold = abs(item.hold_seconds - sec) < 0.5
                menu.add_command(
                    lbl,
                    command=lambda s=float(sec): self.media.update_end_action(item.id, hold_seconds=s),
                    icon="check" if active_hold else "timer",
                    bootstyle="primary" if active_hold else None,
                )
            menu.add_command(
                "More Playback Options…",
                command=lambda: self._open_end_tab(item),
                icon="sliders_vertical",
            )

        menu.popup(anchor_xy[0], anchor_xy[1])

    @staticmethod
    def _row_detail(item: MediaItem) -> str:
        if item.countdown is not None:
            cd = item.countdown
            return f"Countdown · {cd.formatted_duration()} · {cd.style.title}"
        if item.needs_download:
            return "Needs downloading"
        if item.is_missing:
            return "File missing"
        parts: list[str] = []
        if item.source:
            parts.append(item.source)
        else:
            parts.append("Audio" if item.is_audio else item.type.value.capitalize())
        if item.start_seconds > 0 and item.end_seconds > 0:
            parts.append(f"{format_time(item.start_seconds)}–{format_time(item.end_seconds)}")
        elif item.start_seconds > 0:
            parts.append(f"starts {item.start_seconds:.1f}s")
        if len(item.slides) > 1:
            parts.append(f"{len(item.slides)} slides")
        return " · ".join(parts)

    def _toggle_row_check(self, item: MediaItem) -> None:
        if item.id in self.selection:
            self.selection.discard(item.id)
        else:
            self.selection.add(item.id)
        self._defer_refresh()
        self._notify_selection()

    def _on_row_click(self, item: MediaItem, event: tk.Event) -> None:
        if self.selecting or (event.state & 0x0004):
            self._toggle_row_check(item)
            return
        self.selection = {item.id}
        if self.media.switcher_mode:
            if item.id != self.media.preview_id:
                self.media.stage(item)
        else:
            if item.id != self.media.current_id:
                self.media.play_item(item)
        self._defer_refresh()
        self._notify_selection()

    def _open_end_tab(self, item: MediaItem) -> None:
        self.selection = {item.id}
        self._defer_refresh()
        self._notify_selection()
        if "focus_playback_tab" in self.cb:
            self.cb["focus_playback_tab"]()

    def _show_row_context_menu(self, item: MediaItem, e: tk.Event) -> None:
        if item.id not in self.selection:
            self.selection = {item.id}
            self.refresh()
            self._notify_selection()

        menu = mtk.ContextMenu(self.winfo_toplevel(), width=240)
        if len(self.selection) > 1:
            menu.add_command(
                f"Remove {len(self.selection)} Cues",
                command=self.remove_selected,
                icon="trash_2",
                bootstyle="danger",
            )
            menu.popup(e.x_root, e.y_root)
            return

        menu.add_command("Play Now (Cut)", command=lambda: self.media.play_item(item, SwitchTransition.CUT), icon="zap", bootstyle="danger")
        menu.add_command("Stage on Preview", command=lambda: self.media.stage(item), icon="monitor_play", bootstyle="success")
        menu.add_command("Fade to Program", command=lambda: self.media.play_item(item, SwitchTransition.FADE), icon="blend", bootstyle="primary")
        menu.add_separator()

        if item.is_countdown and "edit_countdown_cue" in self.cb:
            menu.add_command(
                "Edit Countdown…",
                command=lambda: self.cb["edit_countdown_cue"](item),
                icon="timer",
                bootstyle="primary",
            )
            menu.add_separator()
        elif not item.is_live:
            if item.type is MediaType.VIDEO and not item.is_audio:
                menu.add_command("Skip opening black", command=lambda: self.media.skip_opening_black(item), icon="scissors")
                if item.start_seconds > 0:
                    menu.add_command("Start from beginning", command=lambda: self._reset_start(item), icon="refresh_ccw")
                menu.add_separator()

        if self.media.cue_filter is CueFilter.ALL:
            idx = self.media.index_of(item.id)
            if idx is not None and idx > 0:
                menu.add_command("Move Up", command=lambda: self.media.move_cue(idx, idx - 1), icon="chevron_up")
            if idx is not None and idx < len(self.media.media_items) - 1:
                menu.add_command("Move Down", command=lambda: self.media.move_cue(idx, idx + 1), icon="chevron_down")

        menu.add_command(
            "Show camera box on cue" if item.hides_camera_box else "Hide camera box on cue",
            command=lambda: self._toggle_hide_box(item),
            icon="eye_off" if not item.hides_camera_box else "picture_in_picture",
        )
        menu.add_separator()
        menu.add_command("Duplicate", command=lambda: self.media.duplicate_cue(item.id), icon="copy")
        menu.add_command("Remove", command=lambda: self.media.remove_cues({item.id}), icon="trash_2", bootstyle="danger")
        menu.popup(e.x_root, e.y_root)

    def _reset_start(self, item: MediaItem) -> None:
        item.start_seconds = 0.0
        item.start_is_auto = False
        self.media._mark_edited()
        self.media._notify()

    def _toggle_hide_box(self, item: MediaItem) -> None:
        item.hides_camera_box = not item.hides_camera_box
        self.media._mark_edited()
        self.media._notify()
