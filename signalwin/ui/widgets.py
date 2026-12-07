"""Shared high-DPI broadcast widgets built on ModernTtk (LevelMeter, SeekBar, ThumbnailCache, Divider)."""

from __future__ import annotations

import math
import queue
import threading
import tkinter as tk
from pathlib import Path
from typing import Callable

import modernttk as mtk
from modernttk.utils import blend_colors, create_rounded_rect_image, hex_to_rgb
from PIL import Image, ImageDraw, ImageTk

from ..core.audio_engine import MeterModel
from ..core.video_probe import extract_thumbnail
from .theme import monitor_stage_bg, palette


_UI_QUEUE: queue.SimpleQueue[tuple[tk.Misc, Callable[[], None], int]] = queue.SimpleQueue()


def drain_ui_queue() -> None:
    """Execute queued cross-thread UI callbacks safely on the Tk main thread."""
    if threading.current_thread() is not threading.main_thread():
        return
    processed = 0
    while processed < 64:
        try:
            widget, fn, delay_ms = _UI_QUEUE.get_nowait()
        except queue.Empty:
            break
        processed += 1
        try:
            if not widget.winfo_exists():
                continue
            if delay_ms <= 0:
                fn()
            else:
                widget.after(delay_ms, lambda w=widget, f=fn: f() if w.winfo_exists() else None)
        except (tk.TclError, RuntimeError):
            pass


def safe_after(widget: tk.Misc, fn: Callable[[], None], delay_ms: int = 0) -> None:
    """Thread-safe, destroy-safe Tk callback scheduler.

    - On the Tk main thread: schedules directly via ``widget.after``.
    - From any worker thread: pushes onto ``_UI_QUEUE`` without touching Tcl/Tk,
      so background threads never corrupt Tcl's interpreter or command table.
    """
    if threading.current_thread() is not threading.main_thread():
        _UI_QUEUE.put((widget, fn, int(delay_ms)))
        return
    try:
        if widget.winfo_exists():
            widget.after(delay_ms, lambda: fn() if widget.winfo_exists() else None)
    except (tk.TclError, RuntimeError):
        pass


def format_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


class Divider(tk.Frame):
    """Subtle 1px theme-reactive divider line."""

    def __init__(self, parent: tk.Misc, orient: str = "horizontal", **kwargs) -> None:
        p = palette()
        if orient == "vertical":
            super().__init__(parent, width=1, bg=p.divider, **kwargs)
        else:
            super().__init__(parent, height=1, bg=p.divider, **kwargs)
        self._unsub = mtk.ThemeManager.instance().subscribe(self._on_theme)
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _on_theme(self, p: mtk.ThemePalette) -> None:
        try:
            self.configure(bg=p.divider)
        except tk.TclError:
            pass

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        if self._unsub:
            self._unsub()
            self._unsub = None


class LevelMeter(tk.Canvas):
    """Anti-aliased stereo horizontal VU meter with -60..0 dB scale and peak hold markers."""

    def __init__(
        self,
        parent: tk.Misc,
        width: int = 84,
        height: int = 14,
        bg_override: str | None = None,
    ) -> None:
        p = palette()
        bg = bg_override or p.surface
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self._mw = width
        self._mh = height
        self._bg_override = bg_override
        self._photo: ImageTk.PhotoImage | None = None
        self._last_sig: tuple[int, int, int, int, str] | None = None
        self._unsub = mtk.ThemeManager.instance().subscribe(self._on_theme)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.draw_levels(0.0, 0.0, 0.0, 0.0)

    def _on_theme(self, p: mtk.ThemePalette) -> None:
        try:
            bg = self._bg_override or p.surface
            self.configure(bg=bg)
            self._last_sig = None
            self.draw_levels(0.0, 0.0, 0.0, 0.0)
        except tk.TclError:
            pass

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        if self._unsub:
            self._unsub()
            self._unsub = None

    def set_bg(self, bg_hex: str) -> None:
        self._bg_override = bg_hex
        self.configure(bg=bg_hex)
        self._last_sig = None

    def update_from(self, model: MeterModel) -> None:
        self.draw_levels(model.left, model.right, model.peak_left, model.peak_right)

    def draw_levels(self, left: float, right: float, peak_l: float, peak_r: float) -> None:
        p = palette()
        bg = self._bg_override or p.surface
        sig = (
            int(round(left * self._mw)),
            int(round(right * self._mw)),
            int(round(peak_l * self._mw)),
            int(round(peak_r * self._mw)),
            bg,
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig

        # 2x supersampled rounded stereo pill bars
        sc = 2
        W, H = self._mw * sc, self._mh * sc
        img = Image.new("RGB", (W, H), bg)
        draw = ImageDraw.Draw(img)
        track_col = "#2A2D36" if p.mode == "dark" else "#C6CCD8"

        bar_h = max(4, (H - 6) // 2)
        ys = [1, 1 + bar_h + 4]
        for y, (val, pk) in zip(ys, ((left, peak_l), (right, peak_r))):
            r = bar_h // 2
            draw.rounded_rectangle([0, y, W - 1, y + bar_h], radius=r, fill=track_col)
            fw = int(round(max(0.0, min(1.0, val)) * W))
            if fw > 2:
                g_end = min(fw, int(W * 0.70))
                if g_end > 2:
                    draw.rounded_rectangle([0, y, g_end, y + bar_h], radius=r, fill="#22C55E")
                if fw > int(W * 0.70):
                    y_end = min(fw, int(W * 0.88))
                    draw.rectangle([int(W * 0.70), y, y_end, y + bar_h], fill="#F59E0B")
                if fw > int(W * 0.88):
                    draw.rounded_rectangle([int(W * 0.88), y, fw, y + bar_h], radius=r, fill="#EF4444")
            if pk > 0.015:
                px = min(W - 4, max(0, int(round(pk * W))))
                pcol = "#EF4444" if pk > 0.90 else ("#F5F5F5" if p.mode == "dark" else "#1F2937")
                draw.rectangle([px, y, px + 3, y + bar_h], fill=pcol)

        down = img.resize((self._mw, self._mh), Image.Resampling.LANCZOS)
        self._photo = ImageTk.PhotoImage(down)
        self.delete("all")
        self.create_image(0, 0, anchor="nw", image=self._photo)


class SeekBar(tk.Frame):
    """Sleek studio seek bar with LEFT, current playhead, ModernTtk Slider, and TOTAL."""

    def __init__(
        self,
        parent: tk.Misc,
        on_seek: Callable[[float], None],
        bootstyle: str = "primary",
    ) -> None:
        bg = monitor_stage_bg()
        super().__init__(parent, bg=bg)
        self._on_seek = on_seek
        self._bootstyle = bootstyle
        self._duration = 0.0
        self._enabled = False
        self._internal = False
        self._dragging = False
        self._last_clock_sig: tuple | None = None

        p = palette()
        self.left_lbl = tk.Label(self, text="--:--", bg=bg, fg=p.fg_muted, font=("Consolas", 8), width=6, anchor="w")
        self.left_lbl.pack(side="left", padx=(0, 6))

        self.slider = mtk.Slider(
            self,
            from_=0.0,
            to=100.0,
            value=0.0,
            bootstyle=bootstyle,
            show_value=False,
            width=80,
            height=22,
            command=self._on_slide,
        )
        self.slider.bind("<ButtonPress-1>", lambda _e: setattr(self, "_dragging", True), add="+")
        self.slider.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_dragging", False), add="+")
        self.slider.pack(side="left", fill="x", expand=True)

        self.total_lbl = tk.Label(self, text="--:--", bg=bg, fg=p.fg_muted, font=("Consolas", 8), width=6, anchor="e")
        self.total_lbl.pack(side="right", padx=(6, 0))

        self._unsub = mtk.ThemeManager.instance().subscribe(self._on_theme)
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _on_theme(self, p: mtk.ThemePalette) -> None:
        try:
            bg = monitor_stage_bg()
            self.configure(bg=bg)
            self.left_lbl.configure(bg=bg, fg=p.fg_muted)
            self.total_lbl.configure(bg=bg, fg=p.fg_muted)
        except tk.TclError:
            pass

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        if self._unsub:
            self._unsub()
            self._unsub = None

    def _on_slide(self, pct: float) -> None:
        if self._internal or not self._enabled or self._duration <= 0:
            return
        sec = max(0.0, min(self._duration, (pct / 100.0) * self._duration))
        self._on_seek(sec)

    def update_clock(self, enabled: bool, current: float, duration: float) -> None:
        self._enabled = enabled and duration > 0.0
        self._duration = max(0.0, duration)
        if not self._enabled:
            if self._last_clock_sig == ("off",):
                return
            self._last_clock_sig = ("off",)
            self.left_lbl.configure(text="--:--")
            self.total_lbl.configure(text="--:--")
            self._internal = True
            try:
                self.slider.set(0.0)
            except Exception:
                pass
            finally:
                self._internal = False
            return

        cur = max(0.0, min(self._duration, current))
        rem = max(0.0, self._duration - cur)
        sig = ("on", int(round(rem * 10)), int(round(self._duration * 10)), self._dragging)
        if sig == self._last_clock_sig:
            return
        self._last_clock_sig = sig
        self.left_lbl.configure(text=f"-{format_time(rem)}")
        self.total_lbl.configure(text=format_time(self._duration))
        if self._dragging:
            return
        pct = (cur / self._duration) * 100.0
        self._internal = True
        try:
            self.slider.set(pct)
        except Exception:
            pass
        finally:
            self._internal = False


class ThumbnailCache:
    """Async background PIL thumbnail cache for cue rows."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._images: dict[str, Image.Image | None] = {}
        self._pending: set[str] = set()

    def get(
        self,
        path: Path,
        start_seconds: float,
        cover_path: Path | None,
        on_ready: Callable[[], None] | None = None,
    ) -> Image.Image | None:
        target = cover_path if (cover_path and cover_path.is_file()) else path
        key = f"{target}|{start_seconds:.2f}"
        with self._lock:
            if key in self._images:
                return self._images[key]
            if key in self._pending:
                return None
            self._pending.add(key)

        def _work() -> None:
            img = extract_thumbnail(target, at_seconds=start_seconds, size=(144, 81))
            with self._lock:
                self._images[key] = img
                self._pending.discard(key)
            if on_ready is not None:
                try:
                    on_ready()
                except Exception:
                    pass

        threading.Thread(target=_work, daemon=True).start()
        return None


_DL_FRAMES = 24
_DL_PIL_CACHE: dict[tuple[int, int, str, str, str | None, int], Image.Image] = {}
_DL_TK_CACHE: dict[tuple[int, int, int, str, str, str | None, int], ImageTk.PhotoImage] = {}


def _draw_aa_round_segment(
    draw: ImageDraw.ImageDraw,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    width: float,
    rgba: tuple[int, int, int, int],
) -> None:
    """Draw a clean rounded-cap line segment on a supersampled PIL canvas."""
    w = max(1, int(round(width)))
    r = width / 2.0
    draw.line([(x0, y0), (x1, y1)], fill=rgba, width=w)
    draw.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=rgba)
    draw.ellipse([x1 - r, y1 - r, x1 + r, y1 + r], fill=rgba)


def _render_downloading_glyph_pil(
    px_size: int,
    frame_idx: int,
    accent_hex: str,
    track_hex: str,
    bg_hex: str | None = None,
    progress_bucket: int = -1,
) -> Image.Image:
    """Render a 6x supersampled, LANCZOS anti-aliased animated downloading glyph."""
    key = (px_size, frame_idx, accent_hex, track_hex, bg_hex, progress_bucket)
    cached = _DL_PIL_CACHE.get(key)
    if cached is not None:
        return cached

    sc = 6
    S = px_size * sc
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")

    cx = S / 2.0
    cy = S / 2.0
    # Crisp outer ring with slight margin so LANCZOS never clips outer antialiasing
    r = (px_size / 2.0 - 1.3) * sc
    sw = max(1.6, px_size * 0.082) * sc
    r_dot = sw * 0.50

    ar, ag, ab = hex_to_rgb(accent_hex)
    tr, tg, tb = hex_to_rgb(track_hex)

    # 1. Clean circular background track (uniform alpha, exact stroke width)
    track_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    t_draw = ImageDraw.Draw(track_layer, "RGBA")
    bbox = [cx - r - r_dot, cy - r - r_dot, cx + r + r_dot, cy + r + r_dot]
    t_draw.ellipse(bbox, outline=(tr, tg, tb, 210), width=max(2, int(round(sw))))
    canvas = Image.alpha_composite(canvas, track_layer)

    # 2. Optional determinate progress arc on its own single-opacity layer (zero overlapping haze!)
    if progress_bucket > 0:
        prog_frac = min(1.0, progress_bucket / 40.0)
        prog_deg = prog_frac * 360.0
        prog_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        p_draw = ImageDraw.Draw(prog_layer, "RGBA")
        # PIL arc angles: 0 is 3 o'clock, clockwise; -90 is 12 o'clock
        p_draw.arc(bbox, start=-90.0, end=-90.0 + prog_deg, fill=(ar, ag, ab, 255), width=max(2, int(round(sw))))
        # Rounded end caps on the progress arc
        for ang_deg in (-90.0, -90.0 + prog_deg):
            rad = math.radians(ang_deg)
            ex, ey = cx + r * math.cos(rad), cy + r * math.sin(rad)
            p_draw.ellipse([ex - r_dot, ey - r_dot, ex + r_dot, ey + r_dot], fill=(ar, ag, ab, 255))
        # Apply uniform translucent alpha cleanly in one pass
        pr, pg, pb, pa = prog_layer.split()
        pa = pa.point(lambda a: int(a * 0.42))
        prog_layer = Image.merge("RGBA", (pr, pg, pb, pa))
        canvas = Image.alpha_composite(canvas, prog_layer)

    # 3. Sleek smooth-tapered rotating comet arc (single crisp alpha gradient, rounded leading cap)
    t = (frame_idx % _DL_FRAMES) / float(_DL_FRAMES)
    head_deg = -90.0 + t * 360.0
    tail_span = 115.0
    # Draw short contiguous arc segments from tail -> head so there is zero banding or double-compounding
    seg_count = 28
    comet_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    c_draw = ImageDraw.Draw(comet_layer, "RGBA")
    seg_step = tail_span / seg_count
    for i in range(seg_count):
        u = (i + 1) / float(seg_count)
        a0 = head_deg - tail_span + i * seg_step
        a1 = a0 + seg_step + 0.8
        alpha = int(round((u ** 1.6) * 255))
        if alpha < 8:
            continue
        c_draw.arc(bbox, start=a0, end=a1, fill=(ar, ag, ab, alpha), width=max(2, int(round(sw))))
    # Crisp rounded leading cap at head_deg
    hrad = math.radians(head_deg)
    hx, hy = cx + r * math.cos(hrad), cy + r * math.sin(hrad)
    c_draw.ellipse([hx - r_dot, hy - r_dot, hx + r_dot, hy + r_dot], fill=(ar, ag, ab, 255))
    canvas = Image.alpha_composite(canvas, comet_layer)

    # 4. Crisp, sleek floating downward arrow + refined tray bar
    draw = ImageDraw.Draw(canvas, "RGBA")
    bounce = math.sin(2.0 * math.pi * t) * (r * 0.08)
    arrow_w = max(1.4, px_size * 0.078) * sc
    arrow_col = (ar, ag, ab, 255)

    shaft_top = cy - r * 0.40 + bounce
    tip_y = cy + r * 0.16 + bounce
    head_dx = r * 0.26
    head_dy = r * 0.23

    _draw_aa_round_segment(draw, cx, shaft_top, cx, tip_y, arrow_w, arrow_col)
    _draw_aa_round_segment(draw, cx - head_dx, tip_y - head_dy, cx, tip_y, arrow_w, arrow_col)
    _draw_aa_round_segment(draw, cx + head_dx, tip_y - head_dy, cx, tip_y, arrow_w, arrow_col)

    # Clean bottom tray bar
    tray_y = cy + r * 0.44
    tray_hw = r * 0.34
    _draw_aa_round_segment(draw, cx - tray_hw, tray_y, cx + tray_hw, tray_y, arrow_w * 0.92, (ar, ag, ab, 225))

    down = canvas.resize((px_size, px_size), Image.Resampling.LANCZOS)
    if bg_hex:
        br, bg_g, bb = hex_to_rgb(bg_hex)
        base = Image.new("RGBA", (px_size, px_size), (br, bg_g, bb, 255))
        down = Image.alpha_composite(base, down).convert("RGB")

    if len(_DL_PIL_CACHE) > 640:
        _DL_PIL_CACHE.clear()
    _DL_PIL_CACHE[key] = down
    return down


def draw_downloading_glyph(
    canvas: tk.Canvas,
    cx: float,
    cy: float,
    radius: float,
    phase: int,
    *,
    accent_hex: str,
    track_hex: str,
    bg_hex: str | None = None,
    progress: float | None = None,
    tag: str = "dl_anim",
) -> None:
    """Draw a crisp 6x supersampled anti-aliased animated downloading symbol on ``canvas``."""
    px_size = max(16, int(round(max(6.0, float(radius)) * 2.0 + 4.0)))
    frame_idx = int(phase) % _DL_FRAMES
    prog_bucket = -1
    if progress is not None and progress > 0.01:
        prog_bucket = max(1, min(40, int(round(max(0.0, min(1.0, float(progress))) * 40.0))))

    interp_id = id(canvas.tk)
    tk_key = (interp_id, px_size, frame_idx, accent_hex, track_hex, bg_hex, prog_bucket)
    photo = _DL_TK_CACHE.get(tk_key)
    if photo is None:
        pil_img = _render_downloading_glyph_pil(
            px_size,
            frame_idx,
            accent_hex,
            track_hex,
            bg_hex=bg_hex,
            progress_bucket=prog_bucket,
        )
        photo = ImageTk.PhotoImage(pil_img, master=canvas)
        if len(_DL_TK_CACHE) > 640:
            _DL_TK_CACHE.clear()
        _DL_TK_CACHE[tk_key] = photo

    # Keep a direct reference on the canvas as well so Tk never drops the image
    setattr(canvas, f"_dl_photo_{tag}", photo)
    canvas.create_image(cx, cy, image=photo, anchor="center", tags=(tag,))


import tkinter.font as tkfont


class DownloadingIndicator(tk.Frame):
    """Animated anti-aliased downloading symbol + 'Downloading…' label for banners, Meetings tab, and header bar."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        text: str = "Downloading",
        detail: str = "",
        surface_role: str = "surface",
        icon_size: int = 20,
        pill: bool = False,
        animate: bool = True,
    ) -> None:
        self._base_text = text
        self._detail = detail
        self._surface_role = surface_role
        self._icon_size = max(18, int(icon_size))
        self._pill = pill
        self._phase = 0
        self._anim_job: str | None = None
        self._running = False
        self._pill_photo: ImageTk.PhotoImage | None = None
        self._pill_sig: tuple[int, int, str, str, str] | None = None
        self._font = tkfont.Font(family="Segoe UI Semibold", size=9)

        outer_bg = self._resolve_outer_bg()
        super().__init__(parent, bg=outer_bg, bd=0, highlightthickness=0)

        self._cv = tk.Canvas(
            self,
            width=120,
            height=self._target_height(),
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
        )
        self._cv.pack(fill="both", expand=True)

        self._unsub = mtk.ThemeManager.instance().subscribe(self._on_theme)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._draw_frame()
        if animate:
            self.start()

    def _resolve_outer_bg(self) -> str:
        p = palette()
        return {
            "bg": p.bg,
            "surface": p.surface,
            "surface_alt": p.surface_alt,
        }.get(self._surface_role, p.surface)

    def _resolve_bg(self) -> str:
        p = palette()
        base = self._resolve_outer_bg()
        if self._pill:
            return blend_colors(base, p.primary, 0.14 if p.mode == "dark" else 0.10)
        return base

    def _target_height(self) -> int:
        return max(self._icon_size + (10 if self._pill else 4), 28 if self._pill else 24)

    def _formatted_text(self) -> str:
        dots = "." * ((self._phase // 6) % 3 + 1)
        if self._detail:
            return f"{self._base_text}{dots}  {self._detail}"
        return f"{self._base_text}{dots}"

    def _measure_text(self) -> str:
        if self._detail:
            return f"{self._base_text}...  {self._detail}"
        return f"{self._base_text}..."

    def set_detail(self, detail: str) -> None:
        if detail == self._detail:
            return
        self._detail = detail
        if self.winfo_exists():
            try:
                self._draw_frame()
            except tk.TclError:
                pass

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._tick()

    def stop(self) -> None:
        self._running = False
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except tk.TclError:
                pass
            self._anim_job = None

    def _draw_frame(self) -> None:
        if not self.winfo_exists():
            return
        p = palette()
        outer_bg = self._resolve_outer_bg()
        fill_bg = self._resolve_bg()
        track = blend_colors(fill_bg, p.primary, 0.28)

        pad_x = 10 if self._pill else 2
        gap = 7
        text_w = self._font.measure(self._measure_text())
        w = max(84, pad_x + self._icon_size + gap + text_w + pad_x)
        h = self._target_height()

        if int(self._cv.cget("width")) != w or int(self._cv.cget("height")) != h:
            self._cv.configure(width=w, height=h)
        if self._cv.cget("bg") != outer_bg:
            self._cv.configure(bg=outer_bg)
            self.configure(bg=outer_bg)

        self._cv.delete("all")

        if self._pill:
            bdr = blend_colors(outer_bg, p.primary, 0.55)
            sig = (w, h, fill_bg, bdr, outer_bg)
            if sig != self._pill_sig or self._pill_photo is None:
                self._pill_photo = create_rounded_rect_image(
                    w,
                    h,
                    h // 2,
                    fill_hex=fill_bg,
                    border_hex=bdr,
                    border_width=1,
                    bg_hex=outer_bg,
                )
                self._pill_sig = sig
            self._cv.create_image(0, 0, image=self._pill_photo, anchor="nw")

        icon_cx = pad_x + self._icon_size / 2.0
        cy = h / 2.0
        draw_downloading_glyph(
            self._cv,
            icon_cx,
            cy,
            self._icon_size / 2.0 - 2.0,
            self._phase,
            accent_hex=p.primary,
            track_hex=track,
            bg_hex=fill_bg,
        )
        self._cv.create_text(
            pad_x + self._icon_size + gap,
            cy,
            text=self._formatted_text(),
            fill=p.primary,
            font=self._font,
            anchor="w",
        )

    def _tick(self) -> None:
        self._anim_job = None
        if not self._running or not self.winfo_exists():
            return
        self._phase = (self._phase + 1) % 3600
        try:
            self._draw_frame()
        except tk.TclError:
            self._running = False
            return
        self._anim_job = self.after(42, self._tick)

    def _on_theme(self, p: mtk.ThemePalette) -> None:
        if not self.winfo_exists():
            return
        try:
            self._pill_sig = None
            outer_bg = self._resolve_outer_bg()
            self.configure(bg=outer_bg)
            self._cv.configure(bg=outer_bg)
            self._draw_frame()
        except tk.TclError:
            pass

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        self.stop()
        if self._unsub:
            self._unsub()
            self._unsub = None
