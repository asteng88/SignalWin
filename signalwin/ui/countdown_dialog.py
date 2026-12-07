"""CountdownDialog — Interactive ModernTtk dialog for creating & editing live Countdown Timer cues."""

from __future__ import annotations

import datetime
import time
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable

import modernttk as mtk
from modernttk.utils import blend_colors, create_rounded_rect_image, hex_to_rgb
from PIL import Image, ImageDraw, ImageTk

from ..core.countdown_renderer import CountdownRenderer
from ..core.welcome_cue import WELCOME_BACKGROUNDS
from ..models.countdown import CountdownSpec, CountdownStyle, CountdownTheme
from .theme import apply_windows_titlebar, palette
from .widgets import Divider

_PRESET_DURATIONS: tuple[tuple[str, int], ...] = (
    ("30s", 30),
    ("1m", 60),
    ("2m", 120),
    ("3m", 180),
    ("5m", 300),
    ("10m", 600),
    ("15m", 900),
    ("30m", 1800),
)

_BACKDROP_OPTIONS: list[tuple[str, str]] = [
    ("Studio Gradient", "theme"),
    ("Pure Black", "black"),
] + [(bg.title, bg.key) for bg in WELCOME_BACKGROUNDS]

_FADE_CHOICES: tuple[tuple[str, float], ...] = (
    ("0.5s", 0.5),
    ("1.0s", 1.0),
    ("1.5s", 1.5),
    ("2.0s", 2.0),
    ("3.0s", 3.0),
)


class CountdownDialog(tk.Toplevel):
    """Studio-grade Countdown Timer designer with live animated 16:9 preview & 6 visual styles."""

    def __init__(
        self,
        parent: tk.Misc,
        on_save: Callable[[CountdownSpec, str | None], None],
        initial_spec: CountdownSpec | None = None,
        initial_name: str | None = None,
        editing: bool = False,
    ) -> None:
        super().__init__(parent)
        self._on_save = on_save
        self._editing = editing
        self._initial_name = (initial_name or "").strip()

        spec = initial_spec or CountdownSpec(
            duration_seconds=300.0,
            style=CountdownStyle.MODERN,
            theme=CountdownTheme.STUDIO_BLUE,
            title="Program Begins In",
            background="theme",
            warn_final_ten=True,
            fade_to_black=True,
            fade_duration=1.5,
        )

        self._style_val: CountdownStyle = spec.style
        self._theme_val: CountdownTheme = spec.theme
        self._bg_val: str = spec.background
        self._fade_dur_val: float = spec.fade_duration

        self._preview_photo: ImageTk.PhotoImage | None = None
        self._style_photos: list[ImageTk.PhotoImage] = []
        self._style_thumbs: dict[CountdownStyle, ImageTk.PhotoImage] = {}
        self._style_canvases: dict[CountdownStyle, tk.Canvas] = {}
        self._theme_btns: dict[CountdownTheme, mtk.Button] = {}
        self._renderer: CountdownRenderer | None = None
        self._anim_job: str | None = None
        self._anim_t0: float = time.monotonic()
        self._preview_playing: bool = True

        self.title("Edit Countdown Timer — SignalWin" if editing else "Add Countdown Timer — SignalWin")
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        dlg_w = min(960, max(820, sw - 80))
        dlg_h = min(715, max(580, sh - 70))
        dx = max(20, (sw - dlg_w) // 2)
        dy = max(20, (sh - dlg_h) // 2)
        self.geometry(f"{dlg_w}x{dlg_h}+{dx}+{dy}")
        self.minsize(820, 560)
        self.transient(parent)
        self.configure(bg=palette().bg)
        apply_windows_titlebar(self)

        # Precompute rounded preview mask (336x189 crisp 16:9)
        self._pw, self._ph = 336, 189
        sc = 2
        big_mask = Image.new("L", (self._pw * sc, self._ph * sc), 0)
        ImageDraw.Draw(big_mask).rounded_rectangle([0, 0, self._pw * sc - 1, self._ph * sc - 1], radius=20, fill=255)
        self._prev_mask = big_mask.resize((self._pw, self._ph), Image.Resampling.LANCZOS)

        pal = palette()
        self._prev_bg = Image.new("RGBA", (self._pw, self._ph), (*hex_to_rgb(pal.surface), 255))
        bdr_big = Image.new("RGBA", (self._pw * sc, self._ph * sc), (0, 0, 0, 0))
        ImageDraw.Draw(bdr_big).rounded_rectangle(
            [1, 1, self._pw * sc - 2, self._ph * sc - 2],
            radius=20,
            outline=(*hex_to_rgb(pal.border_strong), 220),
            width=2,
        )
        self._prev_border = bdr_big.resize((self._pw, self._ph), Image.Resampling.LANCZOS)

        # Pinned footer bar first so bottom action buttons are always reachable
        footer = mtk.Frame(self, surface_role="surface")
        footer.pack(side="bottom", fill="x")
        Divider(footer).pack(fill="x")
        f_inner = mtk.Frame(footer, surface_role="surface")
        f_inner.pack(fill="x", padx=18, pady=12)

        self._summary_lbl = mtk.Label(
            f_inner,
            text="",
            muted=True,
            surface_role="surface",
            font_size_delta=-1,
            anchor="w",
        )
        self._summary_lbl.pack(side="left", fill="x", expand=True)

        self._save_btn = mtk.Button(
            f_inner,
            text="Update Countdown" if editing else "Add Countdown Cue",
            icon="check" if editing else "timer",
            bootstyle="primary-pill",
            height=34,
            padx=16,
            command=self._commit,
        )
        self._save_btn.pack(side="right")

        mtk.Button(
            f_inner,
            text="Cancel",
            icon="close",
            bootstyle="danger-outline",
            pill=True,
            height=34,
            padx=14,
            command=self.destroy,
        ).pack(side="right", padx=(0, 8))

        # Main scrollable body
        self._scroll = mtk.ScrollableFrame(self, surface_role="bg", padding=12)
        self._scroll.pack(side="top", fill="both", expand=True)
        body = self._scroll.body

        # --- Section 1: Live Preview + Time & Label Controls ---
        top_card = mtk.Card(
            body,
            title="Countdown Timer",
            subtitle="Set the countdown length and optional label. Live preview animates in real time.",
            padding=12,
        )
        top_card.pack(fill="x", pady=(0, 8))

        top_grid = mtk.Frame(top_card.body, surface_role="surface")
        top_grid.pack(fill="x")

        # Left column: 16:9 Live Preview
        left_prev = mtk.Frame(top_grid, surface_role="surface")
        left_prev.pack(side="left", padx=(0, 18), anchor="n")

        self._prev_lbl = tk.Label(left_prev, bg=palette().surface, bd=0)
        self._prev_lbl.pack()

        prev_bar = mtk.Frame(left_prev, surface_role="surface")
        prev_bar.pack(fill="x", pady=(6, 0))
        self._style_desc_lbl = mtk.Label(
            prev_bar,
            text="",
            muted=True,
            surface_role="surface",
            font_size_delta=-1,
            anchor="w",
            wraplength=290,
            justify="left",
        )
        self._style_desc_lbl.pack(side="left", fill="x", expand=True)

        self._prev_toggle_btn = mtk.Button(
            prev_bar,
            text="Pause",
            icon="pause",
            bootstyle="primary-subtle",
            pill=True,
            height=24,
            padx=8,
            command=self._toggle_preview_play,
        )
        self._prev_toggle_btn.pack(side="right")

        # Right column: Duration inputs, Quick Presets, Target Clock Time, Title
        right_ctrl = mtk.Frame(top_grid, surface_role="surface")
        right_ctrl.pack(side="left", fill="both", expand=True)

        mtk.Label(right_ctrl, text="Duration", bold=True, anchor="w", surface_role="surface", font_size_delta=-1).pack(
            anchor="w", pady=(0, 4)
        )

        total_s = int(round(spec.duration_seconds))
        init_h = total_s // 3600
        init_m = (total_s % 3600) // 60
        init_sec = total_s % 60

        hms_row = mtk.Frame(right_ctrl, surface_role="surface")
        hms_row.pack(fill="x", pady=(0, 8))

        self._ent_h = mtk.Entry(hms_row, placeholder="0", width=66, height=34)
        self._ent_h.set(str(init_h))
        self._ent_h.pack(side="left")
        mtk.Label(hms_row, text="h", muted=True, surface_role="surface").pack(side="left", padx=(4, 10))

        self._ent_m = mtk.Entry(hms_row, placeholder="05", width=66, height=34)
        self._ent_m.set(str(init_m))
        self._ent_m.pack(side="left")
        mtk.Label(hms_row, text="m", muted=True, surface_role="surface").pack(side="left", padx=(4, 10))

        self._ent_s = mtk.Entry(hms_row, placeholder="00", width=66, height=34)
        self._ent_s.set(f"{init_sec:02d}")
        self._ent_s.pack(side="left")
        mtk.Label(hms_row, text="s", muted=True, surface_role="surface").pack(side="left", padx=(4, 0))

        for ent in (self._ent_h, self._ent_m, self._ent_s):
            ent.entry.bind("<KeyRelease>", lambda _e: self._rebuild_preview(), add="+")
            ent.entry.bind("<FocusOut>", lambda _e: self._rebuild_preview(), add="+")

        # Quick duration presets (2 crisp rows of 4 pills)
        pres_row1 = mtk.Frame(right_ctrl, surface_role="surface")
        pres_row1.pack(fill="x", pady=(0, 4))
        pres_row2 = mtk.Frame(right_ctrl, surface_role="surface")
        pres_row2.pack(fill="x", pady=(0, 10))
        for idx, (plbl, psec) in enumerate(_PRESET_DURATIONS):
            row_host = pres_row1 if idx < 4 else pres_row2
            mtk.Button(
                row_host,
                text=plbl,
                icon="timer",
                bootstyle="primary-subtle",
                pill=True,
                height=26,
                padx=9,
                command=lambda s=psec: self._apply_preset_seconds(s),
            ).pack(side="left", padx=(0, 5))

        # Count down to specific time of day helper
        tod_row = mtk.Frame(right_ctrl, surface_role="surface")
        tod_row.pack(fill="x", pady=(0, 10))
        mtk.Label(tod_row, text="Or until time", muted=True, surface_role="surface", font_size_delta=-1).pack(
            side="left", padx=(0, 6)
        )
        self._ent_tod = mtk.Entry(tod_row, placeholder="e.g. 10:00 or 19:30", width=148, height=30)
        self._ent_tod.pack(side="left", padx=(0, 6))
        mtk.Button(
            tod_row,
            text="Set",
            icon="check",
            bootstyle="primary-outline",
            pill=True,
            height=28,
            padx=10,
            command=self._apply_target_clock_time,
        ).pack(side="left")

        # Optional heading / label shown on timer
        mtk.Label(right_ctrl, text="Title / Caption (optional)", bold=True, anchor="w", surface_role="surface", font_size_delta=-1).pack(
            anchor="w", pady=(0, 4)
        )
        self._ent_title = mtk.Entry(right_ctrl, placeholder="e.g. Program Begins In  (leave blank for clock only)", width=350, height=34)
        if spec.title:
            self._ent_title.set(spec.title)
        self._ent_title.pack(fill="x")
        self._ent_title.entry.bind("<KeyRelease>", lambda _e: self._rebuild_preview(), add="+")

        # --- Section 2: Visual Style Picker (6 Broadcast Styles in 1 clean row) ---
        style_card = mtk.Card(
            body,
            title="Timer Style",
            subtitle="Choose how the countdown looks on screen.",
            padding=12,
        )
        style_card.pack(fill="x", pady=(0, 10))

        styles_grid = mtk.Frame(style_card.body, surface_role="surface")
        styles_grid.pack(fill="x")
        self._tile_font = tkfont.Font(family="Segoe UI Semibold", size=8)

        for idx, st in enumerate(CountdownStyle):
            styles_grid.columnconfigure(idx, weight=1, uniform="cdst")
            thumb = self._make_style_thumb(st)
            self._style_thumbs[st] = thumb
            cv = tk.Canvas(
                styles_grid,
                width=140,
                height=96,
                bd=0,
                highlightthickness=0,
                bg=palette().surface,
                cursor="hand2",
            )
            cv.grid(row=0, column=idx, padx=3, pady=2)
            self._style_canvases[st] = cv
            self._draw_style_tile(st, hovered=False)
            cv.bind("<Button-1>", lambda _e, s=st: self._select_style(s))
            cv.bind("<Enter>", lambda _e, s=st: self._draw_style_tile(s, hovered=True))
            cv.bind("<Leave>", lambda _e, s=st: self._draw_style_tile(s, hovered=False))

        # --- Section 3: Theme, Background & Fade-to-Black ---
        opt_card = mtk.Card(
            body,
            title="Look & Ending",
            subtitle="Pick an accent palette, backdrop, and automatic fade-to-black when the timer reaches 00:00.",
            padding=12,
        )
        opt_card.pack(fill="x")

        # Color theme row (all 6 themes including Deep Purple, with real vector icons)
        th_row = mtk.Frame(opt_card.body, surface_role="surface")
        th_row.pack(fill="x", pady=(0, 10))
        mtk.Label(th_row, text="Color theme", width=11, anchor="w", surface_role="surface").pack(side="left", padx=(0, 6))
        for th in CountdownTheme:
            b = mtk.Button(
                th_row,
                text=th.title,
                icon="check" if th is self._theme_val else "palette",
                bootstyle="primary-pill" if th is self._theme_val else "primary-subtle",
                pill=True,
                height=28,
                padx=9,
                command=lambda t=th: self._select_theme(t),
            )
            b.pack(side="left", padx=(0, 5))
            self._theme_btns[th] = b

        # Backdrop selector row
        bg_row = mtk.Frame(opt_card.body, surface_role="surface")
        bg_row.pack(fill="x", pady=(0, 10))
        mtk.Label(bg_row, text="Backdrop", width=11, anchor="w", surface_role="surface").pack(side="left", padx=(0, 6))
        bg_labels = [lbl for lbl, _ in _BACKDROP_OPTIONS]
        cur_bg_lbl = next((lbl for lbl, key in _BACKDROP_OPTIONS if key == self._bg_val), bg_labels[0])
        self._bg_combo = mtk.Combobox(
            bg_row,
            values=bg_labels,
            default=cur_bg_lbl,
            width=220,
            height=32,
            command=self._on_bg_selected,
        )
        self._bg_combo.pack(side="left", padx=(0, 14))

        self._warn_var = tk.BooleanVar(value=spec.warn_final_ten)
        self._warn_cb = mtk.Checkbox(
            bg_row,
            text="Highlight final 10 seconds",
            variable=self._warn_var,
            bootstyle="primary",
            command=self._rebuild_preview,
        )
        self._warn_cb.pack(side="left")

        # Fade to black row
        fade_row = mtk.Frame(opt_card.body, surface_role="surface")
        fade_row.pack(fill="x")
        self._fade_var = tk.BooleanVar(value=spec.fade_to_black)
        self._fade_cb = mtk.Checkbox(
            fade_row,
            text="Fade to black when countdown reaches 00:00",
            variable=self._fade_var,
            bootstyle="primary",
            command=self._update_summary,
        )
        self._fade_cb.pack(side="left", padx=(0, 18))

        mtk.Label(fade_row, text="Fade length", muted=True, surface_role="surface", font_size_delta=-1).pack(
            side="left", padx=(0, 6)
        )
        fade_labels = [lbl for lbl, _ in _FADE_CHOICES]
        closest_fade = min(_FADE_CHOICES, key=lambda x: abs(x[1] - self._fade_dur_val))[0]
        self._fade_combo = mtk.Combobox(
            fade_row,
            values=fade_labels,
            default=closest_fade,
            width=84,
            height=30,
            command=self._on_fade_selected,
        )
        self._fade_combo.pack(side="left")

        self.bind("<Destroy>", self._on_destroy, add="+")
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._commit())

        self._rebuild_preview()

        # Auto-size window height cleanly to fit all 3 cards + footer without clipping or unnecessary scroll
        self.update_idletasks()
        need_h = self._scroll.body.winfo_reqheight() + footer.winfo_reqheight() + 26
        fit_h = min(max(need_h, 620), max(580, sh - 64))
        fit_y = max(16, (sh - fit_h) // 2)
        self.geometry(f"{dlg_w}x{fit_h}+{dx}+{fit_y}")

    # --- Helpers ---

    def _parse_duration_seconds(self) -> float:
        def _num(ent: mtk.Entry) -> int:
            raw = ent.get().strip()
            try:
                return max(0, int(raw))
            except ValueError:
                return 0

        total = _num(self._ent_h) * 3600 + _num(self._ent_m) * 60 + _num(self._ent_s)
        return float(max(1, min(86_400, total)))

    def _current_spec(self) -> CountdownSpec:
        return CountdownSpec(
            duration_seconds=self._parse_duration_seconds(),
            style=self._style_val,
            theme=self._theme_val,
            title=self._ent_title.get().strip(),
            background=self._bg_val,
            warn_final_ten=bool(self._warn_var.get()),
            fade_to_black=bool(self._fade_var.get()),
            fade_duration=self._fade_dur_val,
        )

    def _apply_preset_seconds(self, seconds: int) -> None:
        h = seconds // 3600
        m = (seconds % 3600) // 60
        s = seconds % 60
        self._ent_h.set(str(h))
        self._ent_m.set(str(m))
        self._ent_s.set(f"{s:02d}")
        self._rebuild_preview()

    def _apply_target_clock_time(self) -> None:
        raw = self._ent_tod.get().strip().upper().replace(" ", "")
        if not raw:
            return
        is_pm = raw.endswith("PM")
        is_am = raw.endswith("AM")
        clean = raw.removesuffix("PM").removesuffix("AM")
        parts = clean.split(":")
        try:
            hh = int(parts[0])
            mm = int(parts[1]) if len(parts) > 1 else 0
            ss = int(parts[2]) if len(parts) > 2 else 0
        except (ValueError, IndexError):
            mtk.Toast.show(self, "Invalid Time", "Enter a clock time like 10:00 or 19:30.", bootstyle="danger")
            return
        if is_pm and hh < 12:
            hh += 12
        elif is_am and hh == 12:
            hh = 0
        if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
            mtk.Toast.show(self, "Invalid Time", "Hours must be 0–23 and minutes 0–59.", bootstyle="danger")
            return
        now = datetime.datetime.now()
        target = now.replace(hour=hh, minute=mm, second=ss, microsecond=0)
        if target <= now:
            target += datetime.timedelta(days=1)
        delta = max(1, int(round((target - now).total_seconds())))
        self._apply_preset_seconds(delta)

    def _make_style_thumb(self, style: CountdownStyle) -> ImageTk.PhotoImage:
        sample = CountdownSpec(
            duration_seconds=300.0,
            style=style,
            theme=self._theme_val,
            title="",
            background=self._bg_val,
        )
        # Render thumbnail at ~65% remaining so rings, hands & bars show clearly
        r = CountdownRenderer(sample, size=(224, 126))
        raw = r.render_image(195.0).convert("RGBA")
        mask = Image.new("L", raw.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, raw.size[0] - 1, raw.size[1] - 1], radius=14, fill=255)
        clipped = Image.new("RGBA", raw.size, (0, 0, 0, 0))
        clipped.paste(raw, (0, 0), mask)
        ph = ImageTk.PhotoImage(clipped.resize((120, 68), Image.Resampling.LANCZOS))
        self._style_photos.append(ph)
        return ph

    def _draw_style_tile(self, style: CountdownStyle, hovered: bool = False) -> None:
        cv = self._style_canvases.get(style)
        if cv is None or not cv.winfo_exists():
            return
        pal = palette()
        dark = pal.mode == "dark"
        selected = (style is self._style_val)
        tw, th = 140, 96
        cv.configure(bg=pal.surface)
        cv.delete("all")
        fill = (
            blend_colors(pal.surface, pal.primary, 0.16 if dark else 0.10)
            if selected
            else (blend_colors(pal.surface, pal.fg if dark else pal.primary, 0.05) if hovered else pal.surface_alt)
        )
        border = pal.primary if selected else (pal.border_strong if hovered else pal.border)
        card_img = create_rounded_rect_image(
            tw, th, pal.radius_md, fill_hex=fill, border_hex=border, border_width=2 if selected else 1, bg_hex=pal.surface
        )
        self._style_photos.append(card_img)
        cv.create_image(0, 0, image=card_img, anchor="nw")
        cv.create_image(tw // 2, 6, image=self._style_thumbs[style], anchor="n")
        cv.create_text(
            tw // 2,
            th - 12,
            text=style.title,
            fill=pal.primary if selected else pal.fg,
            font=self._tile_font,
            anchor="center",
        )

    def _refresh_style_thumbs(self) -> None:
        self._style_photos.clear()
        for st in CountdownStyle:
            self._style_thumbs[st] = self._make_style_thumb(st)
            self._draw_style_tile(st, hovered=False)

    def _select_style(self, style: CountdownStyle) -> None:
        self._style_val = style
        for st in CountdownStyle:
            self._draw_style_tile(st, hovered=False)
        self._rebuild_preview()

    def _select_theme(self, theme: CountdownTheme) -> None:
        self._theme_val = theme
        for th, btn in self._theme_btns.items():
            sel = th is self._theme_val
            btn.configure_button(
                bootstyle="primary-pill" if sel else "primary-subtle",
                icon="check" if sel else "palette",
            )
        self._refresh_style_thumbs()
        self._rebuild_preview()

    def _on_bg_selected(self, label: str) -> None:
        self._bg_val = next((key for lbl, key in _BACKDROP_OPTIONS if lbl == label), "theme")
        self._refresh_style_thumbs()
        self._rebuild_preview()

    def _on_fade_selected(self, label: str) -> None:
        self._fade_dur_val = next((val for lbl, val in _FADE_CHOICES if lbl == label), 1.5)
        self._update_summary()

    def _toggle_preview_play(self) -> None:
        self._preview_playing = not self._preview_playing
        self._prev_toggle_btn.configure_button(
            text="Pause" if self._preview_playing else "Preview",
            icon="pause" if self._preview_playing else "play",
        )
        if self._preview_playing:
            self._anim_t0 = time.monotonic()
            self._schedule_tick()
        else:
            self._stop_anim()

    def _stop_anim(self) -> None:
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except tk.TclError:
                pass
            self._anim_job = None

    def _update_summary(self) -> None:
        spec = self._current_spec()
        end_txt = f"Fades to black ({spec.fade_duration:.1f}s)" if spec.fade_to_black else "Holds at 00:00"
        self._summary_lbl.configure(text=f"{spec.formatted_duration()}  ·  {spec.style.title}  ·  {end_txt}")

    def _display_preview_frame(self, im_rgb: Image.Image) -> None:
        if not self._prev_lbl.winfo_exists():
            return
        out = self._prev_bg.copy()
        out.paste(im_rgb.convert("RGBA"), (0, 0), self._prev_mask)
        out.alpha_composite(self._prev_border)
        self._preview_photo = ImageTk.PhotoImage(out)
        self._prev_lbl.configure(image=self._preview_photo)

    def _rebuild_preview(self) -> None:
        if not self.winfo_exists():
            return
        self._stop_anim()
        spec = self._current_spec()
        self._renderer = CountdownRenderer(spec, size=(self._pw, self._ph))
        self._style_desc_lbl.configure(text=f"{spec.style.title} — {spec.style.subtitle}")
        self._update_summary()
        self._anim_t0 = time.monotonic()
        self._display_preview_frame(self._renderer.render_image(spec.duration_seconds))
        if self._preview_playing:
            self._schedule_tick()

    def _schedule_tick(self) -> None:
        self._stop_anim()
        if not self.winfo_exists() or not self._preview_playing or self._renderer is None:
            return
        self._anim_job = self.after(50, self._tick_preview)

    def _tick_preview(self) -> None:
        self._anim_job = None
        if not self.winfo_exists() or not self._preview_playing or self._renderer is None:
            return
        dur = self._renderer.spec.duration_seconds
        elapsed = (time.monotonic() - self._anim_t0) % max(1.0, dur)
        self._display_preview_frame(self._renderer.render_image(max(0.0, dur - elapsed)))
        self._anim_job = self.after(50, self._tick_preview)

    def _commit(self) -> None:
        spec = self._current_spec()
        self._stop_anim()
        # Preserve custom cue name only if user didn't change duration/title during edit, otherwise auto-format
        self._on_save(spec, None)
        self.destroy()

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        self._stop_anim()
