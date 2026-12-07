"""SettingsWindow — Windows 11 Fluent Settings dialog using ModernTtk Sidebar + Cards."""

from __future__ import annotations

import math
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from pathlib import Path
from tkinter import colorchooser, filedialog
from typing import Callable

import modernttk as mtk
import numpy as np
from modernttk.utils import blend_colors, create_rounded_rect_image, hex_to_rgb
from PIL import Image, ImageDraw, ImageTk

from .. import __version__
from ..core.compositor import render_pointer_overlay
from ..core.driver_installer import (
    VBCABLE_PAGE_URL,
    VOICEMEETER_PAGE_URL,
    InstallResult,
    install_unity_capture,
    install_vb_cable,
    install_voicemeeter,
    uninstall_unity_capture,
    unity_capture_uninstall_script,
)
from ..core.idle_manager import IdleMode
from ..core.media_manager import NO_MAIN_CAMERA, MediaManager, PreviewAfterCut
from ..core.recording_manager import RecordingKind, RecordingManager, RecordingSound
from ..core.screen_capture import ClickRipple
from ..core.settings_store import assets_root, reveal_in_explorer
from ..core.sync_test_clip import generate_sync_test_clip
from ..core.updater import GITHUB_RELEASES_PAGE
from ..core.virtual_camera import VirtualCameraManager
from ..core.welcome_cue import (
    WELCOME_BACKGROUNDS,
    WelcomeAnimator,
    WelcomeConfig,
    load_welcome_config,
    render_background_thumbnail,
    render_welcome_image,
    save_welcome_config,
)
from ..jw.models import JWNotice
from ..jw.verse_image import VerseTheme, VerseTypeface
from ..jw.year_text import fetch_year_text, render_year_text
from ..models.appearance import AppearanceMode
from ..models.media_item import EndAction, EndSpec, MediaItem, MediaType
from ..models.pointer_style import CursorMode, IdleHide, PointerShape, PointerSize, PointerTint
from ..models.scaling import ScalingMode
from .app_icon import load_app_icon_photo
from .markdown_view import MarkdownView
from .theme import apply_windows_titlebar, install_smooth_resize, palette
from .widgets import Divider, safe_after


class SettingsWindow(tk.Toplevel):
    """9-page Fluent Settings window with left ModernTtk Sidebar rail and scrollable Cards."""

    PAGES = (
        ("General", "settings"),
        ("Playback", "sliders_vertical"),
        ("Audio", "audio_waveform"),
        ("Camera & Microphone", "webcam"),
        ("Screens", "monitor"),
        ("Recording", "record_disc"),
        ("Storage", "hard_drive"),
        ("Manual", "book_text"),
        ("About", "info"),
    )

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        recorder: RecordingManager,
        vcam: VirtualCameraManager,
        on_appearance_changed: Callable[[AppearanceMode], None],
        on_jw_mode_changed: Callable[[bool], None],
        on_drivers_changed: Callable[[], None] | None = None,
        on_check_updates: Callable[[], None] | None = None,
        initial_tab: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.media = media
        self.recorder = recorder
        self.vcam = vcam
        self._on_appearance = on_appearance_changed
        self._on_jw_mode = on_jw_mode_changed
        self._on_drivers_changed = on_drivers_changed
        self._on_check_updates = on_check_updates

        self.title("Settings — SignalWin")
        self.geometry("960x660")
        self.minsize(840, 560)
        self.transient(parent)
        self.configure(bg=palette().bg)
        apply_windows_titlebar(self)

        self._year_preview_photo: ImageTk.PhotoImage | None = None
        self._welcome_preview_photo: ImageTk.PhotoImage | None = None
        self._welcome_tile_photos: list[ImageTk.PhotoImage] = []
        self._welcome_debounce_job: str | None = None
        self._welcome_anim_job: str | None = None
        self._welcome_animator: WelcomeAnimator | None = None
        self._pointer_preview_photo: ImageTk.PhotoImage | None = None
        self._pointer_anim_job: str | None = None
        self._welcome_busy: bool = False
        self._welcome_status: str = ""
        self._icon_photo: ImageTk.PhotoImage | None = None
        self._about_icon_lbl: tk.Label | None = None
        self._driver_busy: bool = False
        self._selecting_tab: bool = False
        self._vcam_install_status: str = ""
        self._vmic_install_status: str = ""
        self._current_page = initial_tab or self.media.settings.get_str("settings.page", "General")
        if self._current_page not in [n for n, _ in self.PAGES]:
            self._current_page = "General"

        # Left ModernTtk Sidebar rail
        self.sidebar = mtk.Sidebar(
            self,
            title="Settings",
            expanded_width=256,
            collapsed_width=58,
            bootstyle="primary",
            surface_role="surface",
            on_select=self.select_tab,
        )
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.add_section("PREFERENCES")
        for name, ico in self.PAGES[:7]:
            self.sidebar.add_item(name, name, icon=ico)
        self.sidebar.add_section("HELP")
        for name, ico in self.PAGES[7:]:
            self.sidebar.add_item(name, name, icon=ico)

        Divider(self, orient="vertical").pack(side="left", fill="y")

        # Right content viewport
        self.content_scroll = mtk.ScrollableFrame(self, surface_role="bg", padding=18)
        self.content_scroll.pack(side="left", fill="both", expand=True)

        self._unsub = mtk.ThemeManager.instance().subscribe(self._on_theme_change)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.bind("<Escape>", lambda _e: self.destroy())
        install_smooth_resize(self)

        self.select_tab(self._current_page)

    def _on_theme_change(self, p: mtk.ThemePalette) -> None:
        try:
            self.configure(bg=p.bg)
            apply_windows_titlebar(self, p.mode == "dark")
            if self._about_icon_lbl is not None and self._about_icon_lbl.winfo_exists():
                self._about_icon_lbl.configure(bg=p.surface)
        except tk.TclError:
            pass

    def _stop_welcome_preview_anim(self) -> None:
        if self._welcome_anim_job is not None:
            try:
                self.after_cancel(self._welcome_anim_job)
            except tk.TclError:
                pass
            self._welcome_anim_job = None
        self._welcome_animator = None

    def _stop_pointer_preview_anim(self) -> None:
        if self._pointer_anim_job is not None:
            try:
                self.after_cancel(self._pointer_anim_job)
            except tk.TclError:
                pass
            self._pointer_anim_job = None

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        self._stop_welcome_preview_anim()
        self._stop_pointer_preview_anim()
        if self._welcome_debounce_job is not None:
            try:
                self.after_cancel(self._welcome_debounce_job)
            except tk.TclError:
                pass
            self._welcome_debounce_job = None
        if self._unsub:
            self._unsub()
            self._unsub = None

    def _defer_select_tab(self, name: str) -> None:
        safe_after(self, lambda n=name: self.select_tab(n))

    def select_tab(self, name: str) -> None:
        if self._selecting_tab:
            return
        self._selecting_tab = True
        try:
            self._stop_welcome_preview_anim()
            self._stop_pointer_preview_anim()
            self._current_page = name
            self.media.settings.set("settings.page", name)
            try:
                self.sidebar.select(name)
            except Exception:
                pass
            for c in self.content_scroll.body.winfo_children():
                c.destroy()

            builders = {
                "General": self._build_general,
                "Playback": self._build_playback,
                "Audio": self._build_audio,
                "Camera & Microphone": self._build_camera_mic,
                "Screens": self._build_screens,
                "Recording": self._build_recording,
                "Storage": self._build_storage,
                "Manual": self._build_manual,
                "About": self._build_about,
            }
            builder = builders.get(name, self._build_general)
            builder(self.content_scroll.body)
        finally:
            self._selecting_tab = False

    # 1. GENERAL
    def _build_general(self, p: tk.Misc) -> None:
        mtk.Label(p, text="General", bold=True, font_size_delta=5, surface_role="bg").pack(anchor="w", pady=(0, 12))

        # --- Congregation & Welcome Cue Tile Card ---
        wcfg = load_welcome_config(self.media.settings)
        wel_card = mtk.Card(
            p,
            title="Congregation & Welcome Tile",
            subtitle="Set your congregation name and choose a dreamlike static or animated background for the Welcome cue.",
            padding=16,
        )
        wel_card.pack(fill="x", pady=(0, 12))

        cong_row = mtk.Frame(wel_card.body, surface_role="surface")
        cong_row.pack(fill="x", pady=(0, 10))
        mtk.Label(cong_row, text="Congregation", width=13, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
        cong_ent = mtk.Entry(cong_row, placeholder="e.g. Oakridge Congregation", width=340, height=34)
        if wcfg.congregation:
            cong_ent.set(wcfg.congregation)
        cong_ent.pack(side="left", padx=(0, 10))

        mode_badge = mtk.Badge(
            cong_row,
            text="Animated loop" if wcfg.animated else "Static image",
            bootstyle="primary-subtle",
        )
        mode_badge.pack(side="left")

        # Live 16:9 Welcome tile preview + controls row
        prev_row = mtk.Frame(wel_card.body, surface_role="surface")
        prev_row.pack(fill="x", pady=(0, 12))

        prev_lbl = tk.Label(prev_row, bg=palette().surface, bd=0)
        prev_lbl.pack(side="left", padx=(0, 16))

        right_ctrl = mtk.Frame(prev_row, surface_role="surface")
        right_ctrl.pack(side="left", fill="both", expand=True)

        bg_desc_lbl = mtk.Label(
            right_ctrl,
            text=f"{wcfg.normalized_bg().title} — {wcfg.normalized_bg().subtitle}",
            muted=True,
            surface_role="surface",
            font_size_delta=-1,
            wraplength=280,
            justify="left",
            anchor="w",
        )
        bg_desc_lbl.pack(anchor="w", pady=(2, 10))

        anim_var = tk.BooleanVar(value=wcfg.animated)
        anim_cb = mtk.Checkbox(
            right_ctrl,
            text="Animated background",
            variable=anim_var,
            bootstyle="primary",
        )
        anim_cb.pack(anchor="w", pady=(0, 10))

        status_lbl = mtk.Label(
            right_ctrl,
            text=self._welcome_status,
            muted=True,
            surface_role="surface",
            font_size_delta=-1,
            wraplength=280,
            justify="left",
            anchor="w",
        )

        apply_btn = mtk.Button(
            right_ctrl,
            text="Update Welcome Cue" if self.media.has_welcome_cue() else "Add Welcome Cue",
            icon="plus",
            bootstyle="primary-pill",
            height=30,
            padx=14,
            state="disabled" if self._welcome_busy else "normal",
        )
        apply_btn.pack(anchor="w")
        status_lbl.pack(anchor="w", pady=(6, 0))

        # Precompute crisp antialiased rounded-frame mask & border for 304x171 live preview
        pw, ph_px = 304, 171
        sc = 2
        big_mask = Image.new("L", (pw * sc, ph_px * sc), 0)
        ImageDraw.Draw(big_mask).rounded_rectangle(
            [0, 0, pw * sc - 1, ph_px * sc - 1], radius=18, fill=255
        )
        prev_mask = big_mask.resize((pw, ph_px), Image.Resampling.LANCZOS)

        def _make_border_overlay() -> tuple[Image.Image, Image.Image]:
            pal = palette()
            bg_img = Image.new("RGBA", (pw, ph_px), (*hex_to_rgb(pal.surface), 255))
            bdr_big = Image.new("RGBA", (pw * sc, ph_px * sc), (0, 0, 0, 0))
            ImageDraw.Draw(bdr_big).rounded_rectangle(
                [1, 1, pw * sc - 2, ph_px * sc - 2],
                radius=18,
                outline=(*hex_to_rgb(pal.border_strong), 220),
                width=2,
            )
            return bg_img, bdr_big.resize((pw, ph_px), Image.Resampling.LANCZOS)

        prev_bg_base, prev_border_ov = _make_border_overlay()
        anim_t0 = [time.monotonic()]

        def _display_preview_frame(im_rgb: Image.Image) -> None:
            if not prev_lbl.winfo_exists():
                return
            out = prev_bg_base.copy()
            out.paste(im_rgb.convert("RGBA"), (0, 0), prev_mask)
            out.alpha_composite(prev_border_ov)
            self._welcome_preview_photo = ImageTk.PhotoImage(out)
            prev_lbl.configure(image=self._welcome_preview_photo)

        def _tick_preview_anim() -> None:
            self._welcome_anim_job = None
            if not prev_lbl.winfo_exists() or not wcfg.animated or self._welcome_animator is None:
                return
            elapsed = (time.monotonic() - anim_t0[0]) % 6.0
            phase = (2.0 * math.pi * elapsed) / 6.0
            _display_preview_frame(self._welcome_animator.frame_image(phase))
            self._welcome_anim_job = self.after(60, _tick_preview_anim)

        def _render_live_preview() -> None:
            if not prev_lbl.winfo_exists():
                return
            self._stop_welcome_preview_anim()
            bg_info = wcfg.normalized_bg()
            bg_desc_lbl.configure(text=f"{bg_info.title} — {bg_info.subtitle}")
            mode_badge.set_text("Animated loop" if wcfg.animated else "Static image", bootstyle="primary-subtle")
            if wcfg.animated:
                self._welcome_animator = WelcomeAnimator(wcfg, (pw, ph_px))
                anim_t0[0] = time.monotonic()
                _display_preview_frame(self._welcome_animator.frame_image(0.0))
                self._welcome_anim_job = self.after(60, _tick_preview_anim)
            else:
                _display_preview_frame(render_welcome_image(wcfg, size=(pw, ph_px)))

        def _commit_welcome(insert_if_missing: bool) -> None:
            wcfg.congregation = cong_ent.get().strip()
            wcfg.animated = bool(anim_var.get())
            save_welcome_config(self.media.settings, wcfg)
            _render_live_preview()

            if not insert_if_missing and not self.media.has_welcome_cue():
                if status_lbl.winfo_exists():
                    status_lbl.configure(text="Saved. Click “Add Welcome Cue” to add it to your list.")
                return

            self._welcome_busy = True
            if apply_btn.winfo_exists():
                apply_btn.configure_button(state="disabled")
            if status_lbl.winfo_exists():
                status_lbl.configure(
                    text="Rendering animated loop…" if wcfg.animated else "Updating Welcome cue…"
                )

            def _on_prog(frac: float) -> None:
                pct = int(round(frac * 100))
                safe_after(
                    self,
                    lambda p_val=pct: status_lbl.configure(text=f"Rendering animated loop… {p_val}%")
                    if status_lbl.winfo_exists()
                    else None,
                )

            def _on_done(cue, err: str | None) -> None:
                def _ui() -> None:
                    self._welcome_busy = False
                    if err:
                        self._welcome_status = f"Error: {err}"
                    else:
                        kind_str = "animated loop" if wcfg.animated else "static tile"
                        self._welcome_status = f"Welcome cue ready ({wcfg.normalized_bg().title}, {kind_str})."
                    if status_lbl.winfo_exists():
                        status_lbl.configure(text=self._welcome_status)
                    if apply_btn.winfo_exists():
                        apply_btn.configure_button(
                            text="Update Welcome Cue" if self.media.has_welcome_cue() else "Add Welcome Cue",
                            state="normal",
                        )
                    if insert_if_missing and self.winfo_exists() and not err:
                        mtk.Toast.show(
                            self,
                            "Welcome Cue Ready",
                            f"“{cue.name}” ({wcfg.normalized_bg().title}) is in your cue list." if cue else self._welcome_status,
                            bootstyle="primary",
                        )

                safe_after(self, _ui)

            self.media.apply_welcome_config_async(
                WelcomeConfig(congregation=wcfg.congregation, background=wcfg.background, animated=wcfg.animated),
                insert_if_missing=insert_if_missing,
                on_progress=_on_prog,
                on_done=_on_done,
            )

        def _on_cong_typed(_e: tk.Event | None = None) -> None:
            wcfg.congregation = cong_ent.get().strip()
            save_welcome_config(self.media.settings, wcfg)
            _render_live_preview()
            if self._welcome_debounce_job is not None:
                try:
                    self.after_cancel(self._welcome_debounce_job)
                except tk.TclError:
                    pass
            if self.media.has_welcome_cue():
                self._welcome_debounce_job = self.after(650, lambda: _commit_welcome(insert_if_missing=False))

        cong_ent.entry.bind("<KeyRelease>", _on_cong_typed, add="+")
        cong_ent.entry.bind("<FocusOut>", lambda _e: _commit_welcome(insert_if_missing=False), add="+")
        cong_ent.entry.bind("<Return>", lambda _e: _commit_welcome(insert_if_missing=False), add="+")
        anim_cb.configure(command=lambda: _commit_welcome(insert_if_missing=False))
        apply_btn.configure_button(command=lambda: _commit_welcome(insert_if_missing=True))

        # --- 5 Dreamlike Background Tiles Chooser ---
        mtk.Label(
            wel_card.body,
            text="Choose a dreamlike background",
            bold=True,
            anchor="w",
            surface_role="surface",
            font_size_delta=-1,
        ).pack(anchor="w", pady=(0, 6))

        tiles_row = mtk.Frame(wel_card.body, surface_role="surface")
        tiles_row.pack(fill="x")
        self._welcome_tile_photos.clear()
        tile_canvases: dict[str, tk.Canvas] = {}
        tile_font = tkfont.Font(family="Segoe UI Semibold", size=8)

        def _draw_bg_tile(cv: tk.Canvas, key: str, title: str, photo: ImageTk.PhotoImage, selected: bool, hovered: bool = False) -> None:
            pal = palette()
            dark = pal.mode == "dark"
            tw, th = 114, 92
            cv.configure(bg=pal.surface)
            cv.delete("all")
            fill = blend_colors(pal.surface, pal.primary, 0.16 if dark else 0.10) if selected else (
                blend_colors(pal.surface, pal.fg if dark else pal.primary, 0.05) if hovered else pal.surface_alt
            )
            border = pal.primary if selected else (pal.border_strong if hovered else pal.border)
            card_img = create_rounded_rect_image(
                tw, th, pal.radius_md, fill_hex=fill, border_hex=border, border_width=2 if selected else 1, bg_hex=pal.surface
            )
            self._welcome_tile_photos.append(card_img)
            cv.create_image(0, 0, image=card_img, anchor="nw")
            cv.create_image(tw // 2, 6, image=photo, anchor="n")
            cv.create_text(
                tw // 2,
                th - 13,
                text=title,
                fill=pal.primary if selected else pal.fg,
                font=tile_font,
                anchor="center",
            )

        tile_thumbs: dict[str, ImageTk.PhotoImage] = {}

        def _select_bg(bg_key: str) -> None:
            wcfg.background = bg_key
            for bg_item in WELCOME_BACKGROUNDS:
                _draw_bg_tile(
                    tile_canvases[bg_item.key],
                    bg_item.key,
                    bg_item.title,
                    tile_thumbs[bg_item.key],
                    selected=(bg_item.key == wcfg.background),
                )
            _commit_welcome(insert_if_missing=False)

        for idx, bg_item in enumerate(WELCOME_BACKGROUNDS):
            tiles_row.columnconfigure(idx, weight=1, uniform="welbg")
            # Pre-round 102x58 16:9 thumbnail
            raw_t = render_background_thumbnail(bg_item.key, size=(204, 116)).convert("RGBA")
            m = Image.new("L", raw_t.size, 0)
            ImageDraw.Draw(m).rounded_rectangle([0, 0, 203, 115], radius=14, fill=255)
            clipped = Image.new("RGBA", raw_t.size, (0, 0, 0, 0))
            clipped.paste(raw_t, (0, 0), m)
            ph = ImageTk.PhotoImage(clipped.resize((102, 58), Image.Resampling.LANCZOS))
            self._welcome_tile_photos.append(ph)
            tile_thumbs[bg_item.key] = ph

            cv = tk.Canvas(
                tiles_row,
                width=114,
                height=92,
                bd=0,
                highlightthickness=0,
                bg=palette().surface,
                cursor="hand2",
            )
            cv.grid(row=0, column=idx, padx=3)
            tile_canvases[bg_item.key] = cv
            _draw_bg_tile(cv, bg_item.key, bg_item.title, ph, selected=(bg_item.key == wcfg.background))
            cv.bind("<Button-1>", lambda _e, k=bg_item.key: _select_bg(k))
            cv.bind(
                "<Enter>",
                lambda _e, c=cv, b=bg_item, p_img=ph: _draw_bg_tile(c, b.key, b.title, p_img, selected=(b.key == wcfg.background), hovered=True),
            )
            cv.bind(
                "<Leave>",
                lambda _e, c=cv, b=bg_item, p_img=ph: _draw_bg_tile(c, b.key, b.title, p_img, selected=(b.key == wcfg.background), hovered=False),
            )

        _render_live_preview()

        app_card = mtk.Card(p, title="Appearance", subtitle="Choose Light, Dark, or match your Windows theme.", padding=16)
        app_card.pack(fill="x", pady=(0, 12))
        cur_app = AppearanceMode.from_stored(self.media.settings.get("appearance.mode"))
        mtk.SegmentedButton(
            app_card.body,
            values=tuple(m.value for m in AppearanceMode),
            default=cur_app.value,
            pill=True,
            height=34,
            command=lambda v: self._set_appearance(AppearanceMode.from_stored(v)),
        ).pack(anchor="w")

        jw_card = mtk.Card(
            p,
            title="JW Mode",
            subtitle="Adds jw.org songs, videos, Study Bible, Bible audio readings, verse pictures, JWPUB & playlists.",
            padding=16,
        )
        jw_card.pack(fill="x")

        sw_jw = mtk.Switch(jw_card.body, text="Enable JW Mode", bootstyle="primary")
        sw_jw.set(self.media.settings.get_bool("jw.mode", False))

        def _toggle_jw() -> None:
            turning_on = bool(sw_jw.get())
            seen = self.media.settings.get_bool("jw.notice.seen", False)
            if JWNotice.needs_confirmation(turning_on, seen):
                dlg = mtk.Dialog(
                    self,
                    title="Before you turn on JW Mode",
                    message=JWNotice.TEXT,
                    confirm_text="Turn On JW Mode",
                    cancel_text="Cancel",
                    bootstyle="primary",
                )
                self.wait_window(dlg)
                if not dlg.result:
                    sw_jw.set(False)
                    return
                self.media.settings.set("jw.notice.seen", True)
            self.media.settings.set("jw.mode", turning_on)
            self._on_jw_mode(turning_on)

        sw_jw._command = _toggle_jw
        sw_jw.pack(anchor="w", pady=(0, 10))
        mtk.Label(
            jw_card.body,
            text=JWNotice.TEXT,
            muted=True,
            surface_role="surface",
            font_size_delta=-1,
            wraplength=600,
            justify="left",
            anchor="w",
        ).pack(anchor="w")
        mtk.Button(
            jw_card.body,
            text="jw.org Terms of Use",
            icon="external_link",
            bootstyle="primary-link",
            height=28,
            command=lambda: webbrowser.open(JWNotice.TERMS_URL),
        ).pack(anchor="w", pady=(8, 0))

    def _set_appearance(self, mode: AppearanceMode) -> None:
        self.media.settings.set("appearance.mode", mode.value)
        self._on_appearance(mode)

    # 2. PLAYBACK
    def _build_playback(self, p: tk.Misc) -> None:
        mtk.Label(p, text="Playback", bold=True, font_size_delta=5, surface_role="bg").pack(anchor="w", pady=(0, 12))

        ac_card = mtk.Card(p, title="After a cut, Preview shows", padding=16)
        ac_card.pack(fill="x", pady=(0, 12))
        det_lbl = mtk.Label(
            ac_card.body,
            text=self.media.after_cut.detail,
            muted=True,
            surface_role="surface",
            font_size_delta=-1,
            wraplength=600,
            justify="left",
            anchor="w",
        )

        def _set_ac(title: str) -> None:
            for opt in PreviewAfterCut:
                if opt.title == title:
                    self.media.set_after_cut(opt)
                    det_lbl.configure(text=opt.detail)
                    break

        mtk.SegmentedButton(
            ac_card.body,
            values=tuple(o.title for o in PreviewAfterCut),
            default=self.media.after_cut.title,
            pill=True,
            height=32,
            command=_set_ac,
        ).pack(anchor="w", pady=(0, 8))
        det_lbl.pack(anchor="w")

        vid_card = mtk.Card(p, title="Video Start Behavior", padding=16)
        vid_card.pack(fill="x", pady=(0, 12))
        sw_paf = mtk.Switch(vid_card.body, text="Videos start playing after a fade finishes", bootstyle="primary")
        sw_paf.set(self.media.play_after_fade)
        sw_paf._command = lambda: self.media.set_play_after_fade(bool(sw_paf.get()))
        sw_paf.pack(anchor="w", pady=4)

        sw_asb = mtk.Switch(vid_card.body, text="Skip the black opening of every video automatically", bootstyle="primary")
        sw_asb.set(self.media.auto_skip_black)
        sw_asb._command = lambda: self.media.set_auto_skip_black(bool(sw_asb.get()))
        sw_asb.pack(anchor="w", pady=4)

        ptr_card = mtk.Card(p, title="Screen Cues: Pointer Highlight", padding=16)
        ptr_card.pack(fill="x", pady=(0, 12))
        pstyle = self.media.settings.load_pointer_style()

        ptr_split = mtk.Frame(ptr_card.body, surface_role="surface")
        ptr_split.pack(fill="x")

        ptr_controls = mtk.Frame(ptr_split, surface_role="surface")
        ptr_controls.pack(side="left", fill="both", expand=True)

        # Live interactive preview on the right — powered by the exact compositor renderer
        pw, ph = 248, 150
        ptr_prev_col = mtk.Frame(ptr_split, surface_role="surface")
        ptr_prev_col.pack(side="right", anchor="n", padx=(16, 0))
        mtk.Label(
            ptr_prev_col,
            text="Live Preview",
            bold=True,
            muted=True,
            font_size_delta=-1,
            surface_role="surface",
        ).pack(anchor="w", pady=(0, 4))

        # Build a crisp mock presentation slide backdrop so Halo, Ring, and Spotlight pop clearly
        mock_im = Image.new("RGB", (pw, ph), (26, 33, 46))
        md = ImageDraw.Draw(mock_im)
        # Mock browser/app top bar
        md.rectangle([0, 0, pw, 22], fill=(38, 48, 66))
        for dot_i, dot_c in enumerate(((232, 95, 92), (242, 189, 75), (92, 198, 118))):
            dx = 10 + dot_i * 11
            md.ellipse([dx - 3, 8, dx + 3, 14], fill=dot_c)
        md.rounded_rectangle([46, 5, pw - 14, 17], radius=4, fill=(24, 30, 42))
        # Mock slide content cards
        md.rounded_rectangle([12, 32, pw - 12, 74], radius=7, fill=(43, 56, 78))
        md.rounded_rectangle([22, 42, 134, 50], radius=3, fill=(130, 188, 245))
        md.rounded_rectangle([22, 56, 208, 63], radius=3, fill=(176, 188, 208))
        md.rounded_rectangle([12, 84, 122, ph - 12], radius=7, fill=(38, 64, 72))
        md.rounded_rectangle([22, 95, 92, 102], radius=3, fill=(118, 214, 176))
        md.rounded_rectangle([22, 110, 108, 116], radius=3, fill=(154, 174, 184))
        md.rounded_rectangle([22, 122, 86, 128], radius=3, fill=(154, 174, 184))
        md.rounded_rectangle([130, 84, pw - 12, ph - 12], radius=7, fill=(66, 50, 82))
        md.rounded_rectangle([140, 95, 214, 102], radius=3, fill=(214, 162, 245))
        md.rounded_rectangle([140, 110, 224, 116], radius=3, fill=(180, 168, 196))
        md.rounded_rectangle([140, 122, 196, 128], radius=3, fill=(180, 168, 196))
        mock_rgb = np.asarray(mock_im, dtype=np.uint8)

        prev_border_col = palette().border
        ptr_cv = tk.Canvas(
            ptr_prev_col,
            width=pw,
            height=ph,
            bg="#1A212E",
            highlightthickness=1,
            highlightbackground=prev_border_col,
            cursor="none",
        )
        ptr_cv.pack()
        ptr_img_item = ptr_cv.create_image(0, 0, anchor="nw")
        mtk.Label(
            ptr_prev_col,
            text="Move & click to test (left / right)",
            muted=True,
            font_size_delta=-2,
            surface_role="surface",
        ).pack(anchor="w", pady=(4, 0))

        prev_state: dict[str, object] = {
            "pos": (0.46, 0.48),
            "last_move": time.monotonic(),
            "ripples": [],
        }

        def _render_ptr_preview() -> None:
            if not ptr_cv.winfo_exists():
                self._stop_pointer_preview_anim()
                return
            now = time.monotonic()
            rips: list[ClickRipple] = [r for r in prev_state["ripples"] if now - r.started_at < 0.65]  # type: ignore[union-attr]
            prev_state["ripples"] = rips
            frame = render_pointer_overlay(
                mock_rgb,
                aspect=pw / float(ph),
                scaling=ScalingMode.STRETCH,
                style=pstyle,
                pointer_on=True,
                position=prev_state["pos"],  # type: ignore[arg-type]
                last_move_at=float(prev_state["last_move"]),  # type: ignore[arg-type]
                ripples=rips,
                now=now,
            )
            self._pointer_preview_photo = ImageTk.PhotoImage(Image.fromarray(frame))
            ptr_cv.itemconfigure(ptr_img_item, image=self._pointer_preview_photo)

        def _tick_ptr_preview() -> None:
            self._pointer_anim_job = None
            if not ptr_cv.winfo_exists():
                return
            _render_ptr_preview()
            now = time.monotonic()
            rips: list[ClickRipple] = prev_state["ripples"]  # type: ignore[assignment]
            need_idle_tick = pstyle.idle.seconds > 0 and (now - float(prev_state["last_move"])) < (pstyle.idle.seconds + 0.7)  # type: ignore[arg-type]
            if rips or need_idle_tick:
                self._pointer_anim_job = self.after(33, _tick_ptr_preview)

        def _ensure_ptr_anim() -> None:
            _render_ptr_preview()
            if self._pointer_anim_job is None and ptr_cv.winfo_exists():
                self._pointer_anim_job = self.after(33, _tick_ptr_preview)

        def _on_prev_motion(e: tk.Event) -> None:
            nx = max(0.0, min(1.0, e.x / float(pw)))
            ny = max(0.0, min(1.0, e.y / float(ph)))
            prev_state["pos"] = (nx, ny)
            prev_state["last_move"] = time.monotonic()
            _ensure_ptr_anim()

        def _on_prev_click(e: tk.Event, right: bool) -> None:
            nx = max(0.0, min(1.0, e.x / float(pw)))
            ny = max(0.0, min(1.0, e.y / float(ph)))
            now = time.monotonic()
            prev_state["pos"] = (nx, ny)
            prev_state["last_move"] = now
            if pstyle.clicks:
                prev_state["ripples"].append(ClickRipple(nx, ny, right, now))  # type: ignore[union-attr]
            _ensure_ptr_anim()

        ptr_cv.bind("<Motion>", _on_prev_motion)
        ptr_cv.bind("<Button-1>", lambda e: _on_prev_click(e, False))
        ptr_cv.bind("<Button-3>", lambda e: _on_prev_click(e, True))

        shape_detail_lbl: mtk.Label | None = None

        def _save_ptr() -> None:
            self.media.settings.save_pointer_style(pstyle)
            prev_state["last_move"] = time.monotonic()
            if shape_detail_lbl is not None and shape_detail_lbl.winfo_exists():
                shape_detail_lbl.configure(text=pstyle.shape.detail)
            _ensure_ptr_anim()

        def _combo_row(label: str, enum_cls, current, setter) -> None:
            r = mtk.Frame(ptr_controls, surface_role="surface")
            r.pack(fill="x", pady=3)
            mtk.Label(r, text=label, width=18, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
            vals = [e.title for e in enum_cls]

            def _sel(v: str) -> None:
                for e in enum_cls:
                    if e.title == v:
                        setter(e)
                        _save_ptr()
                        break

            mtk.Combobox(r, values=vals, default=current.title, width=178, command=_sel).pack(side="left")

        _combo_row("Style", PointerShape, pstyle.shape, lambda v: setattr(pstyle, "shape", v))
        shape_detail_lbl = mtk.Label(
            ptr_controls,
            text=pstyle.shape.detail,
            muted=True,
            font_size_delta=-1,
            wraplength=330,
            justify="left",
            anchor="w",
            surface_role="surface",
        )
        shape_detail_lbl.pack(anchor="w", pady=(0, 4))

        _combo_row("Colour", PointerTint, pstyle.tint, lambda v: setattr(pstyle, "tint", v))
        _combo_row("Size", PointerSize, pstyle.size, lambda v: setattr(pstyle, "size", v))
        _combo_row("Pointer in picture", CursorMode, pstyle.cursor, lambda v: setattr(pstyle, "cursor", v))
        _combo_row("Hide when still", IdleHide, pstyle.idle, lambda v: setattr(pstyle, "idle", v))

        sw_clk = mtk.Switch(
            ptr_controls,
            text="Show click ripples",
            bootstyle="primary",
            command=lambda: (setattr(pstyle, "clicks", bool(sw_clk.get())), _save_ptr()),
        )
        sw_clk.set(pstyle.clicks)
        sw_clk.pack(anchor="w", pady=(6, 0))

        mtk.Label(
            ptr_card.body,
            text=(
                "Larger draws the pointer bigger for the back of the hall; Hidden leaves only the highlight. "
                "Left-click ripples use your highlight colour and right-click ripples are white. "
                "Turn on “Highlight the pointer and show clicks” per Screen cue on its Playback tab."
            ),
            muted=True,
            font_size_delta=-1,
            wraplength=600,
            justify="left",
            anchor="w",
            surface_role="surface",
        ).pack(anchor="w", pady=(10, 0))

        _ensure_ptr_anim()

        def_card = mtk.Card(
            p,
            title="Defaults for New Cues",
            subtitle="Applies to new songs & videos (still images default to Stay on Screen).",
            padding=16,
        )
        def_card.pack(fill="x")
        def_spec = self.media.default_end
        dr = mtk.Frame(def_card.body, surface_role="surface")
        dr.pack(fill="x")
        act_list = list(EndAction)
        act_titles = [a.title(False) for a in act_list]
        mtk.Label(dr, text="When finished:", surface_role="surface").pack(side="left", padx=(0, 8))
        cb_act = mtk.Combobox(dr, values=act_titles, default=def_spec.action.title(False), width=200)
        cb_act.pack(side="left", padx=(0, 12))
        sp_hold = mtk.Spinbox(dr, from_=0, to=600, step=1, value=int(round(def_spec.hold_seconds)), width=105, height=34)
        sp_hold.pack(side="left", padx=(0, 12))
        sw_fade = mtk.Switch(dr, text="Fade", bootstyle="primary")
        sw_fade.set(def_spec.fade)
        sw_fade.pack(side="left")

        def _save_def(*_a: object) -> None:
            t = cb_act.get()
            act = act_list[act_titles.index(t)] if t in act_titles else EndAction.FREEZE
            self.media.set_default_end(EndSpec(action=act, hold_seconds=float(sp_hold.get()), fade=bool(sw_fade.get())))

        cb_act._command = _save_def
        sp_hold._command = _save_def
        sw_fade._command = _save_def

    # 3. AUDIO
    def _build_audio(self, p: tk.Misc) -> None:
        mtk.Label(p, text="Audio & Lip Sync", bold=True, font_size_delta=5, surface_role="bg").pack(anchor="w", pady=(0, 12))

        ls_card = mtk.Card(p, title="Lip Sync (Hall Output Delay)", subtitle="Holds sound back (0–1000 ms) so it aligns with converters/projectors.", padding=16)
        ls_card.pack(fill="x", pady=(0, 12))
        d_hdr = mtk.Frame(ls_card.body, surface_role="surface")
        d_hdr.pack(fill="x", pady=(0, 4))
        mtk.Label(d_hdr, text="Hall delay", muted=True, anchor="w", surface_role="surface", font_size_delta=-1).pack(side="left")
        dlbl = mtk.Label(d_hdr, text=f"{self.media.audio_delay_ms} ms", bold=True, bootstyle="primary", surface_role="surface")
        dlbl.pack(side="right")

        def _set_delay(v: float) -> None:
            ms = max(0, min(1000, int(round(v))))
            dlbl.configure(text=f"{ms} ms")
            self.media.set_audio_delay_ms(ms)

        sl = mtk.Slider(ls_card.body, from_=0, to=1000, value=self.media.audio_delay_ms, show_value=False, command=_set_delay)
        sl.pack(fill="x", pady=(0, 10))

        br = mtk.Frame(ls_card.body, surface_role="surface")
        br.pack(fill="x")
        for delta in (-10, -1, 1, 10):
            mtk.Button(
                br,
                text=f"{abs(delta)}",
                icon="minus" if delta < 0 else "plus",
                bootstyle="primary-outline",
                width=58,
                height=28,
                padx=8,
                command=lambda d=delta: (sl.set(max(0, min(1000, self.media.audio_delay_ms + d))), _set_delay(self.media.audio_delay_ms + d)),
            ).pack(side="left", padx=(0, 4))
        mtk.Button(br, text="Reset", icon="refresh_ccw", bootstyle="primary-ghost", width=72, height=28, padx=10, command=lambda: (sl.set(0), _set_delay(0))).pack(
            side="left", padx=(4, 0)
        )
        mtk.Button(
            br,
            text="Add sync test clip",
            icon="clapperboard",
            bootstyle="primary-subtle",
            height=28,
            command=self._add_sync_test_clip,
        ).pack(side="right")

        vc_card = mtk.Card(p, title="Video Conferencing Audio", subtitle="Choose VB-Cable Input or VoiceMeeter Input so Zoom/Teams/Meet hears your videos and mic.", padding=16)
        vc_card.pack(fill="x", pady=(0, 12))
        out_devs = self.media.routing.outputs
        z = self.media.zoom
        z_names = [d.name for d in out_devs]
        z_uids = [d.uid for d in out_devs]
        opts = ["Choose a virtual audio device…"] + z_names
        cur = z_names[z_uids.index(z.output_uid)] if z.output_uid in z_uids else opts[0]

        def _pick_z(val: str) -> None:
            uid = z_uids[z_names.index(val)] if val in z_names else None
            z.set_output_uid(uid)
            self._defer_select_tab("Audio")

        r1 = mtk.Frame(vc_card.body, surface_role="surface")
        r1.pack(fill="x", pady=(0, 6))
        mtk.Label(r1, text="Sent to", width=11, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
        mtk.Combobox(r1, values=opts, default=cur, width=340, command=_pick_z).pack(side="left", padx=(0, 8))
        mtk.Button(
            r1,
            text="Refresh",
            icon="refresh_ccw",
            bootstyle="primary-subtle",
            height=34,
            padx=10,
            command=lambda: (self.media.routing.refresh(), self._defer_select_tab("Audio")),
        ).pack(side="left")
        mtk.Label(vc_card.body, text=z.status, muted=True, anchor="w", justify="left", surface_role="surface", font_size_delta=-1).pack(
            anchor="w", pady=(2, 8)
        )

        # Quick virtual microphone routing & install bar inside Settings -> Audio
        vcables = self.media.routing.virtual_cable_outputs()
        vr_row = mtk.Frame(vc_card.body, surface_role="surface")
        vr_row.pack(fill="x", pady=(0, 6))
        if vcables:
            best_vc = vcables[0]
            mtk.Badge(vr_row, text=f"Virtual mic ready: {best_vc.name}", bootstyle="success-subtle").pack(side="left", padx=(0, 8))
            if z.output_uid != best_vc.uid:
                mtk.Button(
                    vr_row,
                    text=f"Use {best_vc.name}",
                    icon="check",
                    bootstyle="primary-outline",
                    pill=True,
                    height=26,
                    padx=10,
                    command=lambda uid=best_vc.uid, nm=best_vc.name: (
                        z.set_output_uid(uid),
                        mtk.Toast.show(self, "Virtual Microphone Selected", f"Video call audio routed to {nm}.", bootstyle="success"),
                        self._defer_select_tab("Audio"),
                    ),
                ).pack(side="left")
        else:
            mtk.Button(
                vr_row,
                text="Install VB-Cable (Free)",
                icon="download",
                bootstyle="primary-pill",
                height=28,
                padx=12,
                state="disabled" if self._driver_busy else "normal",
                command=lambda: self._run_driver_install("vmic", "VB-Cable", install_vb_cable, refresh_tab="Audio"),
            ).pack(side="left", padx=(0, 8))
            mtk.Button(
                vr_row,
                text="Install VoiceMeeter (Free)",
                icon="download",
                bootstyle="primary-outline",
                pill=True,
                height=28,
                padx=12,
                state="disabled" if self._driver_busy else "normal",
                command=lambda: self._run_driver_install("vmic", "VoiceMeeter", install_voicemeeter, refresh_tab="Audio"),
            ).pack(side="left")

        if self._vmic_install_status:
            mtk.Label(
                vc_card.body,
                text=self._vmic_install_status,
                bootstyle="info",
                surface_role="surface",
                font_size_delta=-1,
                wraplength=560,
            ).pack(anchor="w", pady=(0, 6))

        mtk.Label(vc_card.body, text="Video conferencing delay (ms)", anchor="w", surface_role="surface").pack(anchor="w", pady=(10, 4))
        mtk.Slider(
            vc_card.body,
            from_=0,
            to=1000,
            value=z.delay_ms,
            show_value=True,
            command=lambda v: z.set_delay_ms(int(round(v))),
        ).pack(fill="x")

        mic_card = mtk.Card(p, title="Microphone Input", padding=16)
        mic_card.pack(fill="x")
        in_devs = self.media.routing.inputs
        m_names = [f"{d.name} ({d.channels} ch)" for d in in_devs]
        m_uids = [d.uid for d in in_devs]
        m_opts = ["Choose an input…"] + m_names
        m_cur = m_names[m_uids.index(self.media.mic.selected_uid)] if self.media.mic.selected_uid in m_uids else m_opts[0]

        def _pick_mic(val: str) -> None:
            uid = m_uids[m_names.index(val)] if val in m_names else None
            self.media.mic.set_selected_uid(uid)
            self._defer_select_tab("Audio")

        mr = mtk.Frame(mic_card.body, surface_role="surface")
        mr.pack(fill="x", pady=4)
        mtk.Label(mr, text="Input", width=11, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
        mtk.Combobox(mr, values=m_opts, default=m_cur, width=360, command=_pick_mic).pack(side="left")

        sel_in = self.media.routing.find_input(self.media.mic.selected_uid)
        if sel_in and sel_in.channels > 1:
            cr = mtk.Frame(mic_card.body, surface_role="surface")
            cr.pack(fill="x", pady=4)
            mtk.Label(cr, text="Channel", width=11, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
            sp_ch = mtk.Spinbox(cr, from_=1, to=sel_in.channels, step=1, value=self.media.mic.channel + 1, width=100, height=32)
            sp_ch.pack(side="left", padx=(0, 12))
            sw_st = mtk.Switch(cr, text="Stereo pair", bootstyle="primary")
            sw_st.set(self.media.mic.stereo)
            sw_st.pack(side="left")
            sp_ch._command = lambda v: self.media.mic.set_channel(int(v) - 1, bool(sw_st.get()))
            sw_st._command = lambda: self.media.mic.set_channel(int(sp_ch.get()) - 1, bool(sw_st.get()))

    def _add_sync_test_clip(self) -> None:
        try:
            clip = generate_sync_test_clip()
            self.media.add_cues([MediaItem(name="Sync Test", path=clip, type=MediaType.VIDEO, on_end=EndAction.LOOP)], apply_defaults=False)
            mtk.Toast.show(self, "Sync Test Added", "Added “Sync Test” to the end of your cue list.", bootstyle="success")
        except Exception as exc:
            mtk.Toast.show(self, "Sync Test Failed", str(exc), bootstyle="danger")

    def _run_driver_install(
        self,
        slot: str,
        label: str,
        installer_fn: Callable[[Callable[[str], None] | None], InstallResult],
        refresh_tab: str = "Camera & Microphone",
    ) -> None:
        if self._driver_busy:
            return
        self._driver_busy = True

        def _set_msg(msg: str) -> None:
            if slot == "vcam":
                self._vcam_install_status = msg
            else:
                self._vmic_install_status = msg
            if self.winfo_exists() and self._current_page == refresh_tab:
                self._defer_select_tab(refresh_tab)

        _set_msg(f"Preparing {label} installer…")

        def _worker() -> None:
            res = installer_fn(on_status=lambda m: safe_after(self, lambda mm=m: _set_msg(mm)))

            def _done() -> None:
                self._driver_busy = False
                if slot == "vmic":
                    self.media.routing.refresh()
                    vcables = self.media.routing.virtual_cable_outputs()
                    if vcables and not self.media.zoom.output_uid:
                        self.media.zoom.set_output_uid(vcables[0].uid)
                elif slot == "vcam" and res.ok and self.vcam.source.value != "Off" and not self.vcam.is_sending:
                    self.vcam.start()
                if self._on_drivers_changed is not None:
                    self._on_drivers_changed()
                _set_msg(res.message)
                if self.winfo_exists():
                    mtk.Toast.show(
                        self,
                        label,
                        res.message,
                        bootstyle="success" if res.ok else "warning",
                    )

            safe_after(self, _done)

        threading.Thread(target=_worker, name=f"signalwin-install-{label}", daemon=True).start()

    # 4. CAMERA & MICROPHONE
    def _build_camera_mic(self, p: tk.Misc) -> None:
        mtk.Label(p, text="Camera & Microphone", bold=True, font_size_delta=5, surface_role="bg").pack(anchor="w", pady=(0, 12))

        # --- Virtual Camera Card (Built-in SignalVue Virtual Camera: Win11 MF + DirectShow) ---
        vc_card = mtk.Card(
            p,
            title="SignalVue Virtual Camera (Media Foundation + DirectShow)",
            subtitle="Bundled driver — send Program or Preview to Zoom, Teams, Meet, and browsers.",
            padding=16,
        )
        vc_card.pack(fill="x", pady=(0, 12))
        ok_vc, msg_vc = VirtualCameraManager.probe_backend()
        top_vc = mtk.Frame(vc_card.body, surface_role="surface")
        top_vc.pack(fill="x", pady=(0, 8))
        mtk.Badge(
            top_vc,
            text=f"Ready: {msg_vc}" if ok_vc else "SignalVue Virtual Camera not installed",
            bootstyle="success-subtle" if ok_vc else "warning-subtle",
        ).pack(side="left")
        mtk.Button(
            top_vc,
            text="Check again",
            icon="refresh_ccw",
            bootstyle="primary-ghost",
            height=26,
            padx=10,
            command=lambda: (
                self._on_drivers_changed() if self._on_drivers_changed else None,
                self._defer_select_tab("Camera & Microphone"),
            ),
        ).pack(side="right")

        btn_vc = mtk.Frame(vc_card.body, surface_role="surface")
        btn_vc.pack(fill="x", pady=(0, 6))
        mtk.Button(
            btn_vc,
            text="Reinstall SignalVue Virtual Camera" if ok_vc else "Install SignalVue Virtual Camera",
            icon="download",
            bootstyle="primary-outline" if ok_vc else "primary-pill",
            pill=True,
            height=32,
            padx=14,
            state="disabled" if self._driver_busy else "normal",
            command=lambda: self._run_driver_install("vcam", "SignalVue Virtual Camera", install_unity_capture),
        ).pack(side="left", padx=(0, 8))

        if ok_vc and unity_capture_uninstall_script() is not None:
            mtk.Button(
                btn_vc,
                text="Uninstall Virtual Camera",
                icon="trash_2",
                bootstyle="danger-ghost",
                height=30,
                padx=10,
                state="disabled" if self._driver_busy else "normal",
                command=lambda: self._run_driver_install("vcam", "SignalVue Virtual Camera", uninstall_unity_capture),
            ).pack(side="left")

        if self._vcam_install_status:
            mtk.Label(
                vc_card.body,
                text=self._vcam_install_status,
                bootstyle="info",
                surface_role="surface",
                font_size_delta=-1,
                wraplength=560,
            ).pack(anchor="w", pady=(6, 0))

        # --- Main Camera Card ---
        mc_card = mtk.Card(p, title="Main Camera", subtitle="Used by “Go to camera”, Camera + media, and the first multiview slot.", padding=16)
        mc_card.pack(fill="x", pady=(0, 12))
        cams = self.media.hub.devices
        opts = ["First camera found", "None (media only)"] + [c.name for c in cams]
        vals: list[str | None] = [None, NO_MAIN_CAMERA] + [c.unique_id for c in cams]
        cur = opts[vals.index(self.media.main_camera_id)] if self.media.main_camera_id in vals else opts[0]
        mr = mtk.Frame(mc_card.body, surface_role="surface")
        mr.pack(fill="x")
        mtk.Combobox(
            mr,
            values=opts,
            default=cur,
            width=320,
            command=lambda v: self.media.set_main_camera(vals[opts.index(v)]),
        ).pack(side="left", padx=(0, 8))
        mtk.Button(
            mr,
            text="Rescan",
            icon="refresh_ccw",
            bootstyle="primary-outline",
            height=34,
            command=lambda: (self.media.hub.refresh_devices(), self._defer_select_tab("Camera & Microphone")),
        ).pack(side="left")

        # --- Virtual Microphone Card (VB-Cable / VoiceMeeter) ---
        vm_card = mtk.Card(
            p,
            title="Windows Virtual Microphone (VB-Cable / VoiceMeeter)",
            subtitle="Route Program audio + microphone into Zoom, Teams, or Meet using VB-Cable or VoiceMeeter.",
            padding=16,
        )
        vm_card.pack(fill="x")
        vcables = self.media.routing.virtual_cable_outputs()
        top_vm = mtk.Frame(vm_card.body, surface_role="surface")
        top_vm.pack(fill="x", pady=(0, 8))
        if vcables:
            extra = f" (+{len(vcables) - 1} more)" if len(vcables) > 1 else ""
            mtk.Badge(top_vm, text=f"Detected: {vcables[0].name}{extra}", bootstyle="success-subtle").pack(side="left")
        else:
            mtk.Badge(top_vm, text="No virtual audio cable detected", bootstyle="warning-subtle").pack(side="left")
        mtk.Button(
            top_vm,
            text="Refresh audio devices",
            icon="refresh_ccw",
            bootstyle="primary-ghost",
            height=26,
            padx=10,
            command=lambda: (self.media.routing.refresh(), self._defer_select_tab("Camera & Microphone")),
        ).pack(side="right")

        btn_vm = mtk.Frame(vm_card.body, surface_role="surface")
        btn_vm.pack(fill="x", pady=(0, 6))
        mtk.Button(
            btn_vm,
            text="Install VB-Cable (Free)",
            icon="download",
            bootstyle="primary-pill",
            height=32,
            padx=14,
            state="disabled" if self._driver_busy else "normal",
            command=lambda: self._run_driver_install("vmic", "VB-Cable", install_vb_cable),
        ).pack(side="left", padx=(0, 8))
        mtk.Button(
            btn_vm,
            text="Install VoiceMeeter (Free)",
            icon="download",
            bootstyle="primary-outline",
            pill=True,
            height=32,
            padx=14,
            state="disabled" if self._driver_busy else "normal",
            command=lambda: self._run_driver_install("vmic", "VoiceMeeter", install_voicemeeter),
        ).pack(side="left", padx=(0, 8))

        if vcables:
            best = vcables[0]
            if self.media.zoom.output_uid != best.uid:
                mtk.Button(
                    btn_vm,
                    text=f"Route to {best.name}",
                    icon="check",
                    bootstyle="primary-subtle",
                    pill=True,
                    height=30,
                    padx=12,
                    command=lambda uid=best.uid, nm=best.name: (
                        self.media.zoom.set_output_uid(uid),
                        mtk.Toast.show(self, "Virtual Microphone Configured", f"Call audio will send to {nm}.", bootstyle="success"),
                        self._defer_select_tab("Camera & Microphone"),
                    ),
                ).pack(side="left")

        links_vm = mtk.Frame(vm_card.body, surface_role="surface")
        links_vm.pack(fill="x", pady=(6, 0))
        mtk.Button(
            links_vm,
            text="vb-audio.com/Cable",
            icon="external_link",
            bootstyle="primary-link",
            height=24,
            command=lambda: webbrowser.open(VBCABLE_PAGE_URL),
        ).pack(side="left", padx=(0, 12))
        mtk.Button(
            links_vm,
            text="vb-audio.com/Voicemeeter",
            icon="external_link",
            bootstyle="primary-link",
            height=24,
            command=lambda: webbrowser.open(VOICEMEETER_PAGE_URL),
        ).pack(side="left", padx=(0, 12))
        mtk.Button(
            links_vm,
            text="Audio Settings",
            icon="sliders_vertical",
            bootstyle="primary-link",
            height=24,
            command=lambda: self._defer_select_tab("Audio"),
        ).pack(side="right")

        if self._vmic_install_status:
            mtk.Label(
                vm_card.body,
                text=self._vmic_install_status,
                bootstyle="info",
                surface_role="surface",
                font_size_delta=-1,
                wraplength=560,
            ).pack(anchor="w", pady=(6, 0))

    # 5. SCREENS (Idle screen)
    def _build_screens(self, p: tk.Misc) -> None:
        mtk.Label(p, text="Screens & Idle Screen", bold=True, font_size_delta=5, surface_role="bg").pack(anchor="w", pady=(0, 12))
        idle = self.media.idle
        jw_mode = self.media.settings.get_bool("jw.mode", False)

        card = mtk.Card(p, title="When nothing is playing", subtitle="Shown between cues, after Go to black, or after Esc.", padding=16)
        card.pack(fill="x")

        modes = [m for m in IdleMode if m is not IdleMode.YEAR_TEXT or jw_mode or idle.mode is IdleMode.YEAR_TEXT]
        seg_modes = mtk.SegmentedButton(
            card.body,
            values=tuple(m.value for m in modes),
            default=idle.mode.value,
            pill=True,
            height=32,
            command=lambda v: (idle.set_mode(IdleMode.from_raw(v)), self._defer_select_tab("Screens")),
        )
        if len(modes) >= 5:
            seg_modes.pack(fill="x", pady=(0, 12))
        else:
            seg_modes.pack(anchor="w", pady=(0, 12))

        if idle.mode is IdleMode.COLOR:
            r, g, b = idle.color_rgb
            hex_c = f"#{r:02X}{g:02X}{b:02X}"
            row = mtk.Frame(card.body, surface_role="surface")
            row.pack(fill="x")
            tk.Label(row, width=5, height=1, bg=hex_c, relief="solid").pack(side="left", padx=(0, 10))

            def _pick() -> None:
                res = colorchooser.askcolor(initialcolor=hex_c, parent=self)
                if res and res[0]:
                    idle.set_color(int(res[0][0]), int(res[0][1]), int(res[0][2]))
                    self.select_tab("Screens")

            mtk.Button(row, text="Choose color…", icon="palette", bootstyle="primary-outline", height=30, command=_pick).pack(side="left")

        elif idle.mode is IdleMode.IMAGE:
            row = mtk.Frame(card.body, surface_role="surface")
            row.pack(fill="x")
            mtk.Label(row, text=idle.image_path.name if idle.image_path else "No picture chosen", surface_role="surface").pack(side="left", padx=(0, 12))

            def _pick_im() -> None:
                f = filedialog.askopenfilename(parent=self, filetypes=[("Images", "*.png *.jpg *.jpeg *.webp *.bmp")])
                if f:
                    idle.set_image(Path(f))
                    self.select_tab("Screens")

            mtk.Button(row, text="Choose picture…", icon="image", bootstyle="primary-outline", height=30, command=_pick_im).pack(side="left")

        elif idle.mode is IdleMode.VIDEO:
            row = mtk.Frame(card.body, surface_role="surface")
            row.pack(fill="x")
            mtk.Label(row, text=idle.video_path.name if idle.video_path else "No video chosen", surface_role="surface").pack(side="left", padx=(0, 12))

            def _pick_v() -> None:
                f = filedialog.askopenfilename(parent=self, filetypes=[("Videos", "*.mp4 *.mov *.m4v *.mkv *.avi")])
                if f:
                    idle.set_video(Path(f))
                    self.select_tab("Screens")

            mtk.Button(row, text="Choose video…", icon="file_video", bootstyle="primary-outline", height=30, command=_pick_v).pack(side="left")

        elif idle.mode is IdleMode.CAMERA:
            cams = self.media.hub.devices
            opts = ["First camera found"] + [c.name for c in cams]
            uids = [None] + [c.unique_id for c in cams]
            cur = opts[uids.index(idle.camera_id)] if idle.camera_id in uids else opts[0]
            mtk.Combobox(card.body, values=opts, default=cur, width=320, command=lambda v: idle.set_camera(uids[opts.index(v)])).pack(anchor="w")

        elif idle.mode is IdleMode.YEAR_TEXT:
            im = render_year_text(
                idle.year_text or "Click Update from jw.org or edit below.",
                idle.year_ref,
                idle.year_theme,
                idle.year_face,
                size=(360, 202),
            )
            self._year_preview_photo = ImageTk.PhotoImage(im)
            tk.Label(card.body, image=self._year_preview_photo, bd=1, relief="solid").pack(anchor="w", pady=(0, 10))

            mtk.SegmentedButton(
                card.body,
                values=tuple(t.value for t in VerseTheme),
                default=idle.year_theme,
                pill=True,
                height=30,
                command=lambda v: (idle.set_year_style(v, idle.year_face), self._defer_select_tab("Screens")),
            ).pack(anchor="w", pady=(0, 6))

            mtk.SegmentedButton(
                card.body,
                values=tuple(f.value for f in VerseTypeface),
                default=idle.year_face,
                pill=True,
                height=30,
                command=lambda v: (idle.set_year_style(idle.year_theme, v), self._defer_select_tab("Screens")),
            ).pack(anchor="w", pady=(0, 10))

            ur = mtk.Frame(card.body, surface_role="surface")
            ur.pack(fill="x", pady=(0, 8))
            st_lbl = mtk.Label(ur, text=idle.year_status, muted=True, surface_role="surface", font_size_delta=-1)

            def _fetch() -> None:
                st_lbl.configure(text="Fetching from jw.org…")

                def _w() -> None:
                    try:
                        data = fetch_year_text()
                        idle.year_status = f"Updated for {data.year}"
                        idle.set_year_text(data.text, data.reference, fetched_year=data.year)
                        safe_after(self, lambda: self.select_tab("Screens"))
                    except Exception as exc:
                        err_msg = str(exc)
                        safe_after(self, lambda m=err_msg: st_lbl.configure(text=m) if st_lbl.winfo_exists() else None)

                threading.Thread(target=_w, daemon=True).start()

            mtk.Button(ur, text="Update from jw.org", icon="cloud_download", bootstyle="primary", height=32, command=_fetch).pack(side="left", padx=(0, 10))
            st_lbl.pack(side="left")

            t_ent = mtk.Entry(card.body, placeholder="Year text quote…", width=520)
            t_ent.set(idle.year_text)
            t_ent.pack(anchor="w", pady=3)
            r_ent = mtk.Entry(card.body, placeholder="Scripture reference…", width=320)
            r_ent.set(idle.year_ref)
            r_ent.pack(anchor="w", pady=3)
            mtk.Button(
                card.body,
                text="Apply text",
                icon="check",
                bootstyle="primary-outline",
                height=30,
                command=lambda: (idle.set_year_text(t_ent.get(), r_ent.get()), self._defer_select_tab("Screens")),
            ).pack(anchor="w", pady=(4, 0))

    # 6. RECORDING
    def _build_recording(self, p: tk.Misc) -> None:
        mtk.Label(p, text="Recording", bold=True, font_size_delta=5, surface_role="bg").pack(anchor="w", pady=(0, 12))

        card = mtk.Card(p, title="Format & Source", padding=16)
        card.pack(fill="x", pady=(0, 12))
        mtk.Label(card.body, text="Record mode", surface_role="surface").pack(anchor="w", pady=(0, 4))
        mtk.SegmentedButton(
            card.body,
            values=tuple(k.value for k in RecordingKind),
            default=self.recorder.kind.value,
            pill=True,
            height=32,
            command=lambda v: self.recorder.set_kind(RecordingKind.from_raw(v)),
        ).pack(anchor="w", pady=(0, 12))

        mtk.Label(card.body, text="Audio-only source", surface_role="surface").pack(anchor="w", pady=(0, 4))
        mtk.SegmentedButton(
            card.body,
            values=tuple(s.value for s in RecordingSound),
            default=self.recorder.sound.value,
            pill=True,
            height=32,
            command=lambda v: self.recorder.set_sound(RecordingSound.from_raw(v)),
        ).pack(anchor="w")

        f_card = mtk.Card(p, title="Save Location", subtitle="Fragmented .mp4 (video) or .m4a (audio-only).", padding=16)
        f_card.pack(fill="x")
        mtk.Label(f_card.body, text=str(self.recorder.folder), surface_role="surface").pack(anchor="w", pady=(0, 8))
        br = mtk.Frame(f_card.body, surface_role="surface")
        br.pack(fill="x")

        def _choose() -> None:
            d = filedialog.askdirectory(parent=self, initialdir=str(self.recorder.folder))
            if d:
                self.recorder.set_folder(Path(d))
                self.select_tab("Recording")

        mtk.Button(br, text="Choose folder…", icon="folder_open", bootstyle="primary-outline", height=30, command=_choose).pack(side="left", padx=(0, 8))
        mtk.Button(br, text="Show in Explorer", icon="folder_open", bootstyle="primary-subtle", height=30, command=lambda: reveal_in_explorer(self.recorder.folder)).pack(side="left")

    # 7. STORAGE
    def _build_storage(self, p: tk.Misc) -> None:
        mtk.Label(p, text="Storage", bold=True, font_size_delta=5, surface_role="bg").pack(anchor="w", pady=(0, 12))

        s_card = mtk.Card(p, title="Saved Media Library", padding=16)
        s_card.pack(fill="x", pady=(0, 12))
        sw_kc = mtk.Switch(s_card.body, text="Keep a copy of files I add", bootstyle="primary")
        sw_kc.set(self.media.keep_copies)
        sw_kc._command = lambda: self.media.set_keep_copies(bool(sw_kc.get()))
        sw_kc.pack(anchor="w")

        u_card = mtk.Card(p, title="Space Used", padding=16)
        u_card.pack(fill="x")
        jw_mode = self.media.settings.get_bool("jw.mode", False)
        total = 0
        for area in self.media.library.usage():
            if area.jw_only and not jw_mode and area.bytes_used == 0:
                continue
            total += area.bytes_used
            r = mtk.Frame(u_card.body, surface_role="surface")
            r.pack(fill="x", pady=3)
            mtk.Label(r, text=area.title, surface_role="surface").pack(side="left")
            mtk.Label(r, text=f"{area.bytes_used / (1024 * 1024):.1f} MB", muted=True, surface_role="surface").pack(side="right")

        Divider(u_card.body).pack(fill="x", pady=6)
        tr = mtk.Frame(u_card.body, surface_role="surface")
        tr.pack(fill="x", pady=(0, 10))
        mtk.Label(tr, text="Total", bold=True, surface_role="surface").pack(side="left")
        mtk.Label(tr, text=f"{total / (1024 * 1024):.1f} MB", bold=True, surface_role="surface").pack(side="right")

        br = mtk.Frame(u_card.body, surface_role="surface")
        br.pack(fill="x")
        mtk.Button(br, text="Copy list files in", icon="copy_plus", bootstyle="primary-outline", height=30, command=self._copy_in).pack(side="left", padx=(0, 6))
        mtk.Button(br, text="Clear unused…", icon="trash_2", bootstyle="danger-outline", height=30, command=self._clear_unused).pack(side="left", padx=(0, 6))
        mtk.Button(br, text="Clear all…", icon="trash_2", bootstyle="danger-outline", height=30, command=self._clear_all).pack(side="left", padx=(0, 6))
        mtk.Button(br, text="Refresh", icon="refresh_ccw", bootstyle="primary-ghost", height=30, command=lambda: self._defer_select_tab("Storage")).pack(side="right")

    def _copy_in(self) -> None:
        n = self.media.copy_list_files_in()
        mtk.Toast.show(self, "Storage", f"Copied {n} file(s) into SignalWin’s library.", bootstyle="success")
        self.select_tab("Storage")

    def _clear_unused(self) -> None:
        dlg = mtk.Dialog(self, title="Clear unused media?", message="Remove saved copies not used by the current cue list? Your original files are never touched.", confirm_text="Clear Unused", bootstyle="warning")
        self.wait_window(dlg)
        if not dlg.result:
            return
        try:
            n = self.media.library.clear(keep_paths=self.media.files_in_use())
            mtk.Toast.show(self, "Cleared", f"Removed {n} unused file(s).", bootstyle="success")
            self.select_tab("Storage")
        except Exception as exc:
            mtk.Toast.show(self, "Error", str(exc), bootstyle="danger")

    def _clear_all(self) -> None:
        dlg = mtk.Dialog(self, title="Clear all saved media?", message="Remove all saved copies (idle screen media is kept)? Your original files are never touched.", confirm_text="Clear All", bootstyle="danger")
        self.wait_window(dlg)
        if not dlg.result:
            return
        try:
            n = self.media.library.clear(keep_paths=self.media.idle.extra_used_files())
            self.media.refresh_missing()
            mtk.Toast.show(self, "Cleared", f"Removed {n} file(s).", bootstyle="success")
            self.select_tab("Storage")
        except Exception as exc:
            mtk.Toast.show(self, "Error", str(exc), bootstyle="danger")

    # 8. MANUAL
    def _build_manual(self, p: tk.Misc) -> None:
        hdr = mtk.Frame(p, surface_role="bg")
        hdr.pack(fill="x", pady=(0, 8))
        mtk.Label(hdr, text="SignalWin Manual", bold=True, font_size_delta=5, surface_role="bg").pack(side="left")

        manual_path = assets_root() / "docs" / "MANUAL.md"
        text_content = manual_path.read_text(encoding="utf-8", errors="ignore") if manual_path.is_file() else "# SignalWin\n\nManual file not found."

        # Quick Jump section picker + live Find bar
        bar = mtk.Frame(p, surface_role="bg")
        bar.pack(fill="x", pady=(0, 8))

        mtk.Label(bar, text="Jump to", muted=True, surface_role="bg", font_size_delta=-1).pack(side="left", padx=(0, 6))
        section_map: dict[str, str] = {}
        jump_box_holder: list[mtk.Combobox | None] = [None]

        md_view = MarkdownView(p, height=480)

        def _on_headings(heads: list[tuple[str, str]]) -> None:
            section_map.clear()
            for title, slug in heads:
                section_map[title] = slug
            if heads and jump_box_holder[0] is None:
                cb = mtk.Combobox(
                    bar,
                    values=[t for t, _ in heads],
                    default=heads[0][0],
                    width=250,
                    height=30,
                    command=lambda lbl: md_view.scroll_to_anchor(section_map.get(lbl, "")),
                )
                cb.pack(side="left", padx=(0, 12))
                jump_box_holder[0] = cb

        md_view._on_headings_ready = _on_headings
        md_view.set_markdown(text_content)

        # Right-aligned live search inside manual
        hit_lbl = mtk.Label(bar, text="", muted=True, surface_role="bg", font_size_delta=-1)
        hit_lbl.pack(side="right", padx=(6, 0))

        search_ent = mtk.Entry(bar, placeholder="Find in manual…", width=210, height=30)
        search_ent.pack(side="right")

        def _do_find(advance: bool = False) -> None:
            cur, total = md_view.find(search_ent.get(), advance=advance)
            if not search_ent.get().strip():
                hit_lbl.configure(text="")
            elif total == 0:
                hit_lbl.configure(text="No matches")
            else:
                hit_lbl.configure(text=f"{cur}/{total}")

        search_ent.entry.bind("<KeyRelease>", lambda _e: _do_find(advance=False), add="+")
        search_ent.entry.bind("<Return>", lambda _e: _do_find(advance=True), add="+")

        md_view.pack(fill="both", expand=True)

    # 9. ABOUT
    def _build_about(self, p: tk.Misc) -> None:
        card = mtk.Card(p, padding=24)
        card.pack(fill="x", pady=10)
        self._icon_photo = load_app_icon_photo(96, master=self)
        if self._icon_photo is not None:
            self._about_icon_lbl = tk.Label(card.body, image=self._icon_photo, bg=palette().surface, bd=0)
            self._about_icon_lbl.pack(pady=(0, 10))
        else:
            self._about_icon_lbl = None
        mtk.Label(card.body, text="SignalWin", bold=True, font_size_delta=8, surface_role="surface").pack()
        mtk.Badge(card.body, text=f"v{__version__} · ModernTtk Studio", bootstyle="primary-subtle").pack(pady=(4, 8))
        mtk.Label(card.body, text="Live event media switcher for Windows.", surface_role="surface").pack(pady=(0, 12))
        mtk.Label(card.body, text=JWNotice.TEXT, muted=True, surface_role="surface", font_size_delta=-1, wraplength=540, justify="center").pack(pady=(0, 14))
        br = mtk.Frame(card.body, surface_role="surface")
        br.pack()
        mtk.Button(br, text="jw.org Terms of Use", icon="external_link", bootstyle="primary-outline", height=32, command=lambda: webbrowser.open(JWNotice.TERMS_URL)).pack(side="left", padx=6)
        mtk.Button(br, text="Open Manual", icon="book_text", bootstyle="primary", height=32, command=lambda: self._defer_select_tab("Manual")).pack(side="left", padx=6)

        upd_card = mtk.Card(
            p,
            title="Software Updates",
            subtitle="Checks GitHub Releases (asteng88/SignalWin) for newer versions of SignalWin.",
            padding=16,
        )
        upd_card.pack(fill="x", pady=(4, 10))

        sw_auto = mtk.Switch(
            upd_card.body,
            text="Automatically check for updates when SignalWin opens",
            bootstyle="primary",
            command=lambda: self.media.settings.set("updates.autoCheck", bool(sw_auto.get())),
        )
        sw_auto.set(self.media.settings.get_bool("updates.autoCheck", True))
        sw_auto.pack(anchor="w", pady=(0, 12))

        ur = mtk.Frame(upd_card.body, surface_role="surface")
        ur.pack(fill="x")
        if self._on_check_updates is not None:
            mtk.Button(
                ur,
                text="Check for Updates",
                icon="cloud_download",
                bootstyle="primary-pill",
                height=32,
                padx=14,
                command=self._on_check_updates,
            ).pack(side="left", padx=(0, 8))
        mtk.Button(
            ur,
            text="GitHub Releases",
            icon="external_link",
            bootstyle="primary-outline",
            height=32,
            padx=12,
            command=lambda: webbrowser.open(GITHUB_RELEASES_PAGE),
        ).pack(side="left")
