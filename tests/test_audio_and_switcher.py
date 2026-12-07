"""Unit tests for SignalWin audio engine, switcher, cue packs, and PyAV SyncTestClip/VideoProbe."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from signalwin.core.audio_engine import (
    AudioDelayLine,
    AudioDeviceInfo,
    AudioRouting,
    StereoRing,
    ZoomBus,
    ZoomFeed,
    ZoomMixer,
    MicInput,
    SystemSound,
    soft_limit,
)
from signalwin.core.media_library import MediaLibrary
from signalwin.core.media_manager import MediaManager, PreviewAfterCut, SwitchTransition
from signalwin.core.settings_store import SettingsStore
from signalwin.core.sync_test_clip import generate_sync_test_clip
from signalwin.core.video_probe import is_playable, probe_duration
from signalwin.models.media_item import EndAction, MediaItem, MediaType


def test_audio_delay_line_and_pre_delay_zoom_tap() -> None:
    zoom_ring = StereoRing(capacity=16384, sample_rate=48_000)
    delay = AudioDelayLine(sample_rate=48_000)
    delay.feed_ring = zoom_ring
    delay.feeding = True
    delay.delay_ms = 10  # 480 samples

    block = np.ones((1000, 2), dtype=np.float32) * 0.5
    out = delay.process(block, output_gain=1.0)
    # First 480 samples of hall output are silent; remaining 520 match input
    assert float(np.max(np.abs(out[:480]))) == 0.0
    assert abs(float(out[480, 0]) - 0.5) < 1e-5
    # Zoom tap received pre-delay audio immediately
    tapped = zoom_ring.read(1000)
    assert abs(float(tapped[0, 0]) - 0.5) < 1e-5


def test_soft_limiter_and_zoom_mixer() -> None:
    hot = np.array([[0.5, 2.0], [-0.8, -5.0]], dtype=np.float32)
    lim = soft_limit(hot)
    assert abs(float(lim[0, 0]) - 0.5) < 1e-5
    assert 0.8 < float(lim[0, 1]) < 1.0
    assert -1.0 < float(lim[1, 1]) < -0.8

    mixer = ZoomMixer(output_rate=48_000)
    mixer.record_ring.accepting = True
    mixer.channels[0].ring.write(np.full((512, 2), 0.25, dtype=np.float32))
    mixer.channels[0].content_gain = 0.5
    mixer.channels[0].operator_gain = 1.0
    out = mixer.render(512)
    assert abs(float(out[0, 0]) - 0.125) < 1e-5
    assert mixer.record_ring.available() == 512


def test_audio_routing_preview_isolation_and_zoom_conflicts(tmp_path: Path) -> None:
    settings = SettingsStore(tmp_path / "settings.json")
    routing = AudioRouting(settings)
    # Inject deterministic synthetic devices
    routing.outputs = [
        AudioDeviceInfo("out:Hall Speakers", 0, "Hall Speakers", 2, 48000, "WASAPI", False),
        AudioDeviceInfo("out:Headphones", 1, "Headphones", 2, 48000, "WASAPI", False),
        AudioDeviceInfo("out:CABLE Input", 2, "CABLE Input", 2, 48000, "WASAPI", False, is_virtual_cable=True),
    ]
    routing.system_default_output_uid = "out:Hall Speakers"
    routing.set_program_uid("out:Hall Speakers")
    routing.set_preview_uid("out:Hall Speakers")
    assert routing.preview_overlaps_program is True
    assert routing.preview_device_uid is None  # Safety invariant!

    routing.set_preview_uid("out:Headphones")
    assert routing.preview_overlaps_program is False
    assert routing.preview_device_uid == "out:Headphones"

    bus = ZoomBus()
    mic = MicInput(routing, bus, settings)
    sys_snd = SystemSound(routing, bus, settings)
    zf = ZoomFeed(routing, bus, mic, sys_snd, settings)
    assert zf.conflict("out:Hall Speakers") is not None
    assert zf.conflict("out:Headphones") is not None
    assert zf.conflict("out:CABLE Input") is None


def test_switcher_cut_after_cut_and_cue_pack_roundtrip(tmp_path: Path) -> None:
    settings = SettingsStore(tmp_path / "settings.json")
    lib = MediaLibrary(tmp_path / "library")
    mm = MediaManager(settings=settings, library=lib, enable_audio_streams=False, auto_discover_cameras=False)

    img1 = tmp_path / "slide1.png"
    img2 = tmp_path / "slide2.png"
    Image.new("RGB", (160, 90), (20, 40, 120)).save(img1)
    Image.new("RGB", (160, 90), (120, 40, 20)).save(img2)

    res = mm.add_files([img1, img2])
    assert len(res.added) == 2
    assert mm.stage(res.added[0]) is True
    assert mm.preview_id == res.added[0].id

    mm.set_after_cut(PreviewAfterCut.NEXT_CUE)
    assert mm.take(SwitchTransition.CUT) is True
    assert mm.current_id == res.added[0].id
    assert mm.preview_id == res.added[1].id

    # Export and re-open Cue Pack
    pack_path = tmp_path / "Event.signalvuepack"
    out_pack, has_jw = mm.export_cue_pack(pack_path)
    assert out_pack.is_file()
    assert has_jw is False

    mm.new_list()
    assert len(mm.media_items) == 0
    mm.open_cue_pack(out_pack)
    assert len(mm.media_items) == 2
    assert all(not c.is_missing for c in mm.media_items)
    mm.shutdown()


def test_sync_test_clip_generation_and_probe(tmp_path: Path) -> None:
    clip = generate_sync_test_clip(tmp_path / "sync.mp4")
    assert clip.is_file()
    assert is_playable(clip)
    dur = probe_duration(clip)
    assert 9.5 <= dur <= 10.5


def test_audio_deck_normal_speed_and_attached_pic_detection(tmp_path: Path) -> None:
    import time
    import types
    import av
    from signalwin.core.audio_engine import SAMPLE_RATE
    from signalwin.core.camera_hub import CameraHub
    from signalwin.core.deck import Deck, is_attached_pic_stream
    from signalwin.models.media_item import MediaItem, MediaType

    # Verify attached_pic disposition detection (like JW.org Bible MP3 cover art)
    # including REAL PyAV Disposition IntFlag values (where getattr(disp, 'attached_pic') is always truthy!)
    fake_pic = types.SimpleNamespace(disposition=types.SimpleNamespace(attached_pic=True))
    fake_vid = types.SimpleNamespace(disposition=types.SimpleNamespace(attached_pic=False))
    real_default_flag = types.SimpleNamespace(disposition=av.stream.Disposition.default)
    real_pic_flag = types.SimpleNamespace(disposition=av.stream.Disposition.attached_pic)
    assert is_attached_pic_stream(fake_pic) is True
    assert is_attached_pic_stream(fake_vid) is False
    assert is_attached_pic_stream(real_default_flag) is False
    assert is_attached_pic_stream(real_pic_flag) is True

    # Create a real 1.0s mono 44.1kHz AAC/M4A audio file and verify Deck paces it at 1.0x speed
    audio_path = tmp_path / "tone_mono_44k.m4a"
    sr_in = 44_100
    n_total = sr_in  # 1.00 second
    t_arr = np.arange(n_total, dtype=np.float32) / float(sr_in)
    mono = (0.3 * np.sin(2.0 * np.pi * 440.0 * t_arr)).astype(np.float32)
    with av.open(str(audio_path), mode="w", format="ipod") as container:
        st = container.add_stream("aac", rate=sr_in)
        st.layout = "mono"
        chunk = 1024
        pts = 0
        for off in range(0, n_total, chunk):
            seg = mono[off : off + chunk]
            if seg.size < chunk:
                seg = np.pad(seg, (0, chunk - seg.size))
            fr = av.AudioFrame.from_ndarray(seg.reshape(1, -1), format="fltp", layout="mono")
            fr.sample_rate = sr_in
            fr.pts = pts
            pts += chunk
            for pkt in st.encode(fr):
                container.mux(pkt)
        for pkt in st.encode():
            container.mux(pkt)

    hub = CameraHub()
    deck = Deck("speed-test", hub, StereoRing())
    ended_at: list[float] = []
    deck.on_ended = lambda _d: ended_at.append(time.monotonic())
    try:
        item = MediaItem(name="Tone", path=audio_path, type=MediaType.VIDEO)
        assert deck.load(item) is True
        time.sleep(0.1)
        t0 = time.monotonic()
        deck.play()
        while not ended_at and (time.monotonic() - t0) < 3.0:
            time.sleep(0.02)
            deck.output_ring.read(int(SAMPLE_RATE * 0.02))
        assert ended_at, "Audio deck did not finish cleanly"
        elapsed = ended_at[0] - t0
        assert 0.80 <= elapsed <= 1.45, f"Audio played at wrong speed: 1.0s clip took {elapsed:.3f}s"
        assert deck.output_ring.overruns == 0
    finally:
        deck.clear()


def test_deck_output_runner_dac_synced_vu_peaks(tmp_path: Path) -> None:
    import time

    from signalwin.core.audio_engine import AudioRouting, DeckOutputRunner
    from signalwin.core.settings_store import SettingsStore

    routing = AudioRouting(SettingsStore(tmp_path / "s.json"))
    runner = DeckOutputRunner("program", routing, is_program=True)

    # Simulate an audio block scheduled 80ms in the future (DAC buffer latency)
    block = np.zeros((1024, 2), dtype=np.float32)
    block[:, 0] = 0.75
    block[:, 1] = 0.25
    t0 = time.monotonic()
    runner._record_peaks(block, dac_delay_s=0.08)

    # Before DAC playback time arrives -> meter must NOT jump ahead
    assert runner.take_peaks(now=t0 + 0.02) == (0.0, 0.0)

    # Once DAC playback time arrives -> exact stereo peaks are returned
    pl, pr = runner.take_peaks(now=t0 + 0.09)
    assert abs(pl - 0.75) < 1e-5
    assert abs(pr - 0.25) < 1e-5

    # Next poll with no new audio returns silence
    assert runner.take_peaks(now=t0 + 0.12) == (0.0, 0.0)

    # clear_peaks() immediately flushes pending queued peaks
    runner._record_peaks(block, dac_delay_s=0.10)
    runner.clear_peaks()
    assert runner.take_peaks(now=t0 + 1.0) == (0.0, 0.0)
