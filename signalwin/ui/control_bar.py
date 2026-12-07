"""ControlBar — Clean 3-zone broadcast switcher bar (Preview | Transition | Program) with Preview cue lineup."""

from __future__ import annotations

import tkinter as tk
from typing import Callable

import modernttk as mtk

from ..core.media_manager import MediaManager, SwitchTransition
from ..core.recording_manager import RecordingManager
from ..core.settings_store import reveal_in_explorer
from ..models.camera_box import CameraBoxCorner, CameraBoxSize
from ..models.media_item import MediaItem
from .widgets import Divider, LevelMeter, format_time


def _short_label(text: str, max_chars: int = 22) -> str:
    t = text.strip()
    if len(t) <= max_chars:
        return t
    return t[: max_chars - 1].rstrip() + "…"


class ControlBar(mtk.Frame):
    """Studio-grade 3-zone switcher bar: PREVIEW lineup | TRANSITION | PROGRAM + utility row."""

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        recorder: RecordingManager,
        get_selected_cue: Callable[[], MediaItem | None] | None = None,
        on_preview_changed: Callable[[str | None], None] | None = None,
    ) -> None:
        super().__init__(parent, surface_role="surface")
        self.media = media
        self.recorder = recorder
        self._get_selected_cue = get_selected_cue
        self._on_preview_changed = on_preview_changed
        self._syncing = False
        self._last_rec_elapsed = ""

        Divider(self).pack(fill="x")

        inner = mtk.Frame(self, surface_role="surface")
        inner.pack(fill="x", padx=14, pady=(8, 8))

        # Silent camera warning (hidden unless active)
        self.warn_lbl = mtk.Label(
            inner,
            text="",
            bootstyle="warning",
            surface_role="surface",
            font_size_delta=-1,
        )

        # --- Row 1: 3-Zone Studio Switcher Deck (PREVIEW | TRANSITION | PROGRAM) ---
        row1 = mtk.Frame(inner, surface_role="surface")
        row1.pack(fill="x")
        self._row1 = row1

        # ZONE 1: PREVIEW LINEUP
        z_pvw = mtk.Frame(row1, surface_role="surface")
        z_pvw.pack(side="left", anchor="n")
        mtk.Label(
            z_pvw,
            text="PREVIEW",
            bold=True,
            muted=True,
            surface_role="surface",
            font_size_delta=-2,
            anchor="w",
        ).pack(anchor="w", pady=(0, 3))
        pvw_btns = mtk.Frame(z_pvw, surface_role="surface")
        pvw_btns.pack(anchor="w")

        self.btn_pvw_prev = mtk.Button(
            pvw_btns,
            text="",
            icon="skip_back",
            bootstyle="primary-outline",
            radius=8,
            width=32,
            height=34,
            padx=0,
            command=self._stage_prev,
        )
        self.btn_pvw_prev.pack(side="left", padx=(0, 4))
        mtk.Tooltip(self.btn_pvw_prev, "Line up previous cue on Preview (Ctrl+Up)")

        self.btn_pvw_cue = mtk.Button(
            pvw_btns,
            text="Line up cue…",
            icon="monitor_play",
            bootstyle="primary-subtle",
            radius=8,
            width=196,
            height=34,
            padx=10,
            command=self._show_preview_cue_menu,
        )
        self.btn_pvw_cue.pack(side="left", padx=(0, 4))
        mtk.Tooltip(self.btn_pvw_cue, "Choose which cue or camera is lined up on Preview")

        self.btn_pvw_next = mtk.Button(
            pvw_btns,
            text="",
            icon="skip_forward",
            bootstyle="primary-outline",
            radius=8,
            width=32,
            height=34,
            padx=0,
            command=self._stage_next,
        )
        self.btn_pvw_next.pack(side="left", padx=(0, 6))
        mtk.Tooltip(self.btn_pvw_next, "Line up next cue on Preview (Ctrl+Down)")

        self.btn_check = mtk.Button(
            pvw_btns,
            text="CHECK",
            icon="play",
            bootstyle="primary-subtle",
            radius=8,
            height=34,
            padx=10,
            command=self.media.check_preview,
        )
        self.btn_check.pack(side="left")
        mtk.Tooltip(self.btn_check, "Play / pause Preview cue privately (Alt+Space)")

        Divider(row1, orient="vertical").pack(side="left", fill="y", padx=12, pady=(14, 2))

        # ZONE 2: TRANSITION (PREVIEW -> PROGRAM)
        z_trans = mtk.Frame(row1, surface_role="surface")
        z_trans.pack(side="left", anchor="n")
        mtk.Label(
            z_trans,
            text="SEND TO PROGRAM",
            bold=True,
            muted=True,
            surface_role="surface",
            font_size_delta=-2,
            anchor="w",
        ).pack(anchor="w", pady=(0, 3))
        trans_btns = mtk.Frame(z_trans, surface_role="surface")
        trans_btns.pack(anchor="w")

        self.btn_cut = mtk.Button(
            trans_btns,
            text="CUT",
            icon="zap",
            bootstyle="primary",
            radius=8,
            height=34,
            padx=14,
            command=lambda: self.media.take(SwitchTransition.CUT),
        )
        self.btn_cut.pack(side="left", padx=(0, 5))
        mtk.Tooltip(self.btn_cut, "Cut Preview to Program immediately (Enter)")

        self.btn_fade = mtk.Button(
            trans_btns,
            text="FADE",
            icon="blend",
            bootstyle="primary",
            radius=8,
            height=34,
            padx=14,
            command=lambda: self.media.take(SwitchTransition.FADE),
        )
        self.btn_fade.pack(side="left", padx=(0, 5))
        mtk.Tooltip(self.btn_fade, "Dissolve Preview to Program (Shift+Enter)")

        self.btn_dur = mtk.Button(
            trans_btns,
            text="1s",
            icon="timer",
            bootstyle="primary-subtle",
            radius=8,
            width=58,
            height=34,
            padx=7,
            command=self._show_fade_menu,
        )
        self.btn_dur.pack(side="left")
        mtk.Tooltip(self.btn_dur, "Fade transition duration")

        Divider(row1, orient="vertical").pack(side="left", fill="y", padx=12, pady=(14, 2))

        # ZONE 3: PROGRAM TRANSPORT
        z_pgm = mtk.Frame(row1, surface_role="surface")
        z_pgm.pack(side="left", anchor="n")
        mtk.Label(
            z_pgm,
            text="PROGRAM",
            bold=True,
            muted=True,
            surface_role="surface",
            font_size_delta=-2,
            anchor="w",
        ).pack(anchor="w", pady=(0, 3))
        pgm_btns = mtk.Frame(z_pgm, surface_role="surface")
        pgm_btns.pack(anchor="w")

        self.btn_play = mtk.Button(
            pgm_btns,
            text="PLAY",
            icon="play",
            bootstyle="success",
            radius=8,
            height=34,
            padx=14,
            command=self.media.play_pause,
        )
        self.btn_play.pack(side="left", padx=(0, 5))
        mtk.Tooltip(self.btn_play, "Play / Pause Program (Space)")

        self.btn_stop = mtk.Button(
            pgm_btns,
            text="STOP",
            icon="stop",
            bootstyle="danger-outline",
            radius=8,
            height=34,
            padx=11,
            command=self.media.stop,
        )
        self.btn_stop.pack(side="left", padx=(0, 5))
        mtk.Tooltip(self.btn_stop, "Stop Program playback")

        self.btn_black = mtk.Button(
            pgm_btns,
            text="TO BLACK",
            icon="moon",
            bootstyle="primary-outline",
            radius=8,
            height=34,
            padx=11,
            command=self.media.fade_out,
        )
        self.btn_black.pack(side="left")
        mtk.Tooltip(self.btn_black, "Fade Program to Idle Screen / Black (Ctrl+.)")

        # --- Row 2: Balanced Studio Utility Strip (Left: Switches | Right: Recording) ---
        row2 = mtk.Frame(inner, surface_role="surface")
        row2.pack(fill="x", pady=(8, 0))

        self.sw_preview_first = mtk.Switch(
            row2,
            text="Preview first",
            bootstyle="primary",
            command=self._on_preview_first_toggle,
        )
        self.sw_preview_first.set(self.media.switcher_mode)
        self.sw_preview_first.pack(side="left", padx=(0, 16))
        mtk.Tooltip(self.sw_preview_first, "When on, clicking a cue lines it up on Preview before going live")

        self.sw_cam_box = mtk.Switch(
            row2,
            text="Camera box",
            bootstyle="primary",
            command=self._on_cam_box_toggle,
        )
        self.sw_cam_box.set(self.media.camera_box.is_on)
        self.sw_cam_box.pack(side="left", padx=(0, 6))
        mtk.Tooltip(self.sw_cam_box, "Picture-in-picture camera overlay (Ctrl+B)")

        self.btn_box_opts = mtk.Button(
            row2,
            text="Options",
            icon="picture_in_picture",
            bootstyle="primary-subtle",
            pill=True,
            height=26,
            padx=10,
            command=self._show_camera_box_menu,
        )
        self.btn_box_opts.pack(side="left")

        # Right side of Row 2: Recording controls
        rec_host = mtk.Frame(row2, surface_role="surface")
        rec_host.pack(side="right")

        self.btn_reveal = mtk.Button(
            rec_host,
            text="Show in Explorer",
            icon="folder_open",
            bootstyle="primary-subtle",
            pill=True,
            height=26,
            padx=10,
            command=lambda: reveal_in_explorer(self.recorder.last_file) if self.recorder.last_file else None,
        )

        self.rec_status_lbl = mtk.Label(
            rec_host,
            text="",
            muted=True,
            surface_role="surface",
            font_size_delta=-1,
        )
        self.rec_status_lbl.pack(side="right", padx=(6, 0))

        self.rec_meter = LevelMeter(rec_host, width=64, height=14)

        self.btn_rec = mtk.Button(
            rec_host,
            text="REC",
            icon="record_disc",
            bootstyle="primary-outline-pill",
            height=28,
            padx=12,
            command=self.recorder.toggle,
        )
        self.btn_rec.pack(side="right", padx=(0, 6))
        mtk.Tooltip(self.btn_rec, "Start / Stop recording")

        Divider(self).pack(fill="x")
        self.refresh()

    # --- Preview Lineup Actions ---

    def _stage_and_sync(self, item: MediaItem) -> None:
        if self.media.stage(item) and self._on_preview_changed is not None:
            self._on_preview_changed(item.id)
        self.refresh()

    def _stage_prev(self) -> None:
        self.media.stage_previous()
        if self._on_preview_changed is not None:
            self._on_preview_changed(self.media.preview_id)
        self.refresh()

    def _stage_next(self) -> None:
        self.media.stage_next()
        if self._on_preview_changed is not None:
            self._on_preview_changed(self.media.preview_id)
        self.refresh()

    def _show_preview_cue_menu(self) -> None:
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=275)
        pvw_id = self.media.preview_id
        pgm_id = self.media.current_id

        # If a cue is selected in the Cue List and not yet on Preview, put a 1-click shortcut at the very top
        sel_cue = self._get_selected_cue() if self._get_selected_cue else None
        if sel_cue is not None and sel_cue.id != pvw_id:
            sel_idx = self.media.index_of(sel_cue.id)
            prefix = f"#{sel_idx + 1} " if sel_idx is not None else ""
            menu.add_command(
                f"Load Selected: {prefix}{_short_label(sel_cue.name, 20)}",
                command=lambda c=sel_cue: self._stage_and_sync(c),
                icon="monitor_play",
                bootstyle="primary",
            )
            menu.add_separator()

        if self.media.media_items:
            for idx, item in enumerate(self.media.media_items, start=1):
                is_pvw = item.id == pvw_id
                is_pgm = item.id == pgm_id
                tag = "  [LIVE]" if is_pgm else ""
                if is_pvw:
                    cue_ico = "check"
                elif item.is_countdown:
                    cue_ico = "timer"
                elif item.type.value == "camera":
                    cue_ico = "webcam"
                elif item.type.value == "screen":
                    cue_ico = "screen_share"
                elif item.type.value == "image":
                    cue_ico = "image"
                elif item.is_audio:
                    cue_ico = "music"
                else:
                    cue_ico = "video"
                menu.add_command(
                    f"#{idx}  {_short_label(item.name, 24)}{tag}",
                    command=lambda c=item: self._stage_and_sync(c),
                    icon=cue_ico,
                    bootstyle="success" if is_pvw else None,
                )
        else:
            menu.add_command("No cues in list yet", command=lambda: None, icon="info")

        if self.media.hub.devices:
            menu.add_separator()
            for dev in self.media.hub.devices:
                menu.add_command(
                    f"Camera: {_short_label(dev.name, 22)}",
                    command=lambda cid=dev.unique_id: self.media.send_camera(cid, to_program=False),
                    icon="webcam",
                )

        if pvw_id is not None:
            menu.add_separator()
            menu.add_command(
                "Clear Preview",
                command=self._clear_preview,
                icon="close",
                bootstyle="danger",
            )

        menu.show_under(self.btn_pvw_cue)

    def _clear_preview(self) -> None:
        self.media.preview_deck.clear()
        self.media.apply_audio_routing()
        self.media._notify()

    # --- Existing Switcher Actions ---

    def _on_preview_first_toggle(self) -> None:
        if not self._syncing:
            self.media.set_switcher_mode(bool(self.sw_preview_first.get()))

    def _on_cam_box_toggle(self) -> None:
        if not self._syncing:
            self.media.camera_box.set_on(bool(self.sw_cam_box.get()))

    def _show_fade_menu(self) -> None:
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=170)
        for d in (0.5, 1.0, 2.0, 3.0):
            lbl = f"{d:g} second" if d == 1.0 else f"{d:g} seconds"
            active = abs(self.media.fade_duration - d) < 0.05
            menu.add_command(
                lbl,
                command=lambda val=d: self.media.set_fade_duration(val),
                icon="check" if active else None,
                bootstyle="primary" if active else None,
            )
        menu.show_under(self.btn_dur)

    def _show_camera_box_menu(self) -> None:
        cb = self.media.camera_box
        layout = cb.layout
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=260)

        menu.add_command(
            "Camera: Main camera",
            command=lambda: cb.set_chosen_camera(None),
            icon="check" if cb.chosen_camera_id is None else None,
        )
        for d in self.media.hub.devices:
            menu.add_command(
                f"Camera: {d.name}",
                command=lambda cid=d.unique_id: cb.set_chosen_camera(cid),
                icon="check" if cb.chosen_camera_id == d.unique_id else None,
            )

        menu.add_separator()
        cur_place = layout.preview_place
        for c in CameraBoxCorner:
            menu.add_command(
                f"Corner: {c.title}",
                command=lambda cc=c: layout.set_corner(cc),
                icon="check" if cur_place.corner is c else None,
            )
        menu.add_separator()
        for s in CameraBoxSize:
            menu.add_command(
                f"Size: {s.title}",
                command=lambda ss=s: layout.set_size(ss),
                icon="check" if cur_place.size is s else None,
            )

        menu.add_separator()
        menu.add_command(
            "Show only me (remove background)",
            command=lambda: cb.set_cut_out(not cb.cut_out),
            icon="check" if cb.cut_out else None,
        )
        menu.add_command(
            "Also on audience screens",
            command=lambda: cb.set_on_hall(not cb.on_hall),
            icon="check" if cb.on_hall else None,
        )
        menu.add_command(
            "Unlock on Program",
            command=self._toggle_program_unlock,
            icon="lock_open" if layout.program_unlocked else "lock",
            bootstyle="danger" if layout.program_unlocked else None,
        )
        menu.show_under(self.btn_box_opts)

    def _toggle_program_unlock(self) -> None:
        self.media.camera_box.layout.program_unlocked = not self.media.camera_box.layout.program_unlocked
        self.refresh()

    def refresh(self) -> None:
        if not self.winfo_exists():
            return
        silent_names = [
            d.cue.name
            for d in (self.media.program_deck, self.media.preview_deck)
            if d.cue and d.cue.camera_id and d.cue.camera_id in self.media.hub.silent
        ]
        if silent_names:
            self.warn_lbl.configure(
                text=f"Camera not sending picture ({', '.join(set(silent_names))}). Check connection or app."
            )
            self.warn_lbl.pack(anchor="w", before=self._row1, pady=(0, 4))
        else:
            self.warn_lbl.pack_forget()

        has_cues = len(self.media.media_items) > 0
        pvw_cue = self.media.preview_deck.cue
        has_pvw = pvw_cue is not None
        has_pgm = self.media.current_id is not None

        # Preview lineup controls
        self.btn_pvw_prev.configure_button(state="normal" if has_cues else "disabled")
        self.btn_pvw_next.configure_button(state="normal" if has_cues else "disabled")
        if pvw_cue is not None:
            idx = self.media.index_of(pvw_cue.id)
            prefix = f"#{idx + 1} " if idx is not None else ""
            pvw_label = f"{prefix}{_short_label(pvw_cue.name, 19)}"
            self.btn_pvw_cue.configure_button(
                text=pvw_label,
                icon="monitor_play",
                bootstyle="primary-subtle",
            )
        else:
            self.btn_pvw_cue.configure_button(
                text="Line up cue…" if has_cues else "No cues yet",
                icon="monitor_play",
                bootstyle="primary-outline" if has_cues else "primary-subtle",
            )

        self.btn_check.configure_button(
            text="PAUSE" if self.media.preview_deck.is_playing else "CHECK",
            icon="pause" if self.media.preview_deck.is_playing else "play",
            state="normal" if self.media.can_check_preview else "disabled",
        )
        self.btn_cut.configure_button(state="normal" if has_pvw else "disabled")
        self.btn_fade.configure_button(state="normal" if has_pvw else "disabled")
        self.btn_dur.configure_button(text=f"{self.media.fade_duration:g}s")
        self.btn_black.configure_button(state="normal" if has_pgm else "disabled")
        self.btn_play.configure_button(
            text="PAUSE" if self.media.program_deck.is_playing else "PLAY",
            icon="pause" if self.media.program_deck.is_playing else "play",
        )

        self._syncing = True
        try:
            self.sw_preview_first.set(self.media.switcher_mode)
            self.sw_cam_box.set(self.media.camera_box.is_on)
        finally:
            self._syncing = False

        unlocked = self.media.camera_box.layout.program_unlocked
        self.btn_box_opts.configure_button(
            text="Unlocked" if unlocked else "Options",
            icon="lock_open" if unlocked else "picture_in_picture",
            bootstyle="danger-subtle" if unlocked else "primary-subtle",
        )

        if self.recorder.is_recording:
            elapsed = format_time(self.recorder.elapsed_seconds)
            self.btn_rec.configure_button(
                text=f"STOP {elapsed}",
                icon="circle_stop",
                bootstyle="danger-pill",
                state="disabled" if self.recorder.is_busy else "normal",
            )
            self.rec_meter.pack(side="right", padx=(0, 8))
        else:
            self.btn_rec.configure_button(
                text="REC",
                icon="record_disc",
                bootstyle="primary-outline-pill",
                state="disabled" if self.recorder.is_busy else "normal",
            )
            self.rec_meter.pack_forget()

        if self.recorder.status:
            self.rec_status_lbl.configure(text=self.recorder.status)
            if not self.recorder.is_recording and not self.recorder.is_error and self.recorder.last_file:
                self.btn_reveal.pack(side="right", padx=(8, 0))
            else:
                self.btn_reveal.pack_forget()
        else:
            self.rec_status_lbl.configure(text="")
            self.btn_reveal.pack_forget()

    def poll_tick(self) -> None:
        if self.recorder.is_recording:
            elapsed = format_time(self.recorder.elapsed_seconds)
            if elapsed != self._last_rec_elapsed:
                self._last_rec_elapsed = elapsed
                self.btn_rec.configure_button(text=f"STOP {elapsed}")
            meter_src = self.media.zoom.meter if self.recorder.meter_uses_call_mix else self.media.meter
            self.rec_meter.update_from(meter_src)
        else:
            self._last_rec_elapsed = ""
