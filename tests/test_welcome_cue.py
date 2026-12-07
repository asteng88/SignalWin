"""Tests for Congregation settings, 5 dreamlike Welcome backgrounds, static & animated Welcome cues."""

from __future__ import annotations

import math
import time
from pathlib import Path

import numpy as np

from signalwin.core.media_library import MediaLibrary
from signalwin.core.media_manager import MediaManager, SwitchTransition
from signalwin.core.settings_store import SettingsStore
from signalwin.core.video_probe import is_playable, probe_duration
from signalwin.core.welcome_cue import (
    WELCOME_BACKGROUNDS,
    WelcomeAnimator,
    WelcomeConfig,
    build_welcome_cue,
    is_welcome_cue,
    load_welcome_config,
    render_welcome_image,
    render_welcome_video,
    save_welcome_config,
    welcome_background_path,
)
from signalwin.models.media_item import EndAction, MediaItem, MediaType


def test_five_dreamlike_backgrounds_bundled_and_persist_config(tmp_path: Path) -> None:
    assert len(WELCOME_BACKGROUNDS) == 5
    for bg in WELCOME_BACKGROUNDS:
        p = welcome_background_path(bg.key)
        assert p.is_file(), f"Missing bundled Welcome background: {p}"

    settings = SettingsStore(tmp_path / "settings.json")
    cfg = WelcomeConfig(congregation="Oakridge Congregation", background="twilight_aurora", animated=False)
    save_welcome_config(settings, cfg)

    # Re-open settings store from disk to verify persistence across restarts
    reloaded = load_welcome_config(SettingsStore(tmp_path / "settings.json"))
    assert reloaded.congregation == "Oakridge Congregation"
    assert reloaded.background == "twilight_aurora"
    assert reloaded.animated is False


def test_welcome_static_and_animated_render_and_upsert(tmp_path: Path) -> None:
    settings = SettingsStore(tmp_path / "settings.json")
    lib = MediaLibrary(tmp_path / "lib")

    # 1. Static Welcome cue
    static_cfg = WelcomeConfig(congregation="Northside Congregation", background="golden_meadow", animated=False)
    img = render_welcome_image(static_cfg, size=(640, 360))
    assert img.size == (640, 360)

    static_cue = build_welcome_cue(static_cfg, lib)
    assert is_welcome_cue(static_cue)
    assert static_cue.type is MediaType.IMAGE
    assert static_cue.on_end is EndAction.FREEZE
    assert "Northside Congregation" in static_cue.name
    assert static_cue.path.is_file()

    # 2. Animated looping Welcome cue (fast short loop test)
    anim_cfg = WelcomeConfig(congregation="Northside Congregation", background="blossom_breeze", animated=True)
    vid_path = tmp_path / "welcome_anim.mp4"
    t0 = time.monotonic()
    render_welcome_video(anim_cfg, vid_path, size=(640, 360), fps=24, duration_s=1.0)
    elapsed = time.monotonic() - t0
    assert vid_path.is_file()
    assert is_playable(vid_path)
    assert 0.8 <= probe_duration(vid_path) <= 1.3
    assert elapsed < 10.0

    # 3. Upsert into MediaManager updates existing Welcome cue in place
    mm = MediaManager(settings=settings, library=lib, enable_audio_streams=False, auto_discover_cameras=False)
    try:
        inserted = mm.upsert_welcome_cue(static_cue, insert_if_missing=True)
        assert inserted is not None
        assert len(mm.media_items) == 1
        cid = inserted.id

        updated_cfg = WelcomeConfig(congregation="Westview Congregation", background="sunlit_brook", animated=False)
        updated_cue = build_welcome_cue(updated_cfg, lib)
        res = mm.upsert_welcome_cue(updated_cue, insert_if_missing=False)
        assert res is not None and res.id == cid
        assert len(mm.media_items) == 1
        assert "Westview Congregation" in mm.media_items[0].name
    finally:
        mm.shutdown()


def test_animated_welcome_plays_and_loops_across_all_presets(tmp_path: Path) -> None:
    # Verify all 5 dreamlike presets produce visible motion in WelcomeAnimator
    for bg in WELCOME_BACKGROUNDS:
        cfg = WelcomeConfig(congregation="Oakridge Congregation", background=bg.key, animated=True)
        anim = WelcomeAnimator(cfg, (320, 180))
        f0 = anim.frame_rgb(0.0)
        f1 = anim.frame_rgb(math.pi * 0.5)
        diff = float(np.abs(f0.astype(np.float32) - f1.astype(np.float32)).mean())
        assert diff > 2.0, f"Preset {bg.key} motion too subtle: mean diff={diff:.2f}"

    # Render a real 1.0s animated Welcome MP4 and verify Deck + MediaManager play and seamlessly loop it
    vid_path = tmp_path / "welcome_loop_test.mp4"
    cfg = WelcomeConfig(congregation="Oakridge Congregation", background="golden_meadow", animated=True)
    render_welcome_video(cfg, vid_path, size=(480, 270), fps=24, duration_s=1.0)

    settings = SettingsStore(tmp_path / "settings.json")
    lib = MediaLibrary(tmp_path / "lib")
    mm = MediaManager(settings=settings, library=lib, enable_audio_streams=False, auto_discover_cameras=False)
    try:
        cue = MediaItem(
            name="Welcome — Oakridge Congregation",
            path=vid_path,
            type=MediaType.VIDEO,
            on_end=EndAction.LOOP,
            source="Welcome",
        )
        assert mm.stage(cue) is True
        time.sleep(0.25)
        assert mm.preview_deck.failure is None
        assert mm.preview_deck.is_playing is True
        pvw_f1 = mm.preview_deck.current_frame()
        assert pvw_f1 is not None

        assert mm.take(SwitchTransition.CUT) is True
        time.sleep(0.2)
        pgm_f1 = mm.program_deck.current_frame()
        assert pgm_f1 is not None
        pgm_f1_copy = pgm_f1.copy()
        t_start = mm.program_deck.clock.current_time
        assert mm.program_deck.is_playing is True
        assert mm.program_deck.failure is None

        # Wait past the 1.0s duration to verify seamless looping without stopping
        time.sleep(1.1)
        pgm_f2 = mm.program_deck.current_frame()
        assert pgm_f2 is not None
        assert mm.program_deck.is_playing is True
        assert mm.program_deck.failure is None
        frame_diff = float(np.abs(pgm_f1_copy.astype(np.float32) - pgm_f2.astype(np.float32)).mean())
        assert frame_diff > 1.0 or mm.program_deck.clock.current_time != t_start
    finally:
        mm.shutdown()


def test_loop_n_times_stops_after_exact_count_and_roundtrips(tmp_path: Path) -> None:
    from signalwin.models.cue_file import CueFile, CueFileEntry

    # Render a tiny 0.5s clip so 2 loops finish in ~1.0s
    vid_path = tmp_path / "short_loop.mp4"
    cfg = WelcomeConfig(congregation="Test", background="golden_meadow", animated=True)
    render_welcome_video(cfg, vid_path, size=(320, 180), fps=24, duration_s=0.5)

    settings = SettingsStore(tmp_path / "settings.json")
    lib = MediaLibrary(tmp_path / "lib")
    mm = MediaManager(settings=settings, library=lib, enable_audio_streams=False, auto_discover_cameras=False)
    try:
        cue = MediaItem(
            name="Short Loop",
            path=vid_path,
            type=MediaType.VIDEO,
            on_end=EndAction.LOOP,
            loop_count=2,
        )
        mm.add_cues([cue], apply_defaults=False)

        # Verify CueFile JSON roundtrip preserves loop_count=2
        raw = CueFile(cues=[CueFileEntry.from_item(cue)]).dumps()
        restored = CueFile.loads(raw).cues[0].to_item()
        assert restored.on_end is EndAction.LOOP
        assert restored.loop_count == 2

        # Track how many times _on_deck_ended fires on Program deck
        end_hits = [0]
        orig_on_ended = mm.program_deck.on_ended

        def _counting_end(deck) -> None:
            if deck is mm.program_deck:
                end_hits[0] += 1
            if orig_on_ended:
                orig_on_ended(deck)

        mm.deck_a.on_ended = _counting_end
        mm.deck_b.on_ended = _counting_end

        assert mm.play_item(cue, SwitchTransition.CUT) is True
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if end_hits[0] >= 2 and not mm.program_deck.is_playing:
                break
            time.sleep(0.04)

        assert end_hits[0] == 2, f"Expected exactly 2 plays before stopping, got {end_hits[0]}"
        assert mm.program_deck.is_playing is False

        # Now chain a follow-up transition: Loop 2 times -> Cut to Next Cue (Cue 2)
        cue2_img = tmp_path / "cue2.png"
        render_welcome_image(WelcomeConfig(congregation="Cue 2", background="misty_valley", animated=False), size=(320, 180)).save(cue2_img)
        cue2 = MediaItem(name="Cue 2", path=cue2_img, type=MediaType.IMAGE)
        mm.add_cues([cue2], apply_defaults=False)
        mm.update_end_action(cue.id, action=EndAction.LOOP, loop_count=2, after_loop=EndAction.NEXT, end_fade=False)

        # Verify CueFile JSON roundtrip preserves loopCount + afterLoop
        raw2 = CueFile(cues=[CueFileEntry.from_item(cue)]).dumps()
        restored2 = CueFile.loads(raw2).cues[0].to_item()
        assert restored2.on_end is EndAction.LOOP
        assert restored2.loop_count == 2
        assert restored2.after_loop is EndAction.NEXT

        # Play Cue 1 live -> should loop twice and automatically advance to Cue 2!
        end_hits[0] = 0
        assert mm.play_item(cue, SwitchTransition.CUT) is True
        deadline2 = time.monotonic() + 4.5
        while time.monotonic() < deadline2:
            if mm.current_id == cue2.id:
                break
            time.sleep(0.04)

        assert mm.current_id == cue2.id, f"Expected auto-transition to Cue 2 after 2 loops, still on {mm.current_id}"
        assert end_hits[0] == 2
    finally:
        mm.shutdown()
