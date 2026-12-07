"""BottomTabs — Playback, Output, and Video Call tabs built with ModernTtk Notebook, Cards & SegmentedButtons."""

from __future__ import annotations

import threading
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable

import modernttk as mtk
from modernttk.utils import blend_colors, create_rounded_rect_image

from ..core.display_manager import DisplayInfo, DisplayManager, OutputSource, ScreenRouter, ScreenSettings
from ..core.driver_installer import install_unity_capture
from ..core.media_manager import MediaManager
from ..core.unitycapture_backend import detect_installed_cameras
from ..core.virtual_camera import VirtualCameraManager, VirtualCameraSource
from ..models.media_item import EndAction, MediaItem, MediaType
from ..models.scaling import ScalingMode
from ..models.screen_target import ScreenCrop
from .theme import palette
from .widgets import LevelMeter, safe_after


class _EndActionCard(tk.Canvas):
    """ModernTtk dashboard-style rounded selectable card for Playback end-action choices."""

    CARD_H = 68

    def __init__(
        self,
        parent: tk.Misc,
        *,
        title: str,
        subtitle: str,
        accent_hex: str,
        selected: bool,
        on_click: Callable[[], None],
    ) -> None:
        super().__init__(
            parent,
            height=self.CARD_H,
            width=180,
            bd=0,
            highlightthickness=0,
            bg=palette().bg,
            cursor="hand2",
        )
        self._title = title
        self._subtitle = subtitle
        self._accent = accent_hex
        self._selected = selected
        self._on_click = on_click
        self._hovered = False
        self._last_w = 0
        self._cfg_job: str | None = None
        self._img_refs: list[object] = []

        self._font_title = tkfont.Font(family="Segoe UI Semibold", size=9)
        self._font_sub = tkfont.Font(family="Segoe UI", size=8)

        self.bind("<Configure>", self._on_configure)
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<Button-1>", lambda _e: self._on_click())
        self._redraw()

    def configure_card(
        self,
        *,
        title: str,
        subtitle: str,
        accent_hex: str,
        selected: bool,
        on_click: Callable[[], None],
    ) -> None:
        self._on_click = on_click
        if (
            self._title == title
            and self._subtitle == subtitle
            and self._accent == accent_hex
            and self._selected == selected
        ):
            return
        self._title = title
        self._subtitle = subtitle
        self._accent = accent_hex
        self._selected = selected
        self._redraw()

    def _set_hover(self, hov: bool) -> None:
        if self._hovered != hov:
            self._hovered = hov
            self._redraw()

    def _on_configure(self, e: tk.Event) -> None:
        if e.width != self._last_w and e.width > 20 and self._cfg_job is None:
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
        parent_bg = p.bg
        self.configure(bg=parent_bg)
        self.delete("all")
        self._img_refs.clear()

        w = max(self.winfo_width(), 140)
        h = self.CARD_H
        self._last_w = w

        fill = p.surface
        border = p.border
        bw = 1
        if self._selected:
            fill = blend_colors(p.surface, p.primary, 0.16 if dark else 0.10)
            border = p.primary
            bw = 2
        if self._hovered:
            fill = blend_colors(fill, p.fg if dark else p.primary, 0.045)
            if not self._selected:
                border = p.border_strong

        bg_img = create_rounded_rect_image(
            w,
            h,
            p.radius_lg,
            fill_hex=fill,
            border_hex=border,
            border_width=bw,
            bg_hex=parent_bg,
        )
        self._img_refs.append(bg_img)
        self.create_image(0, 0, image=bg_img, anchor="nw")

        bar_h = h - 22
        bar_img = create_rounded_rect_image(4, bar_h, 2, fill_hex=self._accent, bg_hex=fill)
        self._img_refs.append(bar_img)
        self.create_image(10, (h - bar_h) // 2, image=bar_img, anchor="nw")

        tx = 22
        max_w = max(60, w - tx - 10)
        self.create_text(
            tx,
            19,
            text=self._title,
            fill=p.fg,
            font=self._font_title,
            anchor="w",
        )
        self.create_text(
            tx,
            34,
            text=self._subtitle,
            fill=p.fg_muted,
            font=self._font_sub,
            anchor="nw",
            width=max_w,
        )


class BottomTabs(mtk.Frame):
    """Three live control tabs: Playback, Output, Video Call."""

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        displays: DisplayManager,
        screens: ScreenRouter,
        vcam: VirtualCameraManager,
        get_selected_cue: Callable[[], MediaItem | None],
        open_settings: Callable[[str], None],
        toggle_viewer_window: Callable[[str], None],
        is_viewer_open: Callable[[str], bool],
    ) -> None:
        super().__init__(parent, surface_role="bg")
        self.media = media
        self.displays = displays
        self.screens = screens
        self.vcam = vcam
        self._get_selected = get_selected_cue
        self._open_settings = open_settings
        self._toggle_viewer = toggle_viewer_window
        self._is_viewer_open = is_viewer_open

        self._call_total_meter: LevelMeter | None = None
        self._call_mic_meter: LevelMeter | None = None
        self._call_sys_meter: LevelMeter | None = None
        self._pending_pb = False
        self._pending_out = False
        self._pending_vc = False
        self._installing_vcam = False
        self._pb_mode: str | None = None  # "empty" | "live" | "media"
        self._pb_sig: tuple | None = None
        self._pb_current_cue: MediaItem | None = None
        self._pb_syncing: bool = False
        self._pb_media_ui: dict[str, object] = {}

        self.nb = mtk.Notebook(
            self,
            variant="pills",
            bootstyle="primary",
            tab_height=34,
            surface_role="bg",
            on_tab_change=self._on_tab_change,
        )
        self.nb.pack(fill="both", expand=True, padx=10, pady=(6, 4))

        tab_pb = self.nb.add("Playback", icon="sliders_vertical")
        tab_out = self.nb.add("Output", icon="monitor")
        tab_vc = self.nb.add("Video Call", icon="video")

        self.playback_scroll = mtk.ScrollableFrame(tab_pb, surface_role="bg", padding=8)
        self.playback_scroll.pack(fill="both", expand=True)

        self.output_scroll = mtk.ScrollableFrame(tab_out, surface_role="bg", padding=8)
        self.output_scroll.pack(fill="both", expand=True)

        self.call_scroll = mtk.ScrollableFrame(tab_vc, surface_role="bg", padding=8)
        self.call_scroll.pack(fill="both", expand=True)

        saved_tab = self.media.settings.get_str("settings.tab", "Playback")
        if saved_tab in ("Playback", "Output", "Video Call"):
            self.nb.select(saved_tab)

        self._unsub = mtk.ThemeManager.instance().subscribe(lambda _p: self.after(15, self._on_theme_refresh))
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.refresh_all()

    def _on_theme_refresh(self) -> None:
        self._pb_mode = None
        self._pb_sig = None
        self._pb_media_ui.clear()
        self.refresh_all()

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        if self._unsub:
            self._unsub()
            self._unsub = None

    def _on_tab_change(self, title: str) -> None:
        self.media.settings.set("settings.tab", title)
        if title == "Video Call":
            self._defer_video_call()
        elif title == "Output":
            self._defer_output()

    def select_playback_tab(self) -> None:
        self.nb.select("Playback")

    def _defer_playback(self) -> None:
        if not self._pending_pb:
            self._pending_pb = True
            safe_after(self, self._run_deferred_playback)

    def _run_deferred_playback(self) -> None:
        self._pending_pb = False
        self.refresh_playback()

    def _defer_output(self) -> None:
        if not self._pending_out:
            self._pending_out = True
            safe_after(self, self._run_deferred_output)

    def _run_deferred_output(self) -> None:
        self._pending_out = False
        self.refresh_output()

    def _defer_video_call(self) -> None:
        if not self._pending_vc:
            self._pending_vc = True
            safe_after(self, self._run_deferred_vc)

    def _run_deferred_vc(self) -> None:
        self._pending_vc = False
        self.refresh_video_call()

    def refresh_all(self) -> None:
        if not self.winfo_exists():
            return
        self.refresh_playback()
        self.refresh_output()
        self.refresh_video_call()

    @staticmethod
    def _clear(frame: tk.Misc) -> None:
        for child in frame.winfo_children():
            child.destroy()

    # ==================== TAB 1: PLAYBACK ====================

    def _playback_sig(self, cue: MediaItem | None) -> tuple:
        mode = palette().mode
        if cue is None:
            return ("empty", mode)
        if cue.is_live:
            sc = cue.screen
            crop = sc.crop_value if sc is not None else None
            return (
                "live",
                mode,
                cue.id,
                cue.name,
                cue.type.value,
                cue.hides_camera_box,
                sc.sound_on if sc else None,
                sc.pointer_on if sc else None,
                sc.is_conferencing_app if sc else None,
                (crop.top, crop.bottom, crop.left, crop.right) if crop else None,
            )
        return (
            "media",
            mode,
            cue.id,
            cue.name,
            cue.type.value,
            cue.on_end.value,
            cue.loop_count,
            cue.after_loop.value,
            int(round(cue.hold_seconds)),
            cue.end_fade,
            cue.hides_camera_box,
        )

    def _ensure_media_playback_ui(self, body: tk.Misc) -> dict[str, object]:
        """Build persistent Playback widgets once so clicking cues updates in-place with zero flash."""
        if self._pb_mode == "media" and self._pb_media_ui:
            return self._pb_media_ui

        self._clear(body)
        self._pb_media_ui.clear()
        self._pb_mode = "media"

        title_lbl = mtk.Label(body, text="", bold=True, anchor="w", surface_role="bg")
        title_lbl.pack(anchor="w", pady=(0, 8))

        cards_row = mtk.Frame(body, surface_role="bg")
        cards_row.pack(fill="x", pady=(0, 10))

        p = palette()
        tiles: dict[EndAction, _EndActionCard] = {}
        for act in EndAction:
            act_accent = p.danger if act is EndAction.STOP else (p.success if act is EndAction.NEXT else p.primary)
            tile = _EndActionCard(
                cards_row,
                title=act.title(False),
                subtitle=act.subtitle(False),
                accent_hex=act_accent,
                selected=False,
                on_click=lambda a=act: self._on_pb_select_action(a),
            )
            tiles[act] = tile

        opts = mtk.Frame(body, surface_role="bg")
        opts.pack(fill="x", pady=(0, 8))

        after_map = [
            ("Freeze on last frame", EndAction.FREEZE),
            ("Play next cue", EndAction.NEXT),
            ("Go to black", EndAction.STOP),
            ("Go to camera", EndAction.CAMERA),
        ]

        loop_mode_seg = mtk.SegmentedButton(
            opts,
            values=("Continuously", "Loop N times"),
            default="Continuously",
            pill=True,
            height=30,
            command=self._on_pb_loop_mode,
        )
        loop_n_spin = mtk.Spinbox(
            opts,
            from_=1,
            to=999,
            step=1,
            value=3,
            width=96,
            height=30,
            command=self._on_pb_loop_count,
        )
        loop_then_lbl = mtk.Label(opts, text="×  Then:", muted=True, surface_role="bg")
        loop_after_cb = mtk.Combobox(
            opts,
            values=[l for l, _ in after_map],
            default=after_map[0][0],
            width=165,
            height=30,
            command=lambda lbl, mp=after_map: self._on_pb_after_loop(lbl, mp),
        )
        loop_fade_seg = mtk.SegmentedButton(
            opts,
            values=("Cut", "Fade"),
            default="Fade",
            pill=True,
            height=30,
            command=self._on_pb_end_fade,
        )

        wait_lbl = mtk.Label(opts, text="Wait (s):", surface_role="bg")
        wait_spin = mtk.Spinbox(
            opts,
            from_=0,
            to=600,
            step=1,
            value=0,
            width=110,
            height=32,
            command=self._on_pb_hold_seconds,
        )
        fade_seg = mtk.SegmentedButton(
            opts,
            values=("Cut", "Fade"),
            default="Fade",
            pill=True,
            height=30,
            command=self._on_pb_end_fade,
        )
        use_btn = mtk.Button(
            opts,
            text="Use this setting for…",
            icon="chevron_down",
            bootstyle="primary-outline",
            height=30,
            padx=12,
            command=lambda: self._show_apply_menu(use_btn, self._pb_current_cue) if self._pb_current_cue else None,
        )

        foot = mtk.Frame(body, surface_role="bg")
        foot.pack(fill="x", pady=(4, 0))
        sw_hide = mtk.Switch(
            foot,
            text="Hide camera box while this cue is on",
            bootstyle="primary",
            command=self._on_pb_hide_box,
        )
        sw_hide.pack(side="left")

        mtk.Button(
            foot,
            text="Settings → Playback",
            icon="settings",
            bootstyle="primary-link",
            height=26,
            command=lambda: self._open_settings("Playback"),
        ).pack(side="right")

        self._pb_media_ui = {
            "title_lbl": title_lbl,
            "cards_row": cards_row,
            "tiles": tiles,
            "card_layout": None,
            "opts_layout": None,
            "after_map": after_map,
            "loop_mode_seg": loop_mode_seg,
            "loop_n_spin": loop_n_spin,
            "loop_then_lbl": loop_then_lbl,
            "loop_after_cb": loop_after_cb,
            "loop_fade_seg": loop_fade_seg,
            "wait_lbl": wait_lbl,
            "wait_spin": wait_spin,
            "fade_seg": fade_seg,
            "use_btn": use_btn,
            "sw_hide": sw_hide,
        }
        return self._pb_media_ui

    def _on_pb_select_action(self, act: EndAction) -> None:
        if self._pb_syncing or self._pb_current_cue is None:
            return
        self.media.update_end_action(self._pb_current_cue.id, action=act)

    def _on_pb_loop_mode(self, val: str) -> None:
        if self._pb_syncing or self._pb_current_cue is None:
            return
        cue = self._pb_current_cue
        cur_n = cue.loop_count
        self.media.update_end_action(
            cue.id,
            action=EndAction.LOOP,
            loop_count=(cur_n if cur_n > 0 else 3) if val == "Loop N times" else 0,
        )

    def _on_pb_loop_count(self, val: float) -> None:
        if self._pb_syncing or self._pb_current_cue is None:
            return
        self.media.update_end_action(
            self._pb_current_cue.id,
            action=EndAction.LOOP,
            loop_count=max(1, int(round(float(val)))),
        )

    def _on_pb_after_loop(self, lbl: str, after_map: list[tuple[str, EndAction]]) -> None:
        if self._pb_syncing or self._pb_current_cue is None:
            return
        cue = self._pb_current_cue
        self.media.update_end_action(
            cue.id,
            action=EndAction.LOOP,
            loop_count=max(1, cue.loop_count),
            after_loop=next((a for l, a in after_map if l == lbl), EndAction.FREEZE),
        )

    def _on_pb_hold_seconds(self, val: float) -> None:
        if self._pb_syncing or self._pb_current_cue is None:
            return
        self.media.update_end_action(self._pb_current_cue.id, hold_seconds=float(val))

    def _on_pb_end_fade(self, val: str) -> None:
        if self._pb_syncing or self._pb_current_cue is None:
            return
        self.media.update_end_action(self._pb_current_cue.id, end_fade=(val == "Fade"))

    def _on_pb_hide_box(self) -> None:
        if self._pb_syncing or self._pb_current_cue is None:
            return
        sw_hide: mtk.Switch = self._pb_media_ui["sw_hide"]  # type: ignore[assignment]
        self._set_hide_box(self._pb_current_cue, bool(sw_hide.get()))

    def refresh_playback(self) -> None:
        if not self.winfo_exists():
            return
        cue = self._get_selected()
        sig = self._playback_sig(cue)
        if sig == self._pb_sig:
            self._pb_current_cue = cue
            return
        self._pb_sig = sig
        self._pb_current_cue = cue
        body = self.playback_scroll.body

        if cue is None:
            self._pb_mode = "empty"
            self._pb_media_ui.clear()
            self._clear(body)
            card = mtk.Card(
                body,
                title="Cue Playback Options",
                subtitle="Select a cue in the list on the left to choose what happens when it finishes.",
                padding=14,
            )
            card.pack(fill="x", pady=(0, 8))
            mtk.Button(
                card.body,
                text="Open Playback Settings",
                icon="settings",
                bootstyle="primary-outline",
                height=30,
                command=lambda: self._open_settings("Playback"),
            ).pack(anchor="w")
            return

        if cue.is_live:
            self._pb_mode = "live"
            self._pb_media_ui.clear()
            self._clear(body)
            kind_lbl = "screen" if cue.type is MediaType.SCREEN else "camera"
            card = mtk.Card(
                body,
                title=f"“{cue.name}” is a live {kind_lbl}",
                subtitle="It stays live until you switch to something else.",
                padding=12,
            )
            card.pack(fill="x", pady=(0, 8))

            if cue.type is MediaType.SCREEN and cue.screen is not None:
                sc = cue.screen
                sw_snd = mtk.Switch(
                    card.body,
                    text="Send its sound to the video call",
                    bootstyle="primary",
                    state="disabled" if sc.is_conferencing_app else "normal",
                    command=lambda: self._set_screen_sound(cue, bool(sw_snd.get())),
                )
                sw_snd.set(sc.sound_on)
                sw_snd.pack(anchor="w", pady=3)

                sw_ptr = mtk.Switch(
                    card.body,
                    text="Highlight the pointer and show clicks",
                    bootstyle="primary",
                    command=lambda: self._set_screen_pointer(cue, bool(sw_ptr.get())),
                )
                sw_ptr.set(sc.pointer_on)
                sw_ptr.pack(anchor="w", pady=3)

                exp = mtk.Accordion(
                    body,
                    title="Crop (hide a browser toolbar or edge)",
                    icon="crop",
                    expanded=False,
                    padding=10,
                )
                exp.pack(fill="x", pady=(0, 8))
                crop = sc.crop_value
                for label_txt, attr in (("Top", "top"), ("Bottom", "bottom"), ("Left", "left"), ("Right", "right")):
                    r = mtk.Frame(exp.body, surface_role="surface")
                    r.pack(fill="x", pady=3)
                    mtk.Label(r, text=label_txt, width=8, anchor="w", surface_role="surface").pack(side="left")
                    mtk.Slider(
                        r,
                        from_=0,
                        to=400,
                        value=getattr(crop, attr),
                        bootstyle="primary",
                        height=24,
                        command=lambda v, a=attr: self._set_crop_edge(cue, a, v),
                    ).pack(side="left", fill="x", expand=True, padx=6)

                br = mtk.Frame(exp.body, surface_role="surface")
                br.pack(fill="x", pady=(6, 0))
                mtk.Button(
                    br,
                    text="Hide browser toolbar (110px)",
                    icon="crop",
                    bootstyle="primary-outline",
                    height=28,
                    command=lambda: self._set_browser_crop(cue),
                ).pack(side="left", padx=(0, 6))
                mtk.Button(
                    br,
                    text="Reset",
                    icon="refresh_ccw",
                    bootstyle="primary-ghost",
                    height=28,
                    command=lambda: self._reset_crop(cue),
                ).pack(side="left")

            foot = mtk.Frame(body, surface_role="bg")
            foot.pack(fill="x", pady=(4, 0))
            sw_hide = mtk.Switch(
                foot,
                text="Hide camera box while this cue is on",
                bootstyle="primary",
                command=lambda: self._set_hide_box(cue, bool(sw_hide.get())),
            )
            sw_hide.set(cue.hides_camera_box)
            sw_hide.pack(side="left")

            mtk.Button(
                foot,
                text="Settings → Playback",
                icon="settings",
                bootstyle="primary-link",
                height=26,
                command=lambda: self._open_settings("Playback"),
            ).pack(side="right")
            return

        # --- Media cue (video / song / audio / image / countdown): zero-flicker in-place update ---
        ui = self._ensure_media_playback_ui(body)
        is_img = cue.type is MediaType.IMAGE
        p = palette()
        self._pb_syncing = True
        try:
            title_lbl: mtk.Label = ui["title_lbl"]  # type: ignore[assignment]
            title_lbl.configure(text=f"When “{cue.name}” finishes")

            cards_row: mtk.Frame = ui["cards_row"]  # type: ignore[assignment]
            tiles: dict[EndAction, _EndActionCard] = ui["tiles"]  # type: ignore[assignment]
            available = tuple(a for a in EndAction if a.is_available(cue.type))
            if ui["card_layout"] != available:
                # Re-grid only when switching between Video (5 cards) and Image (4 cards)
                for c_idx in range(len(EndAction)):
                    cards_row.columnconfigure(c_idx, weight=0, uniform="")
                for act, tile in tiles.items():
                    if act not in available:
                        tile.grid_remove()
                for idx, act in enumerate(available):
                    cards_row.columnconfigure(idx, weight=1, uniform="endopt")
                    padx = (0, 4) if idx == 0 else ((4, 0) if idx == len(available) - 1 else 4)
                    tiles[act].grid(row=0, column=idx, sticky="ew", padx=padx)
                ui["card_layout"] = available

            for act in available:
                act_accent = p.danger if act is EndAction.STOP else (p.success if act is EndAction.NEXT else p.primary)
                act_title = act.title(is_img)
                act_sub = act.subtitle(is_img)
                if act is EndAction.LOOP and cue.on_end is EndAction.LOOP and cue.loop_count > 0:
                    act_title = f"Loop {cue.loop_count}×"
                    if cue.after_loop is EndAction.FREEZE:
                        act_sub = f"Plays {cue.loop_count} {'time' if cue.loop_count == 1 else 'times'}, then freezes"
                    else:
                        verb = "Fade" if cue.end_fade else "Cut"
                        act_sub = f"Plays {cue.loop_count}×, then {verb} → {cue.after_loop.short_label()}"
                tiles[act].configure_card(
                    title=act_title,
                    subtitle=act_sub,
                    accent_hex=act_accent,
                    selected=(cue.on_end is act),
                    on_click=lambda a=act: self._on_pb_select_action(a),
                )

            # Options strip: re-pack only when the set of visible controls changes
            is_loop = cue.on_end is EndAction.LOOP
            is_loop_n = is_loop and cue.loop_count > 0
            show_loop_fade = is_loop_n and cue.after_loop.can_fade
            show_wait = cue.on_end.can_wait
            show_fade = cue.on_end.can_fade
            opts_layout = (is_loop, is_loop_n, show_loop_fade, show_wait, show_fade)

            loop_mode_seg: mtk.SegmentedButton = ui["loop_mode_seg"]  # type: ignore[assignment]
            loop_n_spin: mtk.Spinbox = ui["loop_n_spin"]  # type: ignore[assignment]
            loop_then_lbl: mtk.Label = ui["loop_then_lbl"]  # type: ignore[assignment]
            loop_after_cb: mtk.Combobox = ui["loop_after_cb"]  # type: ignore[assignment]
            loop_fade_seg: mtk.SegmentedButton = ui["loop_fade_seg"]  # type: ignore[assignment]
            wait_lbl: mtk.Label = ui["wait_lbl"]  # type: ignore[assignment]
            wait_spin: mtk.Spinbox = ui["wait_spin"]  # type: ignore[assignment]
            fade_seg: mtk.SegmentedButton = ui["fade_seg"]  # type: ignore[assignment]
            use_btn: mtk.Button = ui["use_btn"]  # type: ignore[assignment]
            after_map: list[tuple[str, EndAction]] = ui["after_map"]  # type: ignore[assignment]

            if ui["opts_layout"] != opts_layout:
                for w in (
                    loop_mode_seg,
                    loop_n_spin,
                    loop_then_lbl,
                    loop_after_cb,
                    loop_fade_seg,
                    wait_lbl,
                    wait_spin,
                    fade_seg,
                    use_btn,
                ):
                    w.pack_forget()
                if is_loop:
                    loop_mode_seg.pack(side="left", padx=(0, 10))
                    if is_loop_n:
                        loop_n_spin.pack(side="left", padx=(0, 6))
                        loop_then_lbl.pack(side="left", padx=(0, 6))
                        loop_after_cb.pack(side="left", padx=(0, 10))
                        if show_loop_fade:
                            loop_fade_seg.pack(side="left", padx=(0, 10))
                if show_wait:
                    wait_lbl.pack(side="left", padx=(0, 6))
                    wait_spin.pack(side="left", padx=(0, 14))
                if show_fade:
                    fade_seg.pack(side="left", padx=(0, 14))
                use_btn.pack(side="left")
                ui["opts_layout"] = opts_layout

            if is_loop:
                loop_mode_seg.set("Loop N times" if is_loop_n else "Continuously", notify=False)
                if is_loop_n:
                    loop_n_spin.set(cue.loop_count, notify=False)
                    cur_after_lbl = next((l for l, a in after_map if a is cue.after_loop), after_map[0][0])
                    loop_after_cb.set(cur_after_lbl, notify=False)
                    if show_loop_fade:
                        loop_fade_seg.set("Fade" if cue.end_fade else "Cut", notify=False)
            if show_wait:
                wait_lbl.configure(text="Show for (s):" if is_img else "Wait (s):")
                wait_spin.set(int(round(cue.hold_seconds)), notify=False)
            if show_fade:
                fade_seg.set("Fade" if cue.end_fade else "Cut", notify=False)

            sw_hide: mtk.Switch = ui["sw_hide"]  # type: ignore[assignment]
            sw_hide.set(cue.hides_camera_box)
        finally:
            self._pb_syncing = False

    def _show_apply_menu(self, anchor: tk.Widget, cue: MediaItem) -> None:
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=210)
        menu.add_command("All cues", command=lambda: self.media.apply_end_setting_to(cue, "all"))
        menu.add_command("All pictures", command=lambda: self.media.apply_end_setting_to(cue, "pictures"))
        menu.add_command("All videos", command=lambda: self.media.apply_end_setting_to(cue, "videos"))
        menu.add_separator()
        menu.add_command("New cues I add", command=lambda: self.media.apply_end_setting_to(cue, "defaults"), icon="check")
        menu.show_under(anchor)

    def _set_screen_sound(self, cue: MediaItem, val: bool) -> None:
        if cue.screen:
            cue.screen.sound = val
            self.media._mark_edited()

    def _set_screen_pointer(self, cue: MediaItem, val: bool) -> None:
        if cue.screen:
            cue.screen.pointer = val
            self.media._mark_edited()

    def _set_crop_edge(self, cue: MediaItem, attr: str, val: float) -> None:
        if cue.screen:
            if cue.screen.crop is None:
                cue.screen.crop = ScreenCrop()
            setattr(cue.screen.crop, attr, float(round(val)))
            self.media._mark_edited()

    def _set_browser_crop(self, cue: MediaItem) -> None:
        if cue.screen:
            cue.screen.crop = ScreenCrop(top=110.0)
            self.media._mark_edited()
            self._defer_playback()

    def _reset_crop(self, cue: MediaItem) -> None:
        if cue.screen:
            cue.screen.crop = ScreenCrop()
            self.media._mark_edited()
            self._defer_playback()

    def _set_hide_box(self, cue: MediaItem, val: bool) -> None:
        cue.hides_camera_box = val
        self.media._mark_edited()

    # ==================== TAB 2: OUTPUT ====================

    def refresh_output(self) -> None:
        body = self.output_scroll.body
        self._clear(body)

        # Screens section
        sh = mtk.Frame(body, surface_role="bg")
        sh.pack(fill="x", pady=(0, 6))
        mtk.Label(sh, text="External Screens", bold=True, surface_role="bg").pack(side="left")
        mtk.Button(
            sh,
            text="Rescan displays",
            icon="refresh_ccw",
            bootstyle="primary-outline",
            height=28,
            padx=10,
            command=self._rescan_displays,
        ).pack(side="right")

        out_displays = self.displays.output_displays
        if not out_displays:
            mtk.Label(
                body,
                text="No secondary display detected. Connect a monitor, TV, or projector to send Program, Preview, or Multiview full-screen.",
                muted=True,
                surface_role="bg",
                font_size_delta=-1,
                wraplength=760,
                justify="left",
                anchor="w",
            ).pack(anchor="w", pady=(0, 10))
        else:
            for disp in out_displays:
                self._build_screen_card(body, disp)

        # Sound outputs card
        snd_card = mtk.Card(body, title="Sound Outputs", padding=14)
        snd_card.pack(fill="x", pady=(0, 10))

        out_devs = self.media.routing.outputs
        dev_names = [d.name for d in out_devs]
        dev_uids = [d.uid for d in out_devs]

        # Program sound
        pr = mtk.Frame(snd_card.body, surface_role="surface")
        pr.pack(fill="x", pady=4)
        mtk.Label(pr, text="Program", width=11, anchor="w", surface_role="surface").pack(side="left")
        prog_opts = [f"Windows default ({self.media.routing.system_default_output_name})"] + dev_names
        prog_def = prog_opts[0]
        if self.media.routing.program_uid in dev_uids:
            prog_def = dev_names[dev_uids.index(self.media.routing.program_uid)]

        def _on_prog(val: str) -> None:
            if val == prog_opts[0]:
                self.media.routing.set_program_uid(None)
            elif val in dev_names:
                self.media.routing.set_program_uid(dev_uids[dev_names.index(val)])
            self._defer_output()

        mtk.Combobox(pr, values=prog_opts, default=prog_def, width=380, command=_on_prog).pack(side="left", padx=(8, 0))

        # Preview sound
        pvr = mtk.Frame(snd_card.body, surface_role="surface")
        pvr.pack(fill="x", pady=4)
        mtk.Label(pvr, text="Preview", width=11, anchor="w", surface_role="surface").pack(side="left")
        prev_opts = ["Off (silent)"] + dev_names
        prev_def = prev_opts[0]
        if self.media.routing.preview_uid in dev_uids:
            prev_def = dev_names[dev_uids.index(self.media.routing.preview_uid)]

        def _on_prev(val: str) -> None:
            if val == prev_opts[0]:
                self.media.routing.set_preview_uid(None)
            elif val in dev_names:
                self.media.routing.set_preview_uid(dev_uids[dev_names.index(val)])
            self._defer_output()

        mtk.Combobox(pvr, values=prev_opts, default=prev_def, width=380, command=_on_prev).pack(side="left", padx=(8, 0))

        if self.media.routing.preview_overlaps_program:
            mtk.Label(
                snd_card.body,
                text="Preview is muted automatically because it points to the same device as Program.",
                bootstyle="warning",
                surface_role="surface",
                font_size_delta=-1,
                justify="left",
                anchor="w",
            ).pack(anchor="w", pady=(6, 0))

        # Scaling card
        sc_card = mtk.Card(body, title="Picture Scaling", padding=14)
        sc_card.pack(fill="x", pady=(0, 6))
        scale_vals = tuple(s.value for s in ScalingMode)
        for label_txt, cur_mode, setter in (
            ("This window’s monitors", self.media.scaling_mode, self.media.set_scaling_mode),
            ("Video call (camera)", self.media.call_scaling_mode, self.media.set_call_scaling_mode),
        ):
            r = mtk.Frame(sc_card.body, surface_role="surface")
            r.pack(fill="x", pady=4)
            mtk.Label(r, text=label_txt, width=22, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
            mtk.SegmentedButton(
                r,
                values=scale_vals,
                default=cur_mode.value,
                pill=True,
                height=28,
                command=lambda v, fn=setter: fn(ScalingMode.from_raw(v)),
            ).pack(side="left")

    def _rescan_displays(self) -> None:
        self.displays.rescan()
        self._defer_output()

    def _build_screen_card(self, parent: tk.Misc, disp: DisplayInfo) -> None:
        cfg = self.screens.get(disp.key)
        card = mtk.Card(parent, title=disp.name, subtitle=disp.current_mode_label, padding=12)
        card.pack(fill="x", pady=(0, 8))

        r1 = mtk.Frame(card.body, surface_role="surface")
        r1.pack(fill="x", pady=4)
        mtk.Label(r1, text="Show", width=10, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
        mtk.SegmentedButton(
            r1,
            values=tuple(s.value for s in OutputSource),
            default=cfg.source.value,
            pill=True,
            height=28,
            command=lambda v, k=disp.key: self._update_screen(k, source=OutputSource.from_raw(v)),
        ).pack(side="left")

        r2 = mtk.Frame(card.body, surface_role="surface")
        r2.pack(fill="x", pady=4)
        mtk.Label(r2, text="Scaling", width=10, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
        mtk.SegmentedButton(
            r2,
            values=tuple(s.value for s in ScalingMode),
            default=cfg.scaling.value,
            pill=True,
            height=28,
            command=lambda v, k=disp.key: self._update_screen(k, scaling=ScalingMode.from_raw(v)),
        ).pack(side="left")

        if disp.modes:
            r3 = mtk.Frame(card.body, surface_role="surface")
            r3.pack(fill="x", pady=(4, 0))
            mtk.Label(r3, text="Format", width=10, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
            labels = [f"{m.width}×{m.height} · {m.label}" for m in disp.modes[:20]]
            combo = mtk.Combobox(r3, values=labels, default=labels[0], width=250)
            combo.pack(side="left", padx=(0, 8))
            st_lbl = mtk.Label(r3, text="", muted=True, surface_role="surface", font_size_delta=-1)

            def _apply() -> None:
                sel = combo.get()
                if sel in labels:
                    _ok, msg = self.displays.apply_mode(disp, disp.modes[labels.index(sel)])
                    st_lbl.configure(text=msg)

            mtk.Button(r3, text="Apply", icon="check", bootstyle="primary-outline", height=30, padx=12, command=_apply).pack(side="left")
            st_lbl.pack(side="left", padx=(8, 0))

    def _update_screen(self, key: str, source: OutputSource | None = None, scaling: ScalingMode | None = None) -> None:
        cfg = self.screens.get(key)
        self.screens.update(
            key,
            ScreenSettings(
                source=source if source is not None else cfg.source,
                scaling=scaling if scaling is not None else cfg.scaling,
                use_broadcast=cfg.use_broadcast,
                family=cfg.family,
                standard_id=cfg.standard_id,
                group_id=cfg.group_id,
                mode_id=cfg.mode_id,
            ),
        )

    # ==================== TAB 3: VIDEO CALL ====================

    def refresh_video_call(self) -> None:
        body = self.call_scroll.body
        self._clear(body)

        # Picture card
        pic_card = mtk.Card(body, title="Picture to the Call", padding=14)
        pic_card.pack(fill="x", pady=(0, 10))

        pr = mtk.Frame(pic_card.body, surface_role="surface")
        pr.pack(fill="x", pady=(0, 6))
        mtk.Label(pr, text="Send to camera", width=15, anchor="w", surface_role="surface").pack(side="left", padx=(0, 8))
        mtk.SegmentedButton(
            pr,
            values=tuple(s.value for s in VirtualCameraSource),
            default=self.vcam.source.value,
            pill=True,
            height=30,
            command=lambda v: (self.vcam.set_source(VirtualCameraSource.from_raw(v)), self._defer_video_call()),
        ).pack(side="left")

        if self.vcam.status:
            mtk.Label(
                pic_card.body,
                text=self.vcam.status,
                bootstyle="danger" if self.vcam.is_error else "success",
                surface_role="surface",
                font_size_delta=-1,
                wraplength=680,
                justify="left",
                anchor="w",
            ).pack(anchor="w", pady=(4, 0))

        if not detect_installed_cameras():
            inst_row = mtk.Frame(pic_card.body, surface_role="surface")
            inst_row.pack(fill="x", pady=(8, 0))
            mtk.Badge(inst_row, text="SignalVue Virtual Camera not installed", bootstyle="warning-subtle").pack(side="left", padx=(0, 8))
            mtk.Button(
                inst_row,
                text="Installing…" if self._installing_vcam else "Install SignalVue Virtual Camera",
                icon="download",
                bootstyle="primary-pill",
                height=26,
                padx=12,
                state="disabled" if self._installing_vcam else "normal",
                command=self._install_vcam_inline,
            ).pack(side="left")

        # Viewer windows row inside Picture card
        vr = mtk.Frame(pic_card.body, surface_role="surface")
        vr.pack(fill="x", pady=(10, 0))
        sw_p = mtk.Switch(vr, text="Program viewer window", bootstyle="primary", command=lambda: safe_after(self, lambda: self._toggle_viewer("Program")))
        sw_p.set(self._is_viewer_open("Program"))
        sw_p.pack(side="left", padx=(0, 18))
        sw_pv = mtk.Switch(vr, text="Preview viewer window", bootstyle="primary", command=lambda: safe_after(self, lambda: self._toggle_viewer("Preview")))
        sw_pv.set(self._is_viewer_open("Preview"))
        sw_pv.pack(side="left")
        mtk.Button(
            vr,
            text="Virtual Camera Setup",
            icon="webcam",
            bootstyle="primary-link",
            height=26,
            command=lambda: self._open_settings("Camera & Microphone"),
        ).pack(side="right")

        # Sound card
        snd_card = mtk.Card(body, title="Sound to the Call", padding=14)
        snd_card.pack(fill="x", pady=(0, 6))
        z = self.media.zoom

        top_z = mtk.Frame(snd_card.body, surface_role="surface")
        top_z.pack(fill="x", pady=(0, 4))
        sw_send = mtk.Switch(
            top_z,
            text="Send to Video Conferencing",
            bootstyle="success",
            command=lambda: (z.set_on(bool(sw_send.get())), self._defer_video_call()),
        )
        sw_send.set(z.is_on)
        sw_send.pack(side="left")

        self._call_total_meter = LevelMeter(top_z, width=140, height=14)
        self._call_total_meter.pack(side="right")

        mtk.Label(
            snd_card.body,
            text=z.status,
            bootstyle="success" if z.is_running else ("warning" if z.is_on else None),
            muted=not z.is_on,
            surface_role="surface",
            font_size_delta=-1,
            wraplength=680,
            justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(0, 8))

        # Media / Mic / System level rows
        self._build_mix_row(
            snd_card.body,
            "Videos & songs",
            z.videos_level,
            z.videos_muted,
            z.set_videos_level,
            lambda: (z.set_videos_muted(not z.videos_muted), self._defer_video_call()),
        )

        mic_r = mtk.Frame(snd_card.body, surface_role="surface")
        mic_r.pack(fill="x", pady=(10, 2))
        sw_mic = mtk.Switch(
            mic_r,
            text="Microphone",
            bootstyle="primary",
            command=lambda: (self.media.mic.set_on(bool(sw_mic.get())), self._defer_video_call()),
        )
        sw_mic.set(self.media.mic.is_on)
        sw_mic.pack(side="left")
        self._call_mic_meter = LevelMeter(mic_r, width=110, height=12)
        self._call_mic_meter.pack(side="right")
        self._build_mix_row(
            snd_card.body,
            "Mic level",
            z.mic_level,
            z.mic_muted,
            z.set_mic_level,
            lambda: (z.set_mic_muted(not z.mic_muted), self._defer_video_call()),
        )

        sys_r = mtk.Frame(snd_card.body, surface_role="surface")
        sys_r.pack(fill="x", pady=(10, 2))
        sw_sys = mtk.Switch(
            sys_r,
            text="System sounds",
            bootstyle="primary",
            command=lambda: (self.media.system_sound.set_on(bool(sw_sys.get())), self._defer_video_call()),
        )
        sw_sys.set(self.media.system_sound.is_on)
        sw_sys.pack(side="left")
        self._call_sys_meter = LevelMeter(sys_r, width=110, height=12)
        self._call_sys_meter.pack(side="right")
        self._build_mix_row(
            snd_card.body,
            "System level",
            z.system_level,
            z.system_muted,
            z.set_system_level,
            lambda: (z.set_system_muted(not z.system_muted), self._defer_video_call()),
        )

        mtk.Button(
            snd_card.body,
            text="Audio devices & delay",
            icon="audio_waveform",
            bootstyle="primary-link",
            height=26,
            command=lambda: self._open_settings("Audio"),
        ).pack(anchor="e", pady=(8, 0))

    def _build_mix_row(
        self,
        parent: tk.Misc,
        label_txt: str,
        level: float,
        muted: bool,
        on_level: Callable[[float], None],
        on_mute: Callable[[], None],
    ) -> None:
        r = mtk.Frame(parent, surface_role="surface")
        r.pack(fill="x", pady=3)
        mtk.Label(r, text=label_txt, width=15, anchor="w", surface_role="surface").pack(side="left", padx=(0, 6))
        mtk.Button(
            r,
            text="Muted" if muted else "On",
            icon="volume_off" if muted else "volume",
            bootstyle="danger-subtle" if muted else "primary-subtle",
            pill=True,
            width=74,
            height=24,
            padx=10,
            command=on_mute,
        ).pack(side="left", padx=(0, 10))
        mtk.Slider(
            r,
            from_=0.0,
            to=150.0,
            value=level * 100.0,
            bootstyle="primary",
            show_value=True,
            height=26,
            command=lambda pct: on_level(pct / 100.0),
        ).pack(side="left", fill="x", expand=True)

    def _install_vcam_inline(self) -> None:
        if self._installing_vcam:
            return
        self._installing_vcam = True
        self._defer_video_call()

        def _worker() -> None:
            res = install_unity_capture()

            def _done() -> None:
                self._installing_vcam = False
                if res.ok and self.vcam.source is not VirtualCameraSource.OFF:
                    self.vcam.start()
                if self.winfo_exists():
                    mtk.Toast.show(
                        self.winfo_toplevel(),
                        "SignalVue Virtual Camera",
                        res.message,
                        bootstyle="success" if res.ok else "warning",
                    )
                self._defer_video_call()

            safe_after(self, _done)

        threading.Thread(target=_worker, name="signalwin-install-vcam-inline", daemon=True).start()

    def poll_meters(self) -> None:
        for meter, model in (
            (self._call_total_meter, self.media.zoom.meter),
            (self._call_mic_meter, self.media.zoom.mic_meter),
            (self._call_sys_meter, self.media.zoom.system_meter),
        ):
            if meter is not None:
                try:
                    meter.update_from(model)
                except tk.TclError:
                    pass
