"""Deck — A/B media source slot (PyAV video/audio, Image, Camera, Screen, Bible slides).

Port of Deck.swift.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable

import av
import numpy as np
from PIL import Image

from ..models.media_item import MediaItem, MediaType
from .audio_engine import SAMPLE_RATE, AudioDelayLine, StereoRing
from .camera_hub import CameraHub
from .countdown_renderer import CountdownRenderer
from .screen_capture import ScreenCapture, ScreenCaptureState

_AUDIO_PREBUF_SECONDS = 0.15


def is_attached_pic_stream(stream: av.stream.Stream) -> bool:
    """Return True if a PyAV video stream is embedded cover art (e.g. MP3/M4A attached_pic)."""
    disp = getattr(stream, "disposition", None)
    if disp is None:
        return False
    # PyAV exposes disposition as an enum.IntFlag (subclass of int).
    # Never test getattr(disp, "attached_pic") on an IntFlag because it returns the
    # class member Disposition.attached_pic (1024), which is always truthy!
    if isinstance(disp, int):
        return bool(int(disp) & 0x0400)  # AV_DISPOSITION_ATTACHED_PIC
    if isinstance(getattr(disp, "attached_pic", None), bool):
        return bool(disp.attached_pic)
    try:
        return bool(int(disp) & 0x0400)
    except Exception:
        return False


class DeckFailure(Enum):
    UNPLAYABLE = "unplayable"
    STOPPED = "stopped"


@dataclass
class DeckLook:
    opacity: float = 1.0
    layer: int = 0


@dataclass
class DeckClock:
    current_time: float = 0.0
    duration: float = 0.0


class Deck:
    """Single source deck supporting Video/Audio (PyAV), Image, Camera, and Screen cues."""

    def __init__(self, name: str, hub: CameraHub, zoom_ring: StereoRing) -> None:
        self.name = name
        self.hub = hub
        self.zoom_ring = zoom_ring

        self.cue: MediaItem | None = None
        self.look = DeckLook()
        self.clock = DeckClock()
        self.is_playing: bool = False
        self.failure: DeckFailure | None = None
        self.load_failed: bool = False
        self.is_seeking: bool = False

        self.gain: float = 1.0  # Transition crossfade gain (0..1)
        self.level: float = 1.0  # Master Program/Preview slider * (0 if muted)
        self.feeds_zoom: bool = False

        self.delay_line = AudioDelayLine(sample_rate=SAMPLE_RATE)
        self.delay_line.feed_ring = zoom_ring
        self.output_ring = StereoRing(capacity=1 << 17, sample_rate=SAMPLE_RATE)

        self._lock = threading.RLock()
        self._frame_rgb: np.ndarray | None = None
        self._slide_index: int = -1
        self._cover_rgb: np.ndarray | None = None
        self._camera_id: str | None = None
        self.screen_capture: ScreenCapture | None = None
        self.screen_state: ScreenCaptureState = ScreenCaptureState.IDLE
        self.screen_message: str | None = None

        # PyAV playback thread state
        self._stop_ev = threading.Event()
        self._play_ev = threading.Event()
        self._seek_req: float | None = None
        self._thread: threading.Thread | None = None
        self._has_video_stream: bool = False
        self._ended_fired: bool = False
        self.loop_completed: int = 0
        self.on_ended: Callable[["Deck"], None] | None = None
        self.on_failure: Callable[["Deck", DeckFailure], None] | None = None

    @property
    def sends_screen_sound(self) -> bool:
        return (
            self.feeds_zoom
            and self.cue is not None
            and self.cue.type is MediaType.SCREEN
            and self.cue.screen is not None
            and self.cue.screen.sound_on
            and self.screen_state is ScreenCaptureState.LIVE
        )

    def effective_output_gain(self) -> float:
        return max(0.0, float(self.gain) * float(self.level))

    def set_routing(self, delay_ms: int, feeds_zoom: bool, level: float) -> None:
        self.delay_line.delay_ms = delay_ms
        self.feeds_zoom = feeds_zoom
        self.delay_line.feeding = feeds_zoom
        self.level = level

    def set_fade_gain(self, gain: float) -> None:
        self.gain = max(0.0, min(1.0, float(gain)))

    def take_meter_levels(self) -> tuple[float, float]:
        l, r = self.delay_line.take_peaks()
        g = self.effective_output_gain()
        return (l * g, r * g)

    def current_frame(self) -> np.ndarray | None:
        with self._lock:
            if self.cue is None:
                return None
            if self.cue.type is MediaType.CAMERA:
                return self.hub.latest_frame(self._camera_id)
            if self.cue.type is MediaType.SCREEN:
                return self.screen_capture.latest_rgb if self.screen_capture else None
            if self._frame_rgb is not None:
                return self._frame_rgb
            return self._cover_rgb

    def clear(self) -> None:
        self._stop_player_thread()
        if self._camera_id is not None:
            self.hub.release(self._camera_id)
            self._camera_id = None
        if self.screen_capture is not None:
            self.screen_capture.stop()
            self.screen_capture = None
        with self._lock:
            self.cue = None
            self._frame_rgb = None
            self._cover_rgb = None
            self._slide_index = -1
            self.clock.current_time = 0.0
            self.clock.duration = 0.0
            self.is_playing = False
            self.failure = None
            self.load_failed = False
            self.screen_state = ScreenCaptureState.IDLE
            self.screen_message = None
            self._ended_fired = False
            self.loop_completed = 0
            self.delay_line.flush()
            self.output_ring.clear()

    def load(self, item: MediaItem) -> bool:
        self.clear()
        self.cue = item
        self.look.opacity = 1.0
        self.gain = 1.0
        self._ended_fired = False
        self.loop_completed = 0

        if item.type is MediaType.IMAGE:
            try:
                with Image.open(item.path) as im:
                    rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
                if rgb.size == 0:
                    raise ValueError("Empty image")
                with self._lock:
                    self._frame_rgb = rgb
                return True
            except Exception:
                self.failure = DeckFailure.UNPLAYABLE
                self.load_failed = True
                return False

        if item.type is MediaType.CAMERA:
            cam_id = item.camera_id
            if not cam_id:
                self.failure = DeckFailure.UNPLAYABLE
                self.load_failed = True
                return False
            self._camera_id = cam_id
            self.hub.acquire(cam_id)
            return True

        if item.type is MediaType.SCREEN:
            if item.screen is None:
                self.failure = DeckFailure.UNPLAYABLE
                self.load_failed = True
                return False

            def _on_state(st: ScreenCaptureState, msg: str | None) -> None:
                self.screen_state = st
                self.screen_message = msg

            sc = ScreenCapture(item.screen, on_state=_on_state)
            self.screen_capture = sc
            sc.start()
            return True

        if item.countdown is not None:
            if item.cover_path and item.cover_path.is_file():
                self._cover_rgb = self._load_image_array(item.cover_path)
            self._stop_ev.clear()
            self._play_ev.clear()
            self._seek_req = item.start_seconds if item.start_seconds > 0 else None
            self._thread = threading.Thread(
                target=self._countdown_worker,
                args=(item,),
                name=f"signalwin-deck-{self.name}-countdown",
                daemon=True,
            )
            self._thread.start()
            return True

        # Video or Audio via PyAV
        if not item.path.is_file():
            self.failure = DeckFailure.UNPLAYABLE
            self.load_failed = True
            return False

        if item.cover_path and item.cover_path.is_file():
            self._cover_rgb = self._load_image_array(item.cover_path)
        elif item.slides:
            self._cover_rgb = self._load_image_array(item.slides[0].path)
            self._slide_index = 0

        self._stop_ev.clear()
        self._play_ev.clear()
        self._seek_req = item.start_seconds if item.start_seconds > 0 else None
        self._thread = threading.Thread(
            target=self._av_worker,
            args=(item,),
            name=f"signalwin-deck-{self.name}",
            daemon=True,
        )
        self._thread.start()
        return True

    def play(self) -> None:
        if self.cue is None or self.cue.type is not MediaType.VIDEO:
            return
        end_limit = self.cue.end_seconds if self.cue.end_seconds > 0 else self.clock.duration
        if end_limit > 0 and self.clock.current_time >= max(0.0, end_limit - 0.05):
            self.seek(self.cue.start_seconds)
        self._ended_fired = False
        self.is_playing = True
        self._play_ev.set()

    def pause(self) -> None:
        self.is_playing = False
        self._play_ev.clear()
        self.output_ring.clear()

    def seek(self, seconds: float) -> None:
        if self.cue is None or self.cue.type is not MediaType.VIDEO:
            return
        target = max(0.0, float(seconds))
        self.delay_line.flush()
        self.output_ring.clear()
        self.clock.current_time = target
        self._update_slide(target)
        self._ended_fired = False
        self._seek_req = target

    def _stop_player_thread(self) -> None:
        self._stop_ev.set()
        self._play_ev.set()
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)

    @staticmethod
    def _load_image_array(path: Path) -> np.ndarray | None:
        try:
            with Image.open(path) as im:
                return np.asarray(im.convert("RGB"), dtype=np.uint8)
        except Exception:
            return None

    def _update_slide(self, seconds: float) -> None:
        cue = self.cue
        if cue is None or not cue.slides:
            return
        idx = MediaItem.slide_index(seconds, cue.slides)
        if idx != self._slide_index:
            arr = self._load_image_array(cue.slides[idx].path)
            if arr is not None:
                with self._lock:
                    self._cover_rgb = arr
                self._slide_index = idx

    def _countdown_worker(self, item: MediaItem) -> None:
        """Real-time 24fps procedural countdown generator with Play/Pause/Seek & clean EOF."""
        spec = item.countdown
        if spec is None:
            return
        try:
            renderer = CountdownRenderer(spec, size=(1280, 720))
        except Exception:
            self.failure = DeckFailure.UNPLAYABLE
            self.load_failed = True
            if self.on_failure:
                self.on_failure(self, DeckFailure.UNPLAYABLE)
            return

        duration = float(spec.duration_seconds)
        self._has_video_stream = True
        self.clock.duration = duration

        elapsed = max(0.0, min(duration, float(item.start_seconds)))
        if self._seek_req is not None:
            elapsed = max(0.0, min(duration, float(self._seek_req)))
            self._seek_req = None

        # Render initial crisp frame immediately so Preview/Program shows the starting time
        with self._lock:
            self._frame_rgb = renderer.render_frame(duration - elapsed)
        self.clock.current_time = elapsed

        fps = 24.0
        frame_dt = 1.0 / fps
        anchor_wall: float | None = None
        anchor_elapsed: float = elapsed

        while not self._stop_ev.is_set():
            if self._seek_req is not None:
                elapsed = max(0.0, min(duration, float(self._seek_req)))
                self._seek_req = None
                anchor_wall = None
                anchor_elapsed = elapsed
                with self._lock:
                    self._frame_rgb = renderer.render_frame(duration - elapsed)
                self.clock.current_time = elapsed

            if not self._play_ev.is_set():
                anchor_wall = None
                self._stop_ev.wait(0.025)
                continue

            now = time.monotonic()
            if anchor_wall is None:
                anchor_wall = now
                anchor_elapsed = elapsed

            elapsed = min(duration, anchor_elapsed + (now - anchor_wall))
            rem = max(0.0, duration - elapsed)

            t_render = time.monotonic()
            frame = renderer.render_frame(rem)
            with self._lock:
                self._frame_rgb = frame
            self.clock.current_time = elapsed

            if elapsed >= duration - 1e-4:
                # Hold exact 00:00 frame briefly before triggering Fade-to-Black / EndAction
                self.clock.current_time = duration
                with self._lock:
                    self._frame_rgb = renderer.render_frame(0.0)
                hold_until = time.monotonic() + 0.22
                while not self._stop_ev.is_set() and self._seek_req is None and self._play_ev.is_set():
                    left = hold_until - time.monotonic()
                    if left <= 0.0:
                        break
                    self._stop_ev.wait(min(0.03, left))
                if self._stop_ev.is_set():
                    return
                if self._seek_req is not None:
                    continue
                if not self._play_ev.is_set():
                    anchor_wall = None
                    continue

                self.is_playing = False
                self._play_ev.clear()
                anchor_wall = None
                if not self._ended_fired:
                    self._ended_fired = True
                    if self.on_ended:
                        self.on_ended(self)
                while not self._stop_ev.is_set() and self._seek_req is None and not self._play_ev.is_set():
                    self._stop_ev.wait(0.05)
                continue

            # Pace smoothly at 24fps
            sleep_for = frame_dt - (time.monotonic() - t_render)
            if sleep_for > 0.002:
                self._stop_ev.wait(sleep_for)

    def _av_worker(self, item: MediaItem) -> None:
        try:
            container = av.open(str(item.path))
        except Exception:
            self.failure = DeckFailure.UNPLAYABLE
            self.load_failed = True
            if self.on_failure:
                self.on_failure(self, DeckFailure.UNPLAYABLE)
            return

        try:
            vstream = next(
                (s for s in container.streams if s.type == "video" and not is_attached_pic_stream(s)),
                None,
            )
            pic_stream = next(
                (s for s in container.streams if s.type == "video" and is_attached_pic_stream(s)),
                None,
            )
            astream = next((s for s in container.streams if s.type == "audio"), None)
            if vstream is None and astream is None:
                self.failure = DeckFailure.UNPLAYABLE
                self.load_failed = True
                if self.on_failure:
                    self.on_failure(self, DeckFailure.UNPLAYABLE)
                return

            # If audio-only file carries embedded album art and cue has no custom cover/slides, show it
            if vstream is None and pic_stream is not None and self._cover_rgb is None:
                try:
                    for pframe in container.decode(pic_stream):
                        with self._lock:
                            self._cover_rgb = pframe.to_ndarray(format="rgb24")
                        break
                except Exception:
                    pass

            self._has_video_stream = vstream is not None
            dur = 0.0
            if container.duration is not None and container.duration > 0:
                dur = float(container.duration) / float(av.time_base)
            elif vstream and vstream.duration and vstream.time_base:
                dur = float(vstream.duration * vstream.time_base)
            elif astream and astream.duration and astream.time_base:
                dur = float(astream.duration * astream.time_base)
            self.clock.duration = item.end_seconds if item.end_seconds > 0 else dur

            resampler = (
                av.AudioResampler(format="flt", layout="stereo", rate=SAMPLE_RATE)
                if astream is not None
                else None
            )

            streams_to_demux = [s for s in (vstream, astream) if s is not None]

            def _do_seek(sec: float) -> None:
                try:
                    container.seek(int(max(0.0, sec) * av.time_base))
                except Exception:
                    try:
                        container.seek(0)
                    except Exception:
                        pass

            def _wait_paced(target_wall: float) -> bool:
                """Sleep interruptibly until target_wall. Returns False if stopped/seeked/paused."""
                while True:
                    if self._stop_ev.is_set() or self._seek_req is not None or not self._play_ev.is_set():
                        return False
                    rem = target_wall - time.monotonic()
                    if rem <= 0.002:
                        return True
                    self._stop_ev.wait(min(0.04, rem))

            if self._seek_req is not None:
                _do_seek(self._seek_req)
                self._seek_req = None
            elif pic_stream is not None:
                # Rewind to start after probing embedded cover art so audio starts cleanly at 0
                _do_seek(0.0)

            # Decode first video frame immediately so Preview/Program shows a crisp poster frame
            first_frame_shown = False
            start_wall: float | None = None
            start_pts: float = item.start_seconds
            audio_pts_cursor: float = item.start_seconds
            last_video_wall: float = 0.0

            while not self._stop_ev.is_set():
                if self._seek_req is not None:
                    req = self._seek_req
                    self._seek_req = None
                    _do_seek(req)
                    start_wall = None
                    start_pts = req
                    audio_pts_cursor = req
                    first_frame_shown = False

                try:
                    packets = container.demux(streams_to_demux)
                    hit_eof = True
                    for packet in packets:
                        if self._stop_ev.is_set():
                            return
                        if self._seek_req is not None:
                            hit_eof = False
                            break
                        if packet.dts is None:
                            continue

                        if vstream is not None and packet.stream == vstream:
                            for frame in packet.decode():
                                if self._stop_ev.is_set():
                                    return
                                pts = float(frame.pts * vstream.time_base) if frame.pts is not None else self.clock.current_time
                                # Skip frames before start_pts when seeking
                                if not first_frame_shown and pts + 0.04 < start_pts:
                                    continue

                                rgb = frame.to_ndarray(format="rgb24")
                                if not first_frame_shown:
                                    with self._lock:
                                        self._frame_rgb = rgb
                                    self.clock.current_time = pts
                                    first_frame_shown = True

                                while not self._play_ev.is_set() and not self._stop_ev.is_set():
                                    if self._seek_req is not None:
                                        break
                                    start_wall = None
                                    self._stop_ev.wait(0.02)
                                if self._stop_ev.is_set():
                                    return
                                if self._seek_req is not None:
                                    hit_eof = False
                                    break

                                if start_wall is None:
                                    start_wall = time.monotonic()
                                    start_pts = pts
                                else:
                                    if not _wait_paced(start_wall + (pts - start_pts)):
                                        if self._stop_ev.is_set():
                                            return
                                        if self._seek_req is not None:
                                            hit_eof = False
                                            break
                                        # Resumed after pause: re-anchor clock cleanly
                                        while not self._play_ev.is_set() and not self._stop_ev.is_set():
                                            if self._seek_req is not None:
                                                break
                                            self._stop_ev.wait(0.02)
                                        if self._stop_ev.is_set():
                                            return
                                        if self._seek_req is not None:
                                            hit_eof = False
                                            break
                                        start_wall = time.monotonic()
                                        start_pts = pts

                                last_video_wall = time.monotonic()
                                with self._lock:
                                    self._frame_rgb = rgb
                                self.clock.current_time = pts
                                self._update_slide(pts)

                                if item.end_seconds > 0 and pts >= item.end_seconds:
                                    hit_eof = True
                                    break

                        elif astream is not None and packet.stream == astream and resampler is not None:
                            for frame in packet.decode():
                                if self._stop_ev.is_set():
                                    return
                                if frame.pts is not None and astream.time_base is not None:
                                    pts = float(frame.pts * astream.time_base)
                                    audio_pts_cursor = pts
                                else:
                                    pts = audio_pts_cursor

                                if pts + 0.05 < start_pts and not first_frame_shown:
                                    if frame.samples and frame.sample_rate:
                                        audio_pts_cursor += float(frame.samples) / float(frame.sample_rate)
                                    continue
                                if vstream is None and not first_frame_shown:
                                    self.clock.current_time = pts
                                    self._update_slide(pts)
                                    first_frame_shown = True

                                while not self._play_ev.is_set() and not self._stop_ev.is_set():
                                    if self._seek_req is not None:
                                        break
                                    start_wall = None
                                    self._stop_ev.wait(0.02)
                                if self._stop_ev.is_set():
                                    return
                                if self._seek_req is not None:
                                    hit_eof = False
                                    break

                                # Pace audio-only files (and any audio tail if video frames stop) at exact 1.0x speed
                                pace_by_audio = (vstream is None) or (
                                    last_video_wall > 0.0 and (time.monotonic() - last_video_wall) > 0.30
                                )
                                if pace_by_audio:
                                    if start_wall is None:
                                        start_wall = time.monotonic()
                                        start_pts = pts
                                    else:
                                        # Maintain a smooth 150ms pre-buffer so audio never underruns or speeds up
                                        target_wall = start_wall + (pts - start_pts) - _AUDIO_PREBUF_SECONDS
                                        if not _wait_paced(target_wall):
                                            if self._stop_ev.is_set():
                                                return
                                            if self._seek_req is not None:
                                                hit_eof = False
                                                break
                                            while not self._play_ev.is_set() and not self._stop_ev.is_set():
                                                if self._seek_req is not None:
                                                    break
                                                self._stop_ev.wait(0.02)
                                            if self._stop_ev.is_set():
                                                return
                                            if self._seek_req is not None:
                                                hit_eof = False
                                                break
                                            start_wall = time.monotonic()
                                            start_pts = pts

                                frame_samples_written = 0
                                for rf in resampler.resample(frame):
                                    arr = rf.to_ndarray()
                                    # PyAV packed flt stereo -> shape (1, 2*N) or (N, 2)
                                    if arr.ndim == 2 and arr.shape[0] == 1:
                                        stereo = arr.reshape(-1, 2).astype(np.float32)
                                    elif arr.ndim == 2 and arr.shape[0] == 2:
                                        stereo = arr.T.astype(np.float32)
                                    else:
                                        stereo = arr.reshape(-1, 2).astype(np.float32)
                                    frame_samples_written += stereo.shape[0]
                                    delayed = self.delay_line.process(stereo, output_gain=1.0)
                                    self.output_ring.write(delayed)

                                if frame_samples_written > 0:
                                    audio_pts_cursor = pts + (frame_samples_written / float(SAMPLE_RATE))

                                if pace_by_audio:
                                    # Display audible playhead time (subtracting buffered lead) so slides match speech
                                    buffered_s = min(_AUDIO_PREBUF_SECONDS, self.output_ring.available() / float(SAMPLE_RATE))
                                    heard_pts = max(start_pts, audio_pts_cursor - buffered_s)
                                    self.clock.current_time = heard_pts
                                    self._update_slide(heard_pts)

                                if item.end_seconds > 0 and pts >= item.end_seconds:
                                    hit_eof = True
                                    break

                        if item.end_seconds > 0 and (
                            self.clock.current_time >= item.end_seconds
                            or (vstream is None and audio_pts_cursor >= item.end_seconds)
                        ):
                            break

                    if hit_eof and not self._stop_ev.is_set() and self._seek_req is None:
                        # Flush resampler tail & allow buffered audio to finish playing at 1.0x before EOF
                        if resampler is not None:
                            try:
                                for rf in resampler.resample(None):
                                    arr = rf.to_ndarray()
                                    stereo = (
                                        arr.T.astype(np.float32)
                                        if (arr.ndim == 2 and arr.shape[0] == 2)
                                        else arr.reshape(-1, 2).astype(np.float32)
                                    )
                                    delayed = self.delay_line.process(stereo, output_gain=1.0)
                                    self.output_ring.write(delayed)
                            except Exception:
                                pass

                        if astream is not None and start_wall is not None:
                            end_target = item.end_seconds if item.end_seconds > 0 else audio_pts_cursor
                            drain_target = start_wall + max(0.0, end_target - start_pts)
                            max_drain = time.monotonic() + 1.25
                            if _wait_paced(min(drain_target, max_drain)):
                                self.clock.current_time = end_target
                        elif vstream is not None and start_wall is not None and last_video_wall > 0.0:
                            # Hold the final video frame for one frame interval so loops have zero stutter
                            try:
                                fps_val = float(vstream.average_rate) if vstream.average_rate else 24.0
                            except Exception:
                                fps_val = 24.0
                            frame_dt = min(0.1, max(0.015, 1.0 / max(1.0, fps_val)))
                            _wait_paced(last_video_wall + frame_dt)

                        if self._stop_ev.is_set():
                            return
                        if self._seek_req is not None:
                            continue

                        self.is_playing = False
                        self._play_ev.clear()
                        if not self._ended_fired:
                            self._ended_fired = True
                            if self.on_ended:
                                self.on_ended(self)
                        # Park paused at EOF until user seeks, plays again, or clears deck
                        while not self._stop_ev.is_set() and self._seek_req is None and not self._play_ev.is_set():
                            self._stop_ev.wait(0.05)
                except Exception:
                    if self._stop_ev.is_set():
                        return
                    self.failure = DeckFailure.STOPPED
                    self.is_playing = False
                    self._play_ev.clear()
                    if self.on_failure:
                        self.on_failure(self, DeckFailure.STOPPED)
                    return
        finally:
            try:
                container.close()
            except Exception:
                pass
