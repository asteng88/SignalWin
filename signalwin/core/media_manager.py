"""MediaManager — master cue list, A/B switcher, transitions, autosave, and Cue Pack I/O.

Port of MediaManager.swift.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import zipfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable

from ..models.countdown import CountdownSpec
from ..models.cue_file import CueFile, CueFileEntry, CueFileSlide
from ..models.cue_filter import CueFilter
from ..models.large_view import LargeView
from ..models.media_item import EndAction, EndSpec, MediaItem, MediaType
from ..models.scaling import ScalingMode
from .audio_engine import (
    MAX_DELAY_MS,
    AudioRouting,
    DeckOutputRunner,
    MeterModel,
    MicInput,
    SystemSound,
    ZoomBus,
    ZoomFeed,
)
from .camera_box_manager import CameraBoxManager
from .camera_hub import CameraHub
from .countdown_renderer import build_countdown_cue
from .deck import Deck, DeckFailure
from .idle_manager import IdleManager, IdleMode
from .media_library import LibraryBusyError, LibraryUse, MediaLibrary
from .multiview_manager import MultiviewManager
from .settings_store import SettingsStore, shared_settings
from .video_probe import is_playable, start_time_skipping_black
from .welcome_cue import WelcomeConfig, build_welcome_cue, is_welcome_cue, load_welcome_config, save_welcome_config


class PreviewAfterCut(str, Enum):
    SMART = "smart"
    NEXT_CUE = "nextCue"
    PREVIOUS_SOURCE = "previousSource"
    NOTHING = "nothing"

    @property
    def title(self) -> str:
        return {
            PreviewAfterCut.SMART: "Smart",
            PreviewAfterCut.NEXT_CUE: "Next cue",
            PreviewAfterCut.PREVIOUS_SOURCE: "Previous source",
            PreviewAfterCut.NOTHING: "Nothing",
        }[self]

    @property
    def detail(self) -> str:
        return {
            PreviewAfterCut.SMART: "Leaves a camera on Preview so you can cut back to it; otherwise stages the next cue.",
            PreviewAfterCut.NEXT_CUE: "Always stages the next cue in the list.",
            PreviewAfterCut.PREVIOUS_SOURCE: "Leaves what you just cut away from on Preview.",
            PreviewAfterCut.NOTHING: "Leaves Preview empty so you choose what comes next.",
        }[self]


class SwitchTransition(str, Enum):
    CUT = "cut"
    FADE = "fade"


@dataclass
class AddResult:
    added: list[MediaItem]
    skipped: int = 0


NO_MAIN_CAMERA = "none"


class MediaManager:
    """Master switcher coordinating Cue List, A/B Decks, Audio Routing, Camera Box, and Persistence."""

    def __init__(
        self,
        settings: SettingsStore | None = None,
        library: MediaLibrary | None = None,
        enable_audio_streams: bool = True,
        auto_discover_cameras: bool = False,
    ) -> None:
        self.settings = settings or shared_settings()
        self.library = library or MediaLibrary()
        self._enable_audio_streams = enable_audio_streams

        # Cue list & UI state
        self.media_items: list[MediaItem] = []
        self.cue_filter: CueFilter = CueFilter.ALL
        self.scaling_mode: ScalingMode = ScalingMode.FIT
        self.call_scaling_mode: ScalingMode = ScalingMode.from_raw(self.settings.get("scaling.call"))
        self.list_name: str = ""
        self.list_url: Path | None = None
        self.has_unsaved_changes: bool = False
        self.notice: str | None = None
        self.large_view: LargeView | None = None
        self.is_exporting: bool = False
        self.is_clearing_library: bool = False

        # Persisted switcher preferences
        self.switcher_mode: bool = self.settings.get_bool("switcher.mode", True)
        self.fade_duration: float = self.settings.get_float("switcher.fade", 1.0)
        self.volume: float = self.settings.get_float("audio.volume", 1.0)
        self.is_muted: bool = False
        self.preview_volume: float = self.settings.get_float("audio.previewVolume", 1.0)
        self.preview_muted: bool = False
        self.main_camera_id: str | None = self.settings.get("main.camera")
        try:
            self.after_cut = PreviewAfterCut(self.settings.get_str("switcher.aftercut", "smart"))
        except ValueError:
            self.after_cut = PreviewAfterCut.SMART
        self.play_after_fade: bool = self.settings.get_bool("switcher.playafterfade", True)
        self.keep_copies: bool = self.settings.get_bool("library.keepcopies", True)
        self.auto_skip_black: bool = self.settings.get_bool("switcher.autoskipblack", False)

        try:
            def_act = EndAction(self.settings.get_str("end.action", "camera"))
        except ValueError:
            def_act = EndAction.CAMERA
        try:
            def_after = EndAction(self.settings.get_str("end.afterLoop", "camera"))
        except ValueError:
            def_after = EndAction.CAMERA
        if def_after is EndAction.LOOP:
            def_after = EndAction.CAMERA
        self.default_end = EndSpec(
            action=def_act,
            hold_seconds=self.settings.get_float("end.hold", 0.0),
            fade=self.settings.get_bool("end.fade", True),
            loop_count=max(0, self.settings.get_int("end.loopCount", 0)),
            after_loop=def_after,
        )

        # Child managers
        self.hub = CameraHub(auto_discover=auto_discover_cameras)
        self.idle = IdleManager(self.hub, self.settings)
        self.camera_box = CameraBoxManager(self.hub, self.resolved_main_camera_id, self.settings)
        self.multiview = MultiviewManager(self.hub, self.resolved_main_camera_id, self.settings)

        self.routing = AudioRouting(self.settings)
        self.zoom_bus = ZoomBus()
        self.mic = MicInput(self.routing, self.zoom_bus, self.settings)
        self.system_sound = SystemSound(self.routing, self.zoom_bus, self.settings)
        self.zoom = ZoomFeed(self.routing, self.zoom_bus, self.mic, self.system_sound, self.settings)
        self.meter = MeterModel()
        self.preview_meter = MeterModel()

        # Two A/B Decks
        self.deck_a = Deck("A", self.hub, self.zoom_bus.deck_sources[0].ring)
        self.deck_b = Deck("B", self.hub, self.zoom_bus.deck_sources[1].ring)
        self.deck_a.on_ended = self._on_deck_ended
        self.deck_b.on_ended = self._on_deck_ended
        self.deck_a.on_failure = self._on_deck_failure
        self.deck_b.on_failure = self._on_deck_failure

        self.program_deck: Deck = self.deck_a
        self.preview_deck: Deck = self.deck_b
        self.fading_out_deck: Deck | None = None
        self.is_transitioning: bool = False
        self.fading_to_black: bool = False
        self.program_takes: int = 0

        self.program_audio = DeckOutputRunner("program", self.routing, is_program=True)
        self.preview_audio = DeckOutputRunner("preview", self.routing, is_program=False)

        self._transition_cancel = threading.Event()
        self._transition_thread: threading.Thread | None = None
        self._welcome_req_seq: int = 0
        self._hold_timer: threading.Timer | None = None
        self._autosave_timer: threading.Timer | None = None
        self._earlier_autosave_at_risk = False
        self._lock = threading.RLock()
        self.on_change: list[Callable[[], None]] = []
        self.on_audio_change: list[Callable[[], None]] = []

        self.routing.on_change.append(self.apply_audio_routing)
        self.hub.on_change.append(self._on_cameras_changed)
        self.apply_audio_routing()
        if self._enable_audio_streams and self.zoom.is_on:
            self.zoom.reconcile()

    def _on_cameras_changed(self) -> None:
        """Reconcile Multiview, Camera Box, and Camera Idle screen when async camera discovery completes."""
        self.multiview.reconcile()
        self.camera_box.reconcile()
        if self.idle.mode is IdleMode.CAMERA:
            self.idle._reload_media()

    # --- Properties ---

    @property
    def current_id(self) -> str | None:
        return self.program_deck.cue.id if self.program_deck.cue else None

    @property
    def preview_id(self) -> str | None:
        return self.preview_deck.cue.id if self.preview_deck.cue else None

    @property
    def can_check_preview(self) -> bool:
        return (
            self.preview_deck.cue is not None
            and self.preview_deck.cue.type is MediaType.VIDEO
            and not self.preview_deck.load_failed
        )

    @property
    def audio_delay_ms(self) -> int:
        by_dev = self.settings.get("audio.delay.byDevice") or {}
        key = self.routing.program_delay_key
        return max(0, min(MAX_DELAY_MS, int(by_dev.get(key, 0))))

    def set_audio_delay_ms(self, ms: int) -> None:
        val = max(0, min(MAX_DELAY_MS, int(ms)))
        by_dev = dict(self.settings.get("audio.delay.byDevice") or {})
        by_dev[self.routing.program_delay_key] = val
        self.settings.set("audio.delay.byDevice", by_dev)
        self.apply_audio_routing()
        self._notify_audio()

    def resolved_main_camera_id(self) -> str | None:
        if self.main_camera_id == NO_MAIN_CAMERA:
            return None
        if self.main_camera_id and self.hub.device_by_id(self.main_camera_id) is not None:
            return self.main_camera_id
        # Also auto-recover from legacy index-only "cam:N" IDs migrated to stable DirectShow device paths
        if (self.main_camera_id is None or self.main_camera_id.startswith("cam:")) and self.hub.devices:
            return self.hub.devices[0].unique_id
        return None

    def set_main_camera(self, cam_id: str | None) -> None:
        self.main_camera_id = cam_id
        self.settings.set("main.camera", cam_id)
        self.camera_box.reconcile()
        self.multiview.reconcile()
        self._notify()

    def set_switcher_mode(self, value: bool) -> None:
        self.switcher_mode = bool(value)
        self.settings.set("switcher.mode", self.switcher_mode)
        self._notify()

    def set_fade_duration(self, seconds: float) -> None:
        self.fade_duration = max(0.1, min(10.0, float(seconds)))
        self.settings.set("switcher.fade", self.fade_duration)
        self._notify()

    def set_volume(self, value: float) -> None:
        self.volume = max(0.0, min(1.0, float(value)))
        if self.volume > 0 and self.is_muted:
            self.is_muted = False
        self.settings.set("audio.volume", self.volume)
        self.apply_audio_routing()
        self._notify_audio()

    def set_muted(self, muted: bool) -> None:
        self.is_muted = bool(muted)
        self.apply_audio_routing()
        self._notify_audio()

    def set_preview_volume(self, value: float) -> None:
        self.preview_volume = max(0.0, min(1.0, float(value)))
        if self.preview_volume > 0 and self.preview_muted:
            self.preview_muted = False
        self.settings.set("audio.previewVolume", self.preview_volume)
        self.apply_audio_routing()
        self._notify_audio()

    def set_preview_muted(self, muted: bool) -> None:
        self.preview_muted = bool(muted)
        self.apply_audio_routing()
        self._notify_audio()

    def set_scaling_mode(self, mode: ScalingMode) -> None:
        self.scaling_mode = mode
        self._mark_edited()
        self._notify()

    def set_call_scaling_mode(self, mode: ScalingMode) -> None:
        self.call_scaling_mode = mode
        self.settings.set("scaling.call", mode.value)
        self._notify()

    def set_after_cut(self, val: PreviewAfterCut) -> None:
        self.after_cut = val
        self.settings.set("switcher.aftercut", val.value)
        self._notify()

    def set_play_after_fade(self, val: bool) -> None:
        self.play_after_fade = bool(val)
        self.settings.set("switcher.playafterfade", self.play_after_fade)
        self._notify()

    def set_keep_copies(self, val: bool) -> None:
        self.keep_copies = bool(val)
        self.settings.set("library.keepcopies", self.keep_copies)
        self._notify()

    def set_auto_skip_black(self, val: bool) -> None:
        self.auto_skip_black = bool(val)
        self.settings.set("switcher.autoskipblack", self.auto_skip_black)
        if self.auto_skip_black:
            self.auto_skip_pending()
        else:
            # Revert auto-skipped starts while preserving manual trims
            changed = False
            for item in self.media_items:
                if item.start_is_auto:
                    item.start_seconds = 0.0
                    item.start_is_auto = False
                    changed = True
            if changed:
                self._mark_edited()
        self._notify()

    def set_default_end(self, spec: EndSpec) -> None:
        self.default_end = spec
        self.settings.set("end.action", spec.action.value)
        self.settings.set("end.hold", spec.hold_seconds)
        self.settings.set("end.fade", spec.fade)
        self.settings.set("end.loopCount", int(spec.loop_count) if spec.action is EndAction.LOOP else 0)
        self.settings.set(
            "end.afterLoop",
            spec.after_loop.value if (spec.action is EndAction.LOOP and spec.loop_count > 0) else EndAction.FREEZE.value,
        )
        self._notify()

    # --- Audio routing & meters ---

    def _deck_zoom_source(self, deck: Deck):
        return self.zoom_bus.deck_sources[0] if deck is self.deck_a else self.zoom_bus.deck_sources[1]

    def apply_audio_routing(self) -> None:
        prog_level = 0.0 if self.is_muted else self.volume
        prev_uid = self.routing.preview_device_uid
        prev_level = 0.0 if (self.preview_muted or prev_uid is None) else self.preview_volume
        delay = self.audio_delay_ms

        prog_sources = []
        prev_sources = []

        for deck in (self.deck_a, self.deck_b):
            is_live = deck is self.program_deck or deck is self.fading_out_deck
            zsrc = self._deck_zoom_source(deck)
            if is_live:
                deck.set_routing(delay_ms=delay, feeds_zoom=True, level=prog_level)
                zsrc.content_gain = deck.gain
                zsrc.active = True
                prog_sources.append((deck.output_ring, deck.effective_output_gain))
            else:
                deck.set_routing(delay_ms=0, feeds_zoom=False, level=prev_level)
                zsrc.content_gain = 0.0
                zsrc.active = False
                prev_sources.append((deck.output_ring, deck.effective_output_gain))

        self.program_audio.set_sources(prog_sources)
        self.preview_audio.set_sources(prev_sources)
        if self._enable_audio_streams:
            self.program_audio.start(
                self.routing.program_uid if not self.routing.program_missing else None
            )
            self.preview_audio.start(prev_uid)
        self.refresh_system_suppression()

    def refresh_system_suppression(self) -> None:
        suppressed = self.deck_a.sends_screen_sound or self.deck_b.sends_screen_sound
        self.zoom_bus.set_system_suppressed(suppressed)

    def poll_meters(self) -> None:
        if self.program_audio.is_running:
            pl, pr = self.program_audio.take_peaks()
            # Drain pre-buffer delay_line peaks so they never build up stale values
            self.program_deck.delay_line.take_peaks()
            if self.fading_out_deck is not None:
                self.fading_out_deck.delay_line.take_peaks()
        else:
            pl, pr = self.program_deck.take_meter_levels()
            if self.fading_out_deck is not None:
                fl, fr = self.fading_out_deck.take_meter_levels()
                pl, pr = max(pl, fl), max(pr, fr)
        self.meter.update(pl, pr)

        if self.routing.preview_device_uid is None:
            pvl = pvr = 0.0
            self.preview_audio.clear_peaks()
            self.preview_deck.delay_line.take_peaks()
        elif self.preview_audio.is_running:
            pvl, pvr = self.preview_audio.take_peaks()
            self.preview_deck.delay_line.take_peaks()
        else:
            pvl, pvr = self.preview_deck.take_meter_levels()
        self.preview_meter.update(pvl, pvr)
        self.zoom.poll_meters()

    # --- Cue List Operations ---

    def _apply_default_end(self, item: MediaItem) -> None:
        if item.is_live:
            return
        # Still images default to Stay on Screen (manual); songs & videos default to Fade to Main Camera
        if item.type is MediaType.IMAGE:
            item.on_end = EndAction.FREEZE
            item.loop_count = 0
            item.after_loop = EndAction.FREEZE
            item.hold_seconds = 0.0
            item.end_fade = False
            return
        act = self.default_end.action
        if not act.is_available(item.type):
            act = EndAction.FREEZE
        item.on_end = act
        item.loop_count = self.default_end.loop_count if act is EndAction.LOOP else 0
        item.after_loop = self.default_end.after_loop if (act is EndAction.LOOP and item.loop_count > 0) else EndAction.FREEZE
        eff_act = item.after_loop if (act is EndAction.LOOP and item.loop_count > 0) else act
        item.hold_seconds = self.default_end.hold_seconds if eff_act.can_wait else 0.0
        item.end_fade = self.default_end.fade if eff_act.can_fade else False

    def add_files(self, paths: list[Path]) -> AddResult:
        old = list(self.media_items)
        added: list[MediaItem] = []
        skipped = 0
        for p in paths:
            kind = MediaItem.kind_of_path(p)
            if kind is None or not p.is_file():
                skipped += 1
                continue
            final_path = p
            if self.keep_copies:
                try:
                    LibraryUse.begin_writing()
                    try:
                        final_path = self.library.copy_in(p)
                    finally:
                        LibraryUse.end_writing()
                except LibraryBusyError as exc:
                    self.notice = str(exc)
                except Exception:
                    final_path = p
            item = MediaItem(name=p.stem, path=final_path, type=kind)
            self._apply_default_end(item)
            self.media_items.append(item)
            added.append(item)

        if added:
            self.cue_filter = self.cue_filter.after(old, self.media_items)
            self._mark_edited()
            if self.auto_skip_black:
                self.auto_skip_pending()
        if skipped:
            self.notice = f"Skipped {skipped} unsupported file(s)."
        self._notify()
        return AddResult(added=added, skipped=skipped)

    def add_cues(self, cues: list[MediaItem], apply_defaults: bool = True) -> None:
        if not cues:
            return
        old = list(self.media_items)
        for c in cues:
            if apply_defaults and c.on_end is EndAction.FREEZE and c.hold_seconds == 0 and not c.end_fade:
                if c.remote is None or c.remote.audio_book is None:
                    self._apply_default_end(c)
            self.media_items.append(c)
        self.cue_filter = self.cue_filter.after(old, self.media_items)
        self._mark_edited()
        if self.auto_skip_black:
            self.auto_skip_pending()
        self._notify()

    def add_camera_cue(self, cam_id: str, name: str) -> MediaItem:
        item = MediaItem(name=name, path=Path("/"), type=MediaType.CAMERA, camera_id=cam_id)
        self.add_cues([item], apply_defaults=False)
        return item

    def add_countdown_cue(self, spec: CountdownSpec, name: str | None = None) -> MediaItem:
        cue = build_countdown_cue(spec, self.library, name=name)
        self.add_cues([cue], apply_defaults=False)
        return cue

    def update_countdown_cue(self, item_id: str, spec: CountdownSpec, name: str | None = None) -> MediaItem | None:
        existing = self.item_by_id(item_id)
        if existing is None:
            return None
        built = build_countdown_cue(spec, self.library, name=name)
        existing.name = built.name
        existing.countdown = built.countdown
        existing.cover_path = built.cover_path
        existing.on_end = built.on_end
        existing.end_fade = built.end_fade
        existing.source = built.source
        existing.is_missing = False
        if self.preview_deck.cue is not None and self.preview_deck.cue.id == existing.id:
            was_playing = self.preview_deck.is_playing
            self.preview_deck.load(existing)
            if was_playing:
                self.preview_deck.play()
        if self.program_deck.cue is not None and self.program_deck.cue.id == existing.id:
            was_playing = self.program_deck.is_playing
            self.program_deck.load(existing)
            if was_playing:
                self.program_deck.play()
        self._mark_edited()
        self._notify()
        return existing

    def has_welcome_cue(self) -> bool:
        return any(is_welcome_cue(c) for c in self.media_items)

    def upsert_welcome_cue(self, built: MediaItem, insert_if_missing: bool = True) -> MediaItem | None:
        """Update an existing Welcome cue in place (reloading Preview/Program if loaded), or insert at top."""
        existing = next((c for c in self.media_items if is_welcome_cue(c)), None)
        if existing is not None:
            existing.name = built.name
            existing.path = built.path
            existing.type = built.type
            existing.on_end = built.on_end
            existing.source = built.source
            existing.cover_path = built.cover_path
            existing.is_missing = False
            # Reload on Preview / Program seamlessly if currently loaded
            if self.preview_deck.cue is not None and self.preview_deck.cue.id == existing.id:
                self.preview_deck.load(existing)
                if existing.type is MediaType.VIDEO:
                    self.preview_deck.play()
            if self.program_deck.cue is not None and self.program_deck.cue.id == existing.id:
                self.program_deck.load(existing)
                if existing.type is MediaType.VIDEO:
                    self.program_deck.play()
            self._mark_edited()
            self._notify()
            return existing

        if not insert_if_missing:
            return None

        old = list(self.media_items)
        self.media_items.insert(0, built)
        self.cue_filter = self.cue_filter.after(old, self.media_items)
        self._mark_edited()
        self._notify()
        return built

    def apply_welcome_config_async(
        self,
        cfg: WelcomeConfig | None = None,
        *,
        insert_if_missing: bool = False,
        on_progress: Callable[[float], None] | None = None,
        on_done: Callable[[MediaItem | None, str | None], None] | None = None,
    ) -> None:
        """Persist Welcome settings and render/update the Welcome cue (off UI thread if animated)."""
        active_cfg = cfg if cfg is not None else load_welcome_config(self.settings)
        save_welcome_config(self.settings, active_cfg)

        if not insert_if_missing and not self.has_welcome_cue():
            if on_done is not None:
                on_done(None, None)
            return

        self._welcome_req_seq += 1
        req_seq = self._welcome_req_seq

        def _worker() -> None:
            try:
                built = build_welcome_cue(active_cfg, self.library, on_progress=on_progress)
                if req_seq != self._welcome_req_seq:
                    return
                cue = self.upsert_welcome_cue(built, insert_if_missing=insert_if_missing)
                if on_done is not None:
                    on_done(cue, None)
            except Exception as exc:
                if req_seq != self._welcome_req_seq:
                    return
                if on_done is not None:
                    on_done(None, str(exc))

        threading.Thread(target=_worker, name="signalwin-welcome-render", daemon=True).start()

    def duplicate_cue(self, item_id: str) -> MediaItem | None:
        idx = self.index_of(item_id)
        if idx is None:
            return None
        src = self.media_items[idx]
        dup = MediaItem(
            name=f"{src.name} copy",
            path=src.path,
            type=src.type,
            on_end=src.on_end,
            hold_seconds=src.hold_seconds,
            end_fade=src.end_fade,
            loop_count=src.loop_count,
            after_loop=src.after_loop,
            is_missing=src.is_missing,
            camera_id=src.camera_id,
            screen=src.screen,
            source=src.source,
            remote=src.remote,
            start_seconds=src.start_seconds,
            start_is_auto=src.start_is_auto,
            end_seconds=src.end_seconds,
            cover_path=src.cover_path,
            slides=list(src.slides),
            hides_camera_box=src.hides_camera_box,
            countdown=src.countdown,
        )
        self.media_items.insert(idx + 1, dup)
        self._mark_edited()
        self._notify()
        return dup

    def remove_cues(self, ids: set[str]) -> None:
        if not ids:
            return
        old = list(self.media_items)
        self.media_items = [i for i in self.media_items if i.id not in ids]
        if self.preview_id in ids:
            self.preview_deck.clear()
        if self.current_id in ids:
            self.blackout()
        self.cue_filter = self.cue_filter.after(old, self.media_items)
        self._mark_edited()
        self._notify()

    def move_cue(self, from_idx: int, to_idx: int) -> None:
        if self.cue_filter is not CueFilter.ALL:
            return
        if not (0 <= from_idx < len(self.media_items) and 0 <= to_idx < len(self.media_items)):
            return
        if from_idx == to_idx:
            return
        item = self.media_items.pop(from_idx)
        self.media_items.insert(to_idx, item)
        self._mark_edited()
        self._notify()

    def index_of(self, item_id: str | None) -> int | None:
        if not item_id:
            return None
        for idx, item in enumerate(self.media_items):
            if item.id == item_id:
                return idx
        return None

    def item_by_id(self, item_id: str | None) -> MediaItem | None:
        idx = self.index_of(item_id)
        return self.media_items[idx] if idx is not None else None

    def refresh_missing(self) -> None:
        changed = False
        for item in self.media_items:
            if item.is_file_backed:
                missing = not item.path.is_file()
                if item.is_missing != missing:
                    item.is_missing = missing
                    changed = True
        if changed:
            self._notify()

    def update_end_action(
        self,
        item_id: str,
        action: EndAction | None = None,
        hold_seconds: float | None = None,
        end_fade: bool | None = None,
        loop_count: int | None = None,
        after_loop: EndAction | None = None,
    ) -> None:
        item = self.item_by_id(item_id)
        if item is None or item.is_live:
            return
        if action is not None and action.is_available(item.type):
            item.on_end = action
            if action is not EndAction.LOOP:
                item.loop_count = 0
                item.after_loop = EndAction.FREEZE
        if loop_count is not None and item.on_end is EndAction.LOOP:
            item.loop_count = max(0, min(999, int(loop_count)))
            if item.loop_count == 0:
                item.after_loop = EndAction.FREEZE
        if after_loop is not None and item.on_end is EndAction.LOOP and item.loop_count > 0:
            if after_loop is not EndAction.LOOP and after_loop.is_available(item.type):
                item.after_loop = after_loop

        eff_act = item.after_loop if (item.on_end is EndAction.LOOP and item.loop_count > 0) else item.on_end
        if not eff_act.can_wait:
            item.hold_seconds = 0.0
        elif hold_seconds is not None:
            item.hold_seconds = max(0.0, min(600.0, float(hold_seconds)))
        if not eff_act.can_fade:
            item.end_fade = False
        elif end_fade is not None:
            item.end_fade = bool(end_fade)

        # If currently live on Program, restart countdown cleanly without immediate jump
        if self.current_id == item.id and item.type is MediaType.IMAGE:
            self._cancel_hold_timer()
            if item.on_end.can_wait and item.hold_seconds > 0:
                self._schedule_end(item)
        self._mark_edited()
        self._notify()

    def apply_end_setting_to(self, source_item: MediaItem, scope: str) -> None:
        """Scope: 'all', 'pictures', 'videos', or 'defaults'."""
        if scope == "defaults":
            self.set_default_end(
                EndSpec(
                    action=source_item.on_end,
                    hold_seconds=source_item.hold_seconds,
                    fade=source_item.end_fade,
                    loop_count=source_item.loop_count if source_item.on_end is EndAction.LOOP else 0,
                    after_loop=(
                        source_item.after_loop
                        if (source_item.on_end is EndAction.LOOP and source_item.loop_count > 0)
                        else EndAction.FREEZE
                    ),
                )
            )
            return
        for item in self.media_items:
            if item.is_live:
                continue
            if scope == "pictures" and item.type is not MediaType.IMAGE:
                continue
            if scope == "videos" and item.type is not MediaType.VIDEO:
                continue
            if source_item.on_end.is_available(item.type):
                item.on_end = source_item.on_end
                item.loop_count = source_item.loop_count if item.on_end is EndAction.LOOP else 0
                item.after_loop = (
                    source_item.after_loop
                    if (item.on_end is EndAction.LOOP and item.loop_count > 0)
                    else EndAction.FREEZE
                )
                eff = item.after_loop if (item.on_end is EndAction.LOOP and item.loop_count > 0) else item.on_end
                item.hold_seconds = source_item.hold_seconds if eff.can_wait else 0.0
                item.end_fade = source_item.end_fade if eff.can_fade else False
        self._mark_edited()
        self._notify()

    def skip_opening_black(self, item: MediaItem, auto: bool = False) -> None:
        if item.type is not MediaType.VIDEO or item.is_audio or item.is_missing:
            return

        def _work() -> None:
            t = start_time_skipping_black(item.path)
            if t > 0.05:
                item.start_seconds = round(t, 2)
                item.start_is_auto = auto
                self._mark_edited()
                self._notify()

        threading.Thread(target=_work, daemon=True).start()

    def auto_skip_pending(self) -> None:
        if not self.auto_skip_black:
            return
        for item in list(self.media_items):
            if (
                item.type is MediaType.VIDEO
                and not item.is_audio
                and not item.is_missing
                and not item.is_countdown
                and not is_welcome_cue(item)
                and item.start_seconds == 0.0
            ):
                self.skip_opening_black(item, auto=True)

    # --- Switching Mechanics ---

    def choose(self, item: MediaItem) -> None:
        if self.switcher_mode:
            self.stage(item)
        else:
            self.play_item(item)

    def choose_camera(self, cam_id: str) -> None:
        dev = self.hub.device_by_id(cam_id)
        name = dev.name if dev else "Camera"
        cue = MediaItem(name=name, path=Path("/"), type=MediaType.CAMERA, camera_id=cam_id)
        self.choose(cue)

    def send_camera(self, cam_id: str, to_program: bool) -> None:
        dev = self.hub.device_by_id(cam_id)
        name = dev.name if dev else "Camera"
        cue = MediaItem(name=name, path=Path("/"), type=MediaType.CAMERA, camera_id=cam_id)
        if to_program:
            self.play_item(cue)
        else:
            self.stage(cue)

    def stage(self, item: MediaItem) -> bool:
        self.complete_transition_now()
        if item.is_file_backed and not item.path.is_file():
            self.notice = f"“{item.name}” is missing or hasn’t been downloaded yet."
            self._notify()
            return False
        if item.type is MediaType.VIDEO and not item.is_countdown and not is_playable(item.path):
            self.notice = f"“{item.name}” can’t be played."
            self._notify()
            return False
        self.notice = None
        ok = self.preview_deck.load(item)
        if ok and is_welcome_cue(item) and item.type is MediaType.VIDEO:
            self.preview_deck.play()
        self.apply_audio_routing()
        self._notify()
        return ok

    def play_item(self, item: MediaItem, transition: SwitchTransition = SwitchTransition.CUT) -> bool:
        if not self.stage(item):
            return False
        return self.take(transition)

    def take(self, transition: SwitchTransition = SwitchTransition.CUT) -> bool:
        self.complete_transition_now()
        incoming_cue = self.preview_deck.cue
        if incoming_cue is None or self.preview_deck.load_failed:
            return False

        self._cancel_hold_timer()
        self.camera_box.layout.take()

        outgoing = self.program_deck
        incoming = self.preview_deck
        outgoing_cue = outgoing.cue

        # Swap A/B decks
        self.program_deck = incoming
        self.preview_deck = outgoing
        incoming.loop_completed = 0
        self.program_takes += 1
        self.idle.set_cue_active(True)

        fade_sec = self.fade_duration if transition is SwitchTransition.FADE else 0.0
        incoming.look.layer = 1
        outgoing.look.layer = 0

        if fade_sec <= 0.01:
            incoming.look.opacity = 1.0
            incoming.set_fade_gain(1.0)
            outgoing.clear()
            self.fading_out_deck = None
            self.is_transitioning = False
            self.fading_to_black = False
            self.apply_audio_routing()
            if incoming_cue.type is MediaType.VIDEO:
                incoming.play()
            elif incoming_cue.type is MediaType.IMAGE and incoming_cue.on_end.can_wait and incoming_cue.hold_seconds > 0:
                self._schedule_end(incoming_cue)
            self._stage_after_cut(incoming_cue, outgoing_cue)
            self._notify()
            return True

        # Smooth 60Hz dissolve fade
        defer_play = self.play_after_fade and incoming_cue.type is MediaType.VIDEO
        self.fading_out_deck = outgoing
        self.is_transitioning = True
        self.fading_to_black = False
        incoming.look.opacity = 0.001
        incoming.set_fade_gain(0.0)
        self.apply_audio_routing()
        if not defer_play and incoming_cue.type is MediaType.VIDEO:
            incoming.play()

        self._transition_cancel.clear()

        def _fade_worker() -> None:
            t0 = time.monotonic()
            while not self._transition_cancel.is_set():
                frac = min(1.0, (time.monotonic() - t0) / fade_sec)
                incoming.look.opacity = max(0.001, frac)
                incoming.set_fade_gain(frac)
                outgoing.set_fade_gain(1.0 - frac)
                self._deck_zoom_source(incoming).content_gain = frac
                self._deck_zoom_source(outgoing).content_gain = 1.0 - frac
                if frac >= 1.0:
                    break
                time.sleep(0.016)
            if self._transition_cancel.is_set():
                return
            incoming.look.opacity = 1.0
            incoming.set_fade_gain(1.0)
            outgoing.clear()
            self.fading_out_deck = None
            self.is_transitioning = False
            self.apply_audio_routing()
            if defer_play and incoming_cue.type is MediaType.VIDEO:
                incoming.play()
            elif incoming_cue.type is MediaType.IMAGE and incoming_cue.on_end.can_wait and incoming_cue.hold_seconds > 0:
                self._schedule_end(incoming_cue)
            self._stage_after_cut(incoming_cue, outgoing_cue)
            self._notify()

        self._transition_thread = threading.Thread(target=_fade_worker, daemon=True)
        self._transition_thread.start()
        self._notify()
        return True

    def complete_transition_now(self) -> None:
        if not self.is_transitioning:
            return
        self._transition_cancel.set()
        t = self._transition_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=0.3)
        self._transition_thread = None
        if self.fading_to_black:
            self.fading_to_black = False
            self.is_transitioning = False
            self.program_deck.clear()
            self.idle.set_cue_active(False)
            self.apply_audio_routing()
            return
        self.program_deck.look.opacity = 1.0
        self.program_deck.set_fade_gain(1.0)
        if self.fading_out_deck is not None:
            self.fading_out_deck.clear()
            self.fading_out_deck = None
        self.is_transitioning = False
        self.apply_audio_routing()

    def fade_out(self, seconds: float | None = None) -> None:
        if self.current_id is None:
            return
        if self.is_transitioning and self.fading_to_black:
            # Pressing TO BLACK again during fade jumps to idle immediately
            self.blackout()
            return
        self.complete_transition_now()
        self._cancel_hold_timer()
        dur = self.fade_duration if seconds is None else seconds
        if dur <= 0.01:
            self.blackout()
            return

        deck = self.program_deck
        self.is_transitioning = True
        self.fading_to_black = True
        self._transition_cancel.clear()

        def _worker() -> None:
            t0 = time.monotonic()
            while not self._transition_cancel.is_set():
                frac = min(1.0, (time.monotonic() - t0) / dur)
                rem = 1.0 - frac
                deck.look.opacity = rem
                deck.set_fade_gain(rem)
                self._deck_zoom_source(deck).content_gain = rem
                if frac >= 1.0:
                    break
                time.sleep(0.016)
            if self._transition_cancel.is_set():
                return
            self.is_transitioning = False
            self.fading_to_black = False
            deck.clear()
            self.idle.set_cue_active(False)
            self.apply_audio_routing()
            self._notify()

        self._transition_thread = threading.Thread(target=_worker, daemon=True)
        self._transition_thread.start()
        self._notify()

    def blackout(self) -> None:
        was_take_fade = self.is_transitioning and not self.fading_to_black
        self._transition_cancel.set()
        t = self._transition_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=0.3)
        self._transition_thread = None
        self._cancel_hold_timer()
        self.is_transitioning = False
        self.fading_to_black = False
        self.program_deck.clear()
        if was_take_fade and self.fading_out_deck is not None:
            self.fading_out_deck.clear()
        self.fading_out_deck = None
        self.idle.set_cue_active(False)
        self.apply_audio_routing()
        self._notify()

    def idle_screen_command(self) -> None:
        if self.large_view is not None:
            self.large_view = None
            self._notify()
            return
        self.blackout()

    def play_pause(self) -> None:
        if self.program_deck.cue is None:
            if self.preview_deck.cue is not None:
                self.take(SwitchTransition.CUT)
            elif self.media_items:
                self.play_item(self.media_items[0])
            return
        if self.program_deck.is_playing:
            self.program_deck.pause()
        else:
            self.program_deck.play()
        self._notify()

    def check_preview(self) -> None:
        if not self.can_check_preview:
            return
        if self.preview_deck.is_playing:
            self.preview_deck.pause()
        else:
            self.preview_deck.play()
        self._notify()

    def stop(self) -> None:
        self.blackout()

    def next_cue(self) -> None:
        if not self.media_items:
            return
        idx = self.index_of(self.current_id)
        nxt = 0 if idx is None else (idx + 1)
        if nxt < len(self.media_items):
            self.play_item(self.media_items[nxt])

    def previous_cue(self) -> None:
        if not self.media_items:
            return
        idx = self.index_of(self.current_id)
        prv = 0 if idx is None else max(0, idx - 1)
        self.play_item(self.media_items[prv])

    def stage_next(self) -> None:
        if not self.media_items:
            return
        idx = self.index_of(self.preview_id)
        if idx is None:
            idx = self.index_of(self.current_id)
        nxt = 0 if idx is None else min(len(self.media_items) - 1, idx + 1)
        self.stage(self.media_items[nxt])

    def stage_previous(self) -> None:
        if not self.media_items:
            return
        idx = self.index_of(self.preview_id)
        if idx is None:
            idx = self.index_of(self.current_id)
        prv = 0 if idx is None else max(0, idx - 1)
        self.stage(self.media_items[prv])

    def _stage_after_cut(self, live_cue: MediaItem, outgoing_cue: MediaItem | None) -> None:
        if self.after_cut is PreviewAfterCut.NOTHING:
            return
        if self.after_cut is PreviewAfterCut.PREVIOUS_SOURCE:
            if outgoing_cue is not None:
                self.preview_deck.load(outgoing_cue)
            return
        if self.after_cut is PreviewAfterCut.SMART:
            if outgoing_cue is not None and outgoing_cue.type is MediaType.CAMERA:
                self.preview_deck.load(outgoing_cue)
                return
        # SMART fallback or NEXT_CUE
        idx = self.index_of(live_cue.id)
        if idx is not None and idx + 1 < len(self.media_items):
            nxt = self.media_items[idx + 1]
            if not nxt.is_missing:
                self.preview_deck.load(nxt)

    # --- End-of-cue Automation ---

    def _cancel_hold_timer(self) -> None:
        t = self._hold_timer
        self._hold_timer = None
        if t is not None:
            t.cancel()

    def _on_deck_ended(self, deck: Deck) -> None:
        if deck.cue is None:
            return
        cue = deck.cue
        if cue.on_end is EndAction.LOOP:
            limit = int(cue.loop_count or 0)
            if limit <= 0:
                deck.seek(cue.start_seconds)
                deck.play()
                return
            deck.loop_completed += 1
            if deck.loop_completed < limit:
                deck.seek(cue.start_seconds)
                deck.play()
                return
            # Completed all N plays — reset counter and run any follow-up transition on Program
            deck.loop_completed = 0
            if deck is self.program_deck and cue.after_loop not in (EndAction.FREEZE, EndAction.LOOP):
                self._schedule_end(cue, override_action=cue.after_loop)
            return
        if deck is not self.program_deck:
            return
        if cue.on_end is EndAction.FREEZE:
            return
        self._schedule_end(cue)

    def _schedule_end(self, cue: MediaItem, override_action: EndAction | None = None) -> None:
        self._cancel_hold_timer()
        effective_act = override_action if override_action is not None else cue.on_end
        wait = cue.hold_seconds if effective_act.can_wait else 0.0
        cue_id = cue.id

        def _fire() -> None:
            if self.current_id != cue_id:
                return
            live = self.item_by_id(cue_id) or cue
            act = override_action if override_action is not None else live.on_end
            trans = SwitchTransition.FADE if live.end_fade else SwitchTransition.CUT
            if act is EndAction.STOP:
                if live.end_fade:
                    fade_s = live.countdown.fade_duration if live.countdown is not None else None
                    self.fade_out(seconds=fade_s)
                else:
                    self.blackout()
            elif act is EndAction.NEXT:
                idx = self.index_of(live.id)
                if idx is not None and idx + 1 < len(self.media_items):
                    self.play_item(self.media_items[idx + 1], transition=trans)
            elif act is EndAction.CAMERA:
                cam_id = self.resolved_main_camera_id()
                if cam_id:
                    dev = self.hub.device_by_id(cam_id)
                    cam_cue = MediaItem(
                        name=dev.name if dev else "Main Camera",
                        path=Path("/"),
                        type=MediaType.CAMERA,
                        camera_id=cam_id,
                    )
                    self.play_item(cam_cue, transition=trans)

        if wait <= 0.01:
            _fire()
        else:
            timer = threading.Timer(wait, _fire)
            timer.daemon = True
            self._hold_timer = timer
            timer.start()

    def _on_deck_failure(self, deck: Deck, failure: DeckFailure) -> None:
        name = deck.cue.name if deck.cue else "Media"
        if failure is DeckFailure.UNPLAYABLE:
            self.notice = f"“{name}” couldn’t be played."
        else:
            self.notice = f"“{name}” stopped playing unexpectedly."
        self._notify()

    # --- Save / Open / Autosave / Cue Pack ---

    @property
    def autosave_path(self) -> Path:
        return self.library.root / "autosave.signalvue"

    def _mark_edited(self) -> None:
        self.has_unsaved_changes = True
        self._schedule_autosave()

    def _schedule_autosave(self) -> None:
        if self._autosave_timer is not None:
            self._autosave_timer.cancel()
        t = threading.Timer(0.3, self.flush_autosave)
        t.daemon = True
        self._autosave_timer = t
        t.start()

    def flush_autosave(self) -> None:
        if self._earlier_autosave_at_risk:
            return
        try:
            cf = CueFile(
                scaling=self.scaling_mode,
                cues=[CueFileEntry.from_item(i) for i in self.media_items],
                source_path=str(self.list_url) if self.list_url else None,
                unsaved=self.has_unsaved_changes,
            )
            tmp = self.autosave_path.with_suffix(".tmp")
            tmp.write_text(cf.dumps(), encoding="utf-8")
            os.replace(tmp, self.autosave_path)
        except Exception:
            pass

    def restore_autosave(self) -> None:
        if not self.autosave_path.is_file():
            return
        try:
            cf = CueFile.loads(self.autosave_path.read_text(encoding="utf-8"))
            self.media_items = [e.to_item() for e in cf.cues]
            self.scaling_mode = cf.scaling
            if cf.source_path:
                self.list_url = Path(cf.source_path)
                self.list_name = self.list_url.stem
            self.has_unsaved_changes = bool(cf.unsaved)
            self._notify()
        except Exception as exc:
            # Protect unreadable or newer-version autosave by setting it aside
            aside = self.library.root / f"autosave-unreadable-{int(time.time())}.signalvue"
            try:
                os.replace(self.autosave_path, aside)
                self.notice = f"Previous autosave couldn’t be read ({exc}) and was preserved at {aside.name}."
            except Exception:
                self._earlier_autosave_at_risk = True
                self.notice = f"Previous autosave couldn’t be read ({exc}). Autosave paused to protect it."

    def new_list(self) -> None:
        self.blackout()
        self.preview_deck.clear()
        self.media_items = []
        self.cue_filter = CueFilter.ALL
        self.list_name = ""
        self.list_url = None
        self.has_unsaved_changes = False
        self.notice = None
        self.flush_autosave()
        self._notify()

    def save_list(self, destination: Path | None = None) -> Path:
        target = destination or self.list_url
        if target is None:
            raise ValueError("No destination path specified.")
        if target.suffix.lower() != ".signalvue":
            target = target.with_suffix(".signalvue")
        cf = CueFile(
            scaling=self.scaling_mode,
            cues=[CueFileEntry.from_item(i) for i in self.media_items],
        )
        tmp = target.with_suffix(".tmp")
        tmp.write_text(cf.dumps(), encoding="utf-8")
        os.replace(tmp, target)
        self.list_url = target
        self.list_name = target.stem
        self.has_unsaved_changes = False
        self.flush_autosave()
        self._notify()
        return target

    def open_list(self, path: Path) -> None:
        cf = CueFile.loads(path.read_text(encoding="utf-8"))
        self.blackout()
        self.preview_deck.clear()
        self.media_items = [e.to_item() for e in cf.cues]
        self.scaling_mode = cf.scaling
        self.cue_filter = CueFilter.ALL
        self.list_url = path
        self.list_name = path.stem
        self.has_unsaved_changes = False
        self.notice = None
        self.flush_autosave()
        self._notify()

    def export_cue_pack(self, destination: Path) -> tuple[Path, bool]:
        """Bundle cue list + all referenced media into a .signalvuepack ZIP archive.

        Returns (path, contains_jw_media).
        """
        if destination.suffix.lower() != ".signalvuepack":
            destination = destination.with_suffix(".signalvuepack")
        self.is_exporting = True
        self._notify()
        contains_jw = False
        pack_root = destination.stem
        try:
            entries: list[CueFileEntry] = []
            files_to_zip: list[tuple[Path, str]] = []
            for idx, item in enumerate(self.media_items, start=1):
                if item.remote is not None or item.is_scripture or item.source in ("Study Bible", "Songbook", "jw.org"):
                    contains_jw = True
                entry = CueFileEntry.from_item(item)
                if item.is_file_backed and item.path.is_file():
                    rel = f"Media/{idx}-{item.path.name}"
                    files_to_zip.append((item.path, f"{pack_root}/{rel}"))
                    entry.path = rel
                if item.cover_path and item.cover_path.is_file():
                    rel_cov = f"Media/{idx}-cover-{item.cover_path.name}"
                    files_to_zip.append((item.cover_path, f"{pack_root}/{rel_cov}"))
                    entry.cover = rel_cov
                if item.slides:
                    packed_slides: list[CueFileSlide] = []
                    for j, sl in enumerate(item.slides, start=1):
                        if sl.path.is_file():
                            rel_sl = f"Media/{idx}-slide{j}-{sl.path.name}"
                            files_to_zip.append((sl.path, f"{pack_root}/{rel_sl}"))
                            packed_slides.append(CueFileSlide(start=sl.start, path=rel_sl))
                    entry.slides = packed_slides or None
                entries.append(entry)

            cf = CueFile(scaling=self.scaling_mode, cues=entries)
            tmp = destination.with_suffix(".tmp")
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(f"{pack_root}/cues.signalvue", cf.dumps())
                for src, arcname in files_to_zip:
                    zf.write(src, arcname)
            os.replace(tmp, destination)
            return (destination, contains_jw)
        finally:
            self.is_exporting = False
            self._notify()

    def open_cue_pack(self, pack_path: Path) -> None:
        """Safely unpack and open a .signalvuepack archive with strict path confinement."""
        LibraryUse.begin_writing()
        staged = self.library.staging(self.library.packs_folder)
        try:
            with zipfile.ZipFile(pack_path, "r") as zf:
                # Reject path traversal and excessive size (>16 GiB)
                total = 0
                for info in zf.infolist():
                    if info.filename.startswith("/") or ".." in Path(info.filename).parts:
                        raise ValueError(f"Unsafe path in cue pack: {info.filename}")
                    total += info.file_size
                    if total > (16 << 30):
                        raise ValueError("Cue pack exceeds maximum safe size.")
                zf.extractall(staged)

            cues_file = next(staged.rglob("cues.signalvue"), None)
            if cues_file is None:
                raise ValueError("Cue pack does not contain cues.signalvue.")

            pack_name = pack_path.stem
            installed = self.library.install(staged, self.library.packs_folder, pack_name)
            cues_file = next(installed.rglob("cues.signalvue"), None)
            if cues_file is None:
                raise ValueError("Cue pack missing cues.signalvue after install.")
            base_dir = cues_file.parent

            cf = CueFile.loads(cues_file.read_text(encoding="utf-8"))
            items: list[MediaItem] = []
            for entry in cf.cues:
                if entry.type not in (MediaType.CAMERA, MediaType.SCREEN) and entry.countdown is None:
                    safe = MediaLibrary.safe_pack_file(entry.path, base_dir)
                    entry.path = str(safe) if safe else ""
                if entry.cover:
                    safe_cov = MediaLibrary.safe_pack_file(entry.cover, base_dir)
                    entry.cover = str(safe_cov) if safe_cov else None
                if entry.slides:
                    confined_slides: list[CueFileSlide] = []
                    for sl in entry.slides:
                        safe_sl = MediaLibrary.safe_pack_file(sl.path, base_dir)
                        if safe_sl:
                            confined_slides.append(CueFileSlide(start=sl.start, path=str(safe_sl)))
                    entry.slides = confined_slides or None
                items.append(entry.to_item())

            self.blackout()
            self.preview_deck.clear()
            self.media_items = items
            self.scaling_mode = cf.scaling
            self.cue_filter = CueFilter.ALL
            self.list_url = None
            self.list_name = pack_name
            self.has_unsaved_changes = False
            self.flush_autosave()
            self._notify()
        except Exception:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        finally:
            LibraryUse.end_writing()

    def files_in_use(self) -> list[Path]:
        paths: list[Path] = list(self.idle.extra_used_files())
        for item in self.media_items:
            if item.is_file_backed and item.path.is_file():
                paths.append(item.path)
            if item.cover_path and item.cover_path.is_file():
                paths.append(item.cover_path)
            for sl in item.slides:
                if sl.path.is_file():
                    paths.append(sl.path)
        for deck in (self.deck_a, self.deck_b):
            if deck.cue and deck.cue.is_file_backed and deck.cue.path.is_file():
                paths.append(deck.cue.path)
        return paths

    def copy_list_files_in(self) -> int:
        copied = 0
        LibraryUse.begin_writing()
        try:
            for item in self.media_items:
                if item.is_file_backed and item.path.is_file() and not self.library.contains(item.path):
                    item.path = self.library.copy_in(item.path)
                    copied += 1
        finally:
            LibraryUse.end_writing()
        if copied:
            self._mark_edited()
            self._notify()
        return copied

    def shutdown(self) -> None:
        self._cancel_hold_timer()
        self.flush_autosave()
        self.blackout()
        self.preview_deck.clear()
        self.program_audio.stop()
        self.preview_audio.stop()
        self.zoom.stop()
        self.mic.stop()
        self.system_sound.stop()
        self.idle.shutdown()
        self.multiview.shutdown()
        self.hub.shutdown()

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass

    def _notify_audio(self) -> None:
        for cb in list(self.on_audio_change):
            try:
                cb()
            except Exception:
                pass
