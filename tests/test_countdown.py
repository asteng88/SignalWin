"""Tests for CountdownSpec, 6-style CountdownRenderer, Deck real-time countdown & Fade-to-Black, and CountdownDialog."""

from __future__ import annotations

import time
import tkinter as tk
from pathlib import Path

import numpy as np

from signalwin.core.countdown_renderer import CountdownRenderer, build_countdown_cue
from signalwin.core.media_library import MediaLibrary
from signalwin.core.media_manager import MediaManager, SwitchTransition
from signalwin.core.settings_store import SettingsStore
from signalwin.models.countdown import CountdownSpec, CountdownStyle, CountdownTheme
from signalwin.models.cue_file import CueFile, CueFileEntry
from signalwin.models.media_item import EndAction, MediaType
from signalwin.ui.countdown_dialog import CountdownDialog


def test_all_six_countdown_styles_render_and_advance() -> None:
    for style in CountdownStyle:
        spec = CountdownSpec(
            duration_seconds=120.0,
            style=style,
            theme=CountdownTheme.STUDIO_BLUE,
            title="Program Begins In",
            background="theme",
        )
        renderer = CountdownRenderer(spec, size=(480, 270))
        f_start = renderer.render_frame(120.0)
        f_mid = renderer.render_frame(65.4)
        f_end = renderer.render_frame(0.0)
        assert f_start.shape == (270, 480, 3)
        assert f_mid.shape == (270, 480, 3)
        assert f_end.shape == (270, 480, 3)
        diff = float(np.abs(f_start.astype(np.float32) - f_mid.astype(np.float32)).mean())
        assert diff > 0.2, f"Style {style.value} did not visually change between 2:00 and 1:05"

    # Also verify Welcome dreamlike background backdrop works behind a countdown
    spec_bg = CountdownSpec(
        duration_seconds=60.0,
        style=CountdownStyle.MODERN,
        theme=CountdownTheme.WARM_GOLD,
        background="golden_meadow",
    )
    f_bg = CountdownRenderer(spec_bg, size=(480, 270)).render_frame(45.0)
    assert f_bg.shape == (270, 480, 3)


def test_countdown_cue_file_roundtrip(tmp_path: Path) -> None:
    lib = MediaLibrary(tmp_path / "lib")
    spec = CountdownSpec(
        duration_seconds=300.0,
        style=CountdownStyle.CHRONOGRAPH,
        theme=CountdownTheme.WARM_GOLD,
        title="Meeting Starts Soon",
        background="twilight_aurora",
        warn_final_ten=True,
        fade_to_black=True,
        fade_duration=2.0,
    )
    cue = build_countdown_cue(spec, lib)
    assert cue.is_countdown is True
    assert cue.is_file_backed is False
    assert cue.is_missing is False
    assert cue.type is MediaType.VIDEO
    assert cue.on_end is EndAction.STOP
    assert cue.end_fade is True
    assert cue.cover_path is not None and cue.cover_path.is_file()

    raw = CueFile(cues=[CueFileEntry.from_item(cue)]).dumps()
    restored = CueFile.loads(raw).cues[0].to_item()
    assert restored.is_countdown is True
    assert restored.is_missing is False
    assert restored.countdown == spec
    assert restored.on_end is EndAction.STOP
    assert restored.end_fade is True


def test_countdown_live_playback_and_auto_fade_to_black(tmp_path: Path) -> None:
    settings = SettingsStore(tmp_path / "settings.json")
    lib = MediaLibrary(tmp_path / "lib")
    mm = MediaManager(settings=settings, library=lib, enable_audio_streams=False, auto_discover_cameras=False)
    try:
        spec = CountdownSpec(
            duration_seconds=1.1,
            style=CountdownStyle.MODERN,
            theme=CountdownTheme.STUDIO_BLUE,
            title="Test",
            fade_to_black=True,
            fade_duration=0.35,
        )
        cue = mm.add_countdown_cue(spec)
        assert mm.stage(cue) is True
        time.sleep(0.15)
        assert mm.preview_deck.current_frame() is not None
        assert mm.preview_deck.failure is None

        assert mm.take(SwitchTransition.CUT) is True
        # Wait until live 720p countdown worker has rendered its first HD frame
        f1 = None
        for _ in range(40):
            cur = mm.program_deck.current_frame()
            if cur is not None and cur.shape == (720, 1280, 3):
                f1 = cur
                break
            time.sleep(0.03)
        assert mm.program_deck.is_playing is True
        assert f1 is not None and f1.shape == (720, 1280, 3)
        f1_copy = f1.copy()

        # Wait partway through countdown and verify live frame updates
        time.sleep(0.45)
        f2 = mm.program_deck.current_frame()
        assert f2 is not None and f2.shape == (720, 1280, 3)
        assert float(np.abs(f1_copy.astype(np.float32) - f2.astype(np.float32)).mean()) > 0.1

        # Wait past duration + brief 00:00 hold + fade_duration -> should fade cleanly to black (cleared)
        saw_fade = False
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            if mm.fading_to_black:
                saw_fade = True
            if mm.program_deck.cue is None:
                break
            time.sleep(0.03)

        assert saw_fade or mm.program_deck.cue is None
        assert mm.program_deck.cue is None, "Countdown did not automatically fade to black and clear Program"
    finally:
        mm.shutdown()


def test_countdown_dialog_live_preview_and_save() -> None:
    root = tk.Tk()
    root.withdraw()
    saved: list[CountdownSpec] = []
    try:
        dlg = CountdownDialog(root, on_save=lambda s, _n: saved.append(s))
        root.update()
        assert dlg._anim_job is not None
        p1 = dlg._preview_photo
        dlg._select_style(CountdownStyle.CHRONOGRAPH)
        dlg._select_theme(CountdownTheme.DEEP_PURPLE)
        dlg._bg_combo.set("Sunlit Brook", notify=True)
        dlg._apply_preset_seconds(180)
        root.update()
        assert dlg._preview_photo is not p1
        dlg._commit()
        root.update()
        assert len(saved) == 1
        assert saved[0].duration_seconds == 180.0
        assert saved[0].style is CountdownStyle.CHRONOGRAPH
        assert saved[0].theme is CountdownTheme.DEEP_PURPLE
        assert saved[0].background == "sunlit_brook"
        assert saved[0].fade_to_black is True
    finally:
        root.destroy()
