"""Audio routing, lip-sync delay, metering, and Video Call mixer (Windows port).

Ports: AudioDelay.swift, AudioRouting.swift, ZoomBusCore.swift, ZoomBus.swift,
MicInput.swift, SystemSound.swift, ZoomFeed.swift, and MeterModel from LevelMeter.swift.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .awake_hold import AwakeHold, AwakeLevel
from .settings_store import SettingsStore, shared_settings

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - headless fallback
    sd = None  # type: ignore[assignment]


SAMPLE_RATE = 48_000
BLOCK_FRAMES = 1024
MAX_DELAY_MS = 1000


def soft_limit(samples: np.ndarray) -> np.ndarray:
    """SignalVue soft limiter: linear <= 0.8, asymptotic 0.8 + 0.2*over/(over+0.2) above."""
    mag = np.abs(samples)
    over = np.maximum(mag - 0.8, 0.0)
    limited = np.where(mag <= 0.8, mag, 0.8 + 0.2 * (over / (over + 0.2)))
    return np.copysign(limited, samples)


def linear_to_meter(peak: float) -> float:
    """Convert linear amplitude (0..1+) to -60 dB .. 0 dB normalized meter value (0..1)."""
    if peak <= 1e-6:
        return 0.0
    db = 20.0 * math.log10(min(peak, 1.0))
    return max(0.0, min(1.0, (db + 60.0) / 60.0))


class MeterModel:
    """30 Hz stereo level meter with SignalVue ballistics (-60..0 dB, 1s peak hold)."""

    FALL_RATE = 1.15  # per second
    PEAK_HOLD_SECONDS = 0.85
    PEAK_FALL_RATE = 0.55  # per second

    def __init__(self) -> None:
        self.left: float = 0.0
        self.right: float = 0.0
        self.peak_left: float = 0.0
        self.peak_right: float = 0.0
        self._hold_l: float = 0.0
        self._hold_r: float = 0.0
        self._last_t: float = time.monotonic()

    def update(self, raw_left: float, raw_right: float) -> None:
        now = time.monotonic()
        dt = max(0.0, min(0.2, now - self._last_t))
        self._last_t = now

        nl = linear_to_meter(raw_left)
        nr = linear_to_meter(raw_right)

        if nl >= self.left:
            self.left = nl
        else:
            self.left = max(nl, self.left - self.FALL_RATE * dt)

        if nr >= self.right:
            self.right = nr
        else:
            self.right = max(nr, self.right - self.FALL_RATE * dt)

        if self.left >= self.peak_left:
            self.peak_left = self.left
            self._hold_l = now + self.PEAK_HOLD_SECONDS
        elif now > self._hold_l:
            self.peak_left = max(self.left, self.peak_left - self.PEAK_FALL_RATE * dt)

        if self.right >= self.peak_right:
            self.peak_right = self.right
            self._hold_r = now + self.PEAK_HOLD_SECONDS
        elif now > self._hold_r:
            self.peak_right = max(self.right, self.peak_right - self.PEAK_FALL_RATE * dt)

    def reset(self) -> None:
        self.left = self.right = self.peak_left = self.peak_right = 0.0


class StereoRing:
    """Thread-safe stereo float32 ring buffer with overflow/discontinuity tracking."""

    def __init__(self, capacity: int = 1 << 18, sample_rate: int = SAMPLE_RATE) -> None:
        self.capacity = capacity
        self.sample_rate = sample_rate
        self._buf = np.zeros((capacity, 2), dtype=np.float32)
        self._head = 0  # write cursor (monotonic)
        self._tail = 0  # read cursor (monotonic)
        self._lock = threading.Lock()
        self.accepting = True
        self.overruns = 0
        self.generation = 0

    def available(self) -> int:
        with self._lock:
            return self._head - self._tail

    def clear(self) -> None:
        with self._lock:
            self._tail = self._head
            self.generation += 1

    def write(self, frames: np.ndarray) -> int:
        if not self.accepting or frames.size == 0:
            return 0
        arr = np.asarray(frames, dtype=np.float32)
        if arr.ndim == 1:
            arr = np.stack([arr, arr], axis=-1)
        elif arr.shape[1] == 1:
            arr = np.repeat(arr, 2, axis=1)
        elif arr.shape[1] > 2:
            arr = arr[:, :2]
        n = arr.shape[0]
        if n == 0:
            return 0

        with self._lock:
            if n >= self.capacity:
                arr = arr[-self.capacity :]
                n = self.capacity
                self._tail = self._head
                self.overruns += 1
            free = self.capacity - (self._head - self._tail)
            if n > free:
                self._tail += n - free
                self.overruns += 1
            pos = self._head % self.capacity
            first = min(n, self.capacity - pos)
            self._buf[pos : pos + first] = arr[:first]
            rem = n - first
            if rem > 0:
                self._buf[0:rem] = arr[first:]
            self._head += n
        return n

    def read(self, count: int) -> np.ndarray:
        if count <= 0:
            return np.zeros((0, 2), dtype=np.float32)
        out = np.zeros((count, 2), dtype=np.float32)
        with self._lock:
            avail = self._head - self._tail
            take = min(count, avail)
            if take > 0:
                pos = self._tail % self.capacity
                first = min(take, self.capacity - pos)
                out[:first] = self._buf[pos : pos + first]
                rem = take - first
                if rem > 0:
                    out[first:take] = self._buf[0:rem]
                self._tail += take
        return out


class AudioDelayLine:
    """Real-time stereo audio delay line (0..1000 ms) with pre-delay Zoom tap and peak metering."""

    MAX_MILLISECONDS = MAX_DELAY_MS

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self._cap = sample_rate + 16_384
        self._ring = np.zeros((self._cap, 2), dtype=np.float32)
        self._write_pos = 0
        self._filled = 0
        self._delay_ms = 0
        self._flush_pending = False
        self._lock = threading.Lock()
        self.peak_left = 0.0
        self.peak_right = 0.0
        self.feed_ring: StereoRing | None = None
        self.feeding: bool = False

    @property
    def delay_ms(self) -> int:
        return self._delay_ms

    @delay_ms.setter
    def delay_ms(self, ms: int) -> None:
        self._delay_ms = max(0, min(self.MAX_MILLISECONDS, int(ms)))

    def flush(self) -> None:
        with self._lock:
            self._flush_pending = True

    def take_peaks(self) -> tuple[float, float]:
        with self._lock:
            l, r = self.peak_left, self.peak_right
            self.peak_left = 0.0
            self.peak_right = 0.0
            return (l, r)

    def process(self, frames: np.ndarray, output_gain: float = 1.0) -> np.ndarray:
        """Process stereo float32 frames: tap pre-delay to Zoom, apply lip-sync delay, track peaks."""
        arr = np.asarray(frames, dtype=np.float32)
        if arr.ndim == 1:
            arr = np.stack([arr, arr], axis=-1)
        elif arr.shape[1] == 1:
            arr = np.repeat(arr, 2, axis=1)
        elif arr.shape[1] > 2:
            arr = arr[:, :2]
        n = arr.shape[0]
        if n == 0:
            return arr

        # 1. Pre-delay tap to Zoom (hall lip-sync delay never affects video call)
        if self.feeding and self.feed_ring is not None:
            self.feed_ring.write(arr)

        with self._lock:
            if self._flush_pending:
                self._filled = 0
                self._flush_pending = False

            delay_samples = int(round(self._delay_ms * self.sample_rate / 1000.0))
            delay_samples = max(0, min(self._cap - 1, delay_samples))

            # Write incoming into circular ring
            wp = self._write_pos
            first = min(n, self._cap - wp)
            self._ring[wp : wp + first] = arr[:first]
            rem = n - first
            if rem > 0:
                self._ring[0:rem] = arr[first:]
            self._write_pos = (wp + n) % self._cap

            if delay_samples == 0:
                out = arr.copy()
                self._filled = min(self._cap, self._filled + n)
            else:
                out = np.zeros((n, 2), dtype=np.float32)
                # Samples where filled_before + i >= delay_samples are valid
                filled_before = self._filled
                valid_start = max(0, delay_samples - filled_before)
                if valid_start < n:
                    count = n - valid_start
                    rp = (wp + valid_start - delay_samples) % self._cap
                    c1 = min(count, self._cap - rp)
                    out[valid_start : valid_start + c1] = self._ring[rp : rp + c1]
                    c2 = count - c1
                    if c2 > 0:
                        out[valid_start + c1 : valid_start + count] = self._ring[0:c2]
                self._filled = min(self._cap, filled_before + n)

            scaled = out * float(output_gain)
            if scaled.size > 0:
                pl = float(np.max(np.abs(scaled[:, 0])))
                pr = float(np.max(np.abs(scaled[:, 1])))
                if pl > self.peak_left:
                    self.peak_left = pl
                if pr > self.peak_right:
                    self.peak_right = pr
            return scaled


class DelayStage:
    """Output-rate delay stage for ZoomMixer (0..1000 ms)."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self._line = AudioDelayLine(sample_rate=sample_rate)

    @property
    def delay_ms(self) -> int:
        return self._line.delay_ms

    @delay_ms.setter
    def delay_ms(self, ms: int) -> None:
        self._line.delay_ms = ms

    def reset(self) -> None:
        self._line.flush()

    def process(self, frames: np.ndarray) -> np.ndarray:
        return self._line.process(frames, output_gain=1.0)


@dataclass
class MixerChannel:
    ring: StereoRing
    delay: DelayStage
    content_gain: float = 1.0  # deck crossfade gain (applied BEFORE delay)
    operator_gain: float = 1.0  # level * (0 if muted else 1) (applied AFTER delay)
    active: bool = True
    peak_left: float = 0.0
    peak_right: float = 0.0

    def take_peaks(self) -> tuple[float, float]:
        l, r = self.peak_left, self.peak_right
        self.peak_left = 0.0
        self.peak_right = 0.0
        return (l, r)


class ZoomMixer:
    """4-source stereo float32 mixer with soft limiter and recording ring tee."""

    def __init__(self, output_rate: int = SAMPLE_RATE) -> None:
        self.output_rate = output_rate
        self.channels: list[MixerChannel] = [
            MixerChannel(StereoRing(sample_rate=output_rate), DelayStage(output_rate))
            for _ in range(4)
        ]
        self.record_ring = StereoRing(capacity=96_000, sample_rate=output_rate)
        self.record_ring.accepting = False
        self._delay_ms = 0
        self._lock = threading.Lock()
        self.peak_left = 0.0
        self.peak_right = 0.0

    @property
    def delay_ms(self) -> int:
        return self._delay_ms

    @delay_ms.setter
    def delay_ms(self, ms: int) -> None:
        val = max(0, min(MAX_DELAY_MS, int(ms)))
        self._delay_ms = val
        for ch in self.channels:
            ch.delay.delay_ms = val

    def take_peaks(self) -> tuple[float, float]:
        with self._lock:
            l, r = self.peak_left, self.peak_right
            self.peak_left = 0.0
            self.peak_right = 0.0
            return (l, r)

    def render(self, count: int) -> np.ndarray:
        mix = np.zeros((count, 2), dtype=np.float32)
        for ch in self.channels:
            raw = ch.ring.read(count)
            if not ch.active:
                continue
            pre = raw * float(ch.content_gain)
            delayed = ch.delay.process(pre)
            post = delayed * float(ch.operator_gain)
            if post.size > 0:
                pl = float(np.max(np.abs(post[:, 0])))
                pr = float(np.max(np.abs(post[:, 1])))
                if pl > ch.peak_left:
                    ch.peak_left = pl
                if pr > ch.peak_right:
                    ch.peak_right = pr
            mix += post

        out = soft_limit(mix)
        with self._lock:
            if out.size > 0:
                pl = float(np.max(np.abs(out[:, 0])))
                pr = float(np.max(np.abs(out[:, 1])))
                if pl > self.peak_left:
                    self.peak_left = pl
                if pr > self.peak_right:
                    self.peak_right = pr

        if self.record_ring.accepting:
            self.record_ring.write(out)
        return out


class ZoomBus:
    """Wires decks 0/1, mic (2), and system sound (3) into ZoomMixer."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.mixer = ZoomMixer(output_rate=sample_rate)
        self.deck_sources = [self.mixer.channels[0], self.mixer.channels[1]]
        self.mic_source = self.mixer.channels[2]
        self.system_source = self.mixer.channels[3]
        self._system_suppressed = False
        self._system_operator_gain = 0.8

    def set_system_suppressed(self, suppressed: bool) -> None:
        self._system_suppressed = suppressed
        self.system_source.operator_gain = 0.0 if suppressed else self._system_operator_gain

    def set_system_gain(self, gain: float) -> None:
        self._system_operator_gain = gain
        self.system_source.operator_gain = 0.0 if self._system_suppressed else gain

    def set_videos_gain(self, gain: float) -> None:
        self.deck_sources[0].operator_gain = gain
        self.deck_sources[1].operator_gain = gain

    def set_mic_gain(self, gain: float) -> None:
        self.mic_source.operator_gain = gain


@dataclass(frozen=True)
class AudioDeviceInfo:
    uid: str
    index: int
    name: str
    channels: int
    default_samplerate: int
    hostapi: str
    is_input: bool
    is_virtual_cable: bool = False


VIRTUAL_CABLE_HINTS = ("cable", "voicemeeter", "virtual", "signalvue", "vb-audio", "blackhole")


class AudioRouting:
    """Enumerates Windows audio devices and enforces Program/Preview isolation."""

    def __init__(self, settings: SettingsStore | None = None) -> None:
        self.settings = settings or shared_settings()
        self.outputs: list[AudioDeviceInfo] = []
        self.inputs: list[AudioDeviceInfo] = []
        self.system_default_output_uid: str | None = None
        self.system_default_output_name: str = "System Default"
        self.program_uid: str | None = self.settings.get("audio.program.uid")
        self.preview_uid: str | None = self.settings.get("audio.preview.uid")
        self.known_names: dict[str, str] = dict(self.settings.get("audio.knownNames") or {})
        self.on_change: list[Callable[[], None]] = []
        self.refresh()

    def refresh(self) -> None:
        self.outputs = []
        self.inputs = []
        if sd is None:
            return
        try:
            hostapis = sd.query_hostapis()
            devices = sd.query_devices()
            _default_in, default_out = sd.default.device
        except Exception:
            return

        # Prefer WASAPI on Windows, fall back to all host APIs if none
        wasapi_idx = None
        for idx, api in enumerate(hostapis):
            if "wasapi" in str(api.get("name", "")).lower():
                wasapi_idx = idx
                break

        seen_out: set[str] = set()
        seen_in: set[str] = set()

        for i, dev in enumerate(devices):
            api_idx = int(dev.get("hostapi", 0))
            if wasapi_idx is not None and api_idx != wasapi_idx:
                continue
            api_name = str(hostapis[api_idx].get("name", "")) if api_idx < len(hostapis) else ""
            name = str(dev.get("name", f"Device {i}")).strip()
            sr = int(dev.get("default_samplerate", SAMPLE_RATE) or SAMPLE_RATE)
            low = name.lower()
            is_vc = any(h in low for h in VIRTUAL_CABLE_HINTS)

            max_out = int(dev.get("max_output_channels", 0))
            if max_out > 0 and name not in seen_out:
                uid = f"out:{name}"
                seen_out.add(name)
                info = AudioDeviceInfo(
                    uid=uid,
                    index=i,
                    name=name,
                    channels=max_out,
                    default_samplerate=sr,
                    hostapi=api_name,
                    is_input=False,
                    is_virtual_cable=is_vc,
                )
                self.outputs.append(info)
                self.known_names[uid] = name
                if i == default_out:
                    self.system_default_output_uid = uid
                    self.system_default_output_name = name

            max_in = int(dev.get("max_input_channels", 0))
            if max_in > 0 and name not in seen_in:
                uid = f"in:{name}"
                seen_in.add(name)
                info = AudioDeviceInfo(
                    uid=uid,
                    index=i,
                    name=name,
                    channels=max_in,
                    default_samplerate=sr,
                    hostapi=api_name,
                    is_input=True,
                    is_virtual_cable=is_vc,
                )
                self.inputs.append(info)
                self.known_names[uid] = name

        # Fallback if WASAPI yielded nothing (e.g., headless test env)
        if not self.outputs and wasapi_idx is not None:
            for i, dev in enumerate(devices):
                name = str(dev.get("name", f"Device {i}")).strip()
                max_out = int(dev.get("max_output_channels", 0))
                if max_out > 0 and name not in seen_out:
                    uid = f"out:{name}"
                    seen_out.add(name)
                    self.outputs.append(
                        AudioDeviceInfo(
                            uid=uid,
                            index=i,
                            name=name,
                            channels=max_out,
                            default_samplerate=int(dev.get("default_samplerate", SAMPLE_RATE)),
                            hostapi="",
                            is_input=False,
                            is_virtual_cable=any(h in name.lower() for h in VIRTUAL_CABLE_HINTS),
                        )
                    )
                    if i == default_out:
                        self.system_default_output_uid = uid
                        self.system_default_output_name = name

        if self.system_default_output_uid is None and self.outputs:
            self.system_default_output_uid = self.outputs[0].uid
            self.system_default_output_name = self.outputs[0].name

        self.settings.set("audio.knownNames", self.known_names)
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass

    def find_output(self, uid: str | None) -> AudioDeviceInfo | None:
        if not uid:
            return None
        for d in self.outputs:
            if d.uid == uid:
                return d
        return None

    def find_input(self, uid: str | None) -> AudioDeviceInfo | None:
        if not uid:
            return None
        for d in self.inputs:
            if d.uid == uid:
                return d
        return None

    def set_program_uid(self, uid: str | None) -> None:
        self.program_uid = uid
        self.settings.set("audio.program.uid", uid)
        for cb in list(self.on_change):
            cb()

    def set_preview_uid(self, uid: str | None) -> None:
        self.preview_uid = uid
        self.settings.set("audio.preview.uid", uid)
        for cb in list(self.on_change):
            cb()

    @property
    def program_missing(self) -> bool:
        return self.program_uid is not None and self.find_output(self.program_uid) is None

    @property
    def preview_missing(self) -> bool:
        return self.preview_uid is not None and self.find_output(self.preview_uid) is None

    @property
    def program_delay_key(self) -> str:
        """Effective Program output UID (falls back to system default if unset or unplugged)."""
        if self.program_uid and self.find_output(self.program_uid) is not None:
            return self.program_uid
        return self.system_default_output_uid or "default"

    def footprint(self, uid: str | None) -> set[str]:
        if not uid:
            return set()
        return {uid}

    @property
    def preview_overlaps_program(self) -> bool:
        if not self.preview_uid:
            return False
        return bool(self.footprint(self.preview_uid) & self.footprint(self.program_delay_key))

    @property
    def preview_device_uid(self) -> str | None:
        """Safety invariant: Preview is NEVER allowed onto the same device as Program."""
        if not self.preview_uid:
            return None
        if self.preview_missing or self.preview_overlaps_program:
            return None
        return self.preview_uid

    def virtual_cable_outputs(self) -> list[AudioDeviceInfo]:
        return [d for d in self.outputs if d.is_virtual_cable]


def _wasapi_auto_convert_for(device_index: int | None) -> object | None:
    """Return WasapiSettings(auto_convert=True) when opening a WASAPI device so non-48kHz devices stay exact 1.0x speed."""
    if sd is None or not hasattr(sd, "WasapiSettings"):
        return None
    try:
        idx = device_index
        if idx is None:
            _di, default_out = sd.default.device
            idx = int(default_out) if default_out is not None and int(default_out) >= 0 else None
        if idx is None:
            return None
        dev = sd.query_devices(idx)
        api = sd.query_hostapis(int(dev.get("hostapi", 0)))
        if "wasapi" in str(api.get("name", "")).lower():
            return sd.WasapiSettings(auto_convert=True)
    except Exception:
        pass
    return None


class DeckOutputRunner:
    """Plays mixed float32 stereo audio from deck rings to a chosen Windows output device."""

    def __init__(self, name: str, routing: AudioRouting, is_program: bool) -> None:
        self.name = name
        self.routing = routing
        self.is_program = is_program
        self._lock = threading.Lock()
        self._peak_lock = threading.Lock()
        self._peak_queue: deque[tuple[float, float, float]] = deque(maxlen=128)
        self._stream_latency: float = 0.0
        self._rings: list[tuple[StereoRing, Callable[[], float]]] = []
        self._stream: object | None = None
        self._device_uid: str | None = None
        self.record_ring: StereoRing | None = None
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    def _record_peaks(self, out: np.ndarray, dac_delay_s: float = 0.0) -> None:
        if out.size == 0:
            return
        pl = float(np.max(np.abs(out[:, 0])))
        pr = float(np.max(np.abs(out[:, 1])))
        delay = max(0.0, min(0.5, float(dac_delay_s)))
        due = time.monotonic() + delay
        with self._peak_lock:
            if self._peak_queue and due < self._peak_queue[-1][0]:
                due = self._peak_queue[-1][0]
            self._peak_queue.append((due, pl, pr))

    def take_peaks(self, now: float | None = None) -> tuple[float, float]:
        """Return stereo peaks whose scheduled DAC playback time has arrived."""
        t = time.monotonic() if now is None else float(now)
        ml = 0.0
        mr = 0.0
        with self._peak_lock:
            while self._peak_queue and self._peak_queue[0][0] <= t:
                _due, pl, pr = self._peak_queue.popleft()
                if pl > ml:
                    ml = pl
                if pr > mr:
                    mr = pr
        return (ml, mr)

    def clear_peaks(self) -> None:
        with self._peak_lock:
            self._peak_queue.clear()

    def set_sources(self, sources: list[tuple[StereoRing, Callable[[], float]]]) -> None:
        with self._lock:
            self._rings = list(sources)

    def start(self, device_uid: str | None) -> None:
        if device_uid == self._device_uid and self._running:
            return
        self.stop()
        self._device_uid = device_uid
        if sd is None:
            return
        if not self.is_program and device_uid is None:
            # Preview is silent when no output device is chosen
            return

        dev_index: int | None = None
        if device_uid is not None:
            info = self.routing.find_output(device_uid)
            if info is not None:
                dev_index = info.index
            elif not self.is_program:
                return

        def _callback(outdata: np.ndarray, frames: int, _time_info: object, _status: object) -> None:
            mix = np.zeros((frames, 2), dtype=np.float32)
            with self._lock:
                sources = list(self._rings)
            for ring, gain_fn in sources:
                data = ring.read(frames)
                g = float(gain_fn())
                if g > 0.0:
                    mix += data * g
            out = soft_limit(mix)
            dac_delay = 0.0
            try:
                dac_t = float(getattr(_time_info, "outputBufferDacTime", 0.0) or 0.0)
                cur_t = float(getattr(_time_info, "currentTime", 0.0) or 0.0)
                if dac_t > cur_t:
                    dac_delay = dac_t - cur_t
            except Exception:
                pass
            if dac_delay <= 0.0:
                dac_delay = self._stream_latency
            self._record_peaks(out, dac_delay)
            if self.record_ring is not None and self.record_ring.accepting:
                self.record_ring.write(out)
            outdata[:] = out

        extra = _wasapi_auto_convert_for(dev_index)
        try:
            self._stream = sd.OutputStream(
                samplerate=SAMPLE_RATE,
                blocksize=BLOCK_FRAMES,
                device=dev_index,
                channels=2,
                dtype="float32",
                extra_settings=extra,
                callback=_callback,
            )
            self._stream.start()
            self._stream_latency = max(0.0, min(0.5, float(getattr(self._stream, "latency", 0.0) or 0.0)))
            self._running = True
        except Exception:
            try:
                self._stream = sd.OutputStream(
                    samplerate=SAMPLE_RATE,
                    blocksize=BLOCK_FRAMES,
                    device=dev_index,
                    channels=2,
                    dtype="float32",
                    callback=_callback,
                )
                self._stream.start()
                self._stream_latency = max(0.0, min(0.5, float(getattr(self._stream, "latency", 0.0) or 0.0)))
                self._running = True
            except Exception:
                self._stream = None
                self._stream_latency = 0.0
                self._running = False

    def stop(self) -> None:
        self._running = False
        self._stream_latency = 0.0
        self.clear_peaks()
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass


class MicInput:
    """Captures microphone input into ZoomBus.mic_source when both Mic & Video Call are on."""

    def __init__(self, routing: AudioRouting, bus: ZoomBus, settings: SettingsStore | None = None) -> None:
        self.routing = routing
        self.bus = bus
        self.settings = settings or shared_settings()
        self.selected_uid: str | None = self.settings.get("audio.mic.uid")
        self.channel: int = self.settings.get_int("audio.mic.channel", 0)
        self.stereo: bool = self.settings.get_bool("audio.mic.stereo", False)
        self.is_on: bool = self.settings.get_bool("audio.mic.on", False)
        self.sending_to_zoom: bool = False
        self.status: str = "Off"
        self.is_running: bool = False
        self._stream: object | None = None

    def set_on(self, value: bool) -> None:
        self.is_on = value
        self.settings.set("audio.mic.on", value)
        self.reconcile()

    def set_selected_uid(self, uid: str | None) -> None:
        self.selected_uid = uid
        self.settings.set("audio.mic.uid", uid)
        self.reconcile()

    def set_channel(self, channel: int, stereo: bool) -> None:
        self.channel = max(0, int(channel))
        self.stereo = bool(stereo)
        self.settings.set("audio.mic.channel", self.channel)
        self.settings.set("audio.mic.stereo", self.stereo)
        self.reconcile()

    def set_sending(self, sending: bool) -> None:
        self.sending_to_zoom = sending
        self.reconcile()

    def reconcile(self) -> None:
        self.stop()
        if not self.is_on or not self.sending_to_zoom:
            self.bus.mic_source.active = False
            self.bus.mic_source.delay.reset()
            self.status = "Off"
            return

        dev = self.routing.find_input(self.selected_uid)
        if dev is None:
            self.bus.mic_source.active = False
            self.status = "Choose a microphone in Settings → Audio."
            return
        if sd is None:
            self.status = "Audio engine unavailable."
            return

        ch_count = max(1, dev.channels)
        first = min(self.channel, max(0, ch_count - (2 if self.stereo else 1)))
        want_stereo = self.stereo and ch_count >= 2

        def _cb(indata: np.ndarray, _frames: int, _ti: object, _st: object) -> None:
            if want_stereo:
                pair = indata[:, first : first + 2]
            else:
                mono = indata[:, first]
                pair = np.stack([mono, mono], axis=-1)
            self.bus.mic_source.ring.write(pair)

        try:
            self.bus.mic_source.ring.clear()
            self.bus.mic_source.delay.reset()
            self.bus.mic_source.active = True
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                blocksize=BLOCK_FRAMES,
                device=dev.index,
                channels=ch_count,
                dtype="float32",
                extra_settings=_wasapi_auto_convert_for(dev.index),
                callback=_cb,
            )
            self._stream.start()
            self.is_running = True
            self.status = f"Listening on {dev.name}"
        except Exception as exc:
            self.bus.mic_source.active = False
            self.is_running = False
            self.status = f"Could not open microphone: {exc}"

    def stop(self) -> None:
        self.is_running = False
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass


class SystemSound:
    """Captures Windows system sound (WASAPI loopback when supported) into ZoomBus."""

    def __init__(self, routing: AudioRouting, bus: ZoomBus, settings: SettingsStore | None = None) -> None:
        self.routing = routing
        self.bus = bus
        self.settings = settings or shared_settings()
        self.is_on: bool = self.settings.get_bool("audio.system.on", False)
        self.sending_to_zoom: bool = False
        self.status: str = "Off"
        self.failed: bool = False
        self.is_running: bool = False
        self._stream: object | None = None

    def set_on(self, value: bool) -> None:
        self.is_on = value
        self.settings.set("audio.system.on", value)
        self.reconcile()

    def set_sending(self, sending: bool) -> None:
        self.sending_to_zoom = sending
        self.reconcile()

    def reconcile(self) -> None:
        self.stop()
        self.failed = False
        if not self.is_on or not self.sending_to_zoom:
            self.bus.system_source.active = False
            self.bus.system_source.delay.reset()
            self.status = "Off"
            return

        # Windows PortAudio loopback requires WasapiSettings(loopback=True) on sounddevice if supported
        if sd is None or not hasattr(sd, "WasapiSettings"):
            self.bus.system_source.active = False
            self.status = "System loopback audio is not supported by this PortAudio build."
            self.failed = True
            return

        out_dev = self.routing.find_output(self.routing.system_default_output_uid)
        if out_dev is None:
            self.bus.system_source.active = False
            self.status = "No default audio device found."
            self.failed = True
            return

        try:
            wasapi = sd.WasapiSettings(auto_convert=True)
            if not hasattr(wasapi, "loopback"):
                self.bus.system_source.active = False
                self.status = (
                    "Windows system loopback requires a loopback-enabled audio device (e.g. Stereo Mix)."
                )
                return
            self.bus.system_source.ring.clear()
            self.bus.system_source.delay.reset()
            self.bus.system_source.active = True
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                blocksize=BLOCK_FRAMES,
                device=out_dev.index,
                channels=2,
                dtype="float32",
                extra_settings=wasapi,
                callback=lambda indata, _f, _t, _s: self.bus.system_source.ring.write(indata),
            )
            self._stream.start()
            self.is_running = True
            self.status = f"Capturing system sound ({SAMPLE_RATE // 1000} kHz)"
        except Exception as exc:
            self.bus.system_source.active = False
            self.failed = True
            self.status = f"System sound unavailable: {exc}"

    def stop(self) -> None:
        self.is_running = False
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass


class ZoomFeed:
    """Outputs ZoomBus.mixer to the chosen conferencing virtual audio device with conflict checks."""

    def __init__(
        self,
        routing: AudioRouting,
        bus: ZoomBus,
        mic: MicInput,
        system: SystemSound,
        settings: SettingsStore | None = None,
    ) -> None:
        self.routing = routing
        self.bus = bus
        self.mic = mic
        self.system = system
        self.settings = settings or shared_settings()

        self.is_on: bool = self.settings.get_bool("zoom.on", False)
        self.output_uid: str | None = self.settings.get("zoom.output.uid")
        self.videos_level: float = self.settings.get_float("zoom.videos.level", 0.8)
        self.videos_muted: bool = self.settings.get_bool("zoom.videos.muted", False)
        self.mic_level: float = self.settings.get_float("zoom.mic.level", 1.0)
        self.mic_muted: bool = self.settings.get_bool("zoom.mic.muted", False)
        self.system_level: float = self.settings.get_float("zoom.system.level", 0.8)
        self.system_muted: bool = self.settings.get_bool("zoom.system.muted", False)
        self.delay_ms: int = max(0, min(MAX_DELAY_MS, self.settings.get_int("zoom.delay.ms", 0)))

        # Auto-pick a virtual audio cable (e.g., VB-Cable / VoiceMeeter) if unset
        if self.output_uid is None:
            vc = self.routing.virtual_cable_outputs()
            if vc:
                self.output_uid = vc[0].uid

        self.status: str = "Off"
        self.warning: str | None = None
        self.is_running: bool = False
        self._stream: object | None = None
        self.meter = MeterModel()
        self.mic_meter = MeterModel()
        self.system_meter = MeterModel()

        self._apply_gains()
        self.bus.mixer.delay_ms = self.delay_ms

    def _apply_gains(self) -> None:
        self.bus.set_videos_gain(0.0 if self.videos_muted else self.videos_level)
        self.bus.set_mic_gain(0.0 if self.mic_muted else self.mic_level)
        self.bus.set_system_gain(0.0 if self.system_muted else self.system_level)

    def conflict(self, uid: str | None) -> str | None:
        """Enforce SignalVue feedback/leak safety rules."""
        if not uid:
            return None
        fp = self.routing.footprint(uid)
        if fp & self.routing.footprint(self.routing.program_delay_key):
            return "Cannot send video call audio to the same output device as Program."
        if self.routing.preview_device_uid and (fp & self.routing.footprint(self.routing.preview_device_uid)):
            return "Cannot send video call audio to the same output device as Preview."
        if self.mic.is_on and self.mic.selected_uid:
            # Compare device base name (ignoring in:/out: prefix)
            out_name = uid.split(":", 1)[-1].lower()
            in_name = self.mic.selected_uid.split(":", 1)[-1].lower()
            if out_name == in_name:
                return "Cannot send video call audio back into the active Microphone device."
        return None

    def set_on(self, value: bool) -> None:
        self.is_on = value
        self.settings.set("zoom.on", value)
        self.reconcile()

    def set_output_uid(self, uid: str | None) -> None:
        self.output_uid = uid
        self.settings.set("zoom.output.uid", uid)
        self.reconcile()

    def set_delay_ms(self, ms: int) -> None:
        self.delay_ms = max(0, min(MAX_DELAY_MS, int(ms)))
        self.settings.set("zoom.delay.ms", self.delay_ms)
        self.bus.mixer.delay_ms = self.delay_ms

    def set_videos_level(self, level: float) -> None:
        self.videos_level = max(0.0, min(1.5, float(level)))
        if self.videos_level > 0 and self.videos_muted:
            self.videos_muted = False
            self.settings.set("zoom.videos.muted", False)
        self.settings.set("zoom.videos.level", self.videos_level)
        self._apply_gains()

    def set_videos_muted(self, muted: bool) -> None:
        self.videos_muted = bool(muted)
        self.settings.set("zoom.videos.muted", self.videos_muted)
        self._apply_gains()

    def set_mic_level(self, level: float) -> None:
        self.mic_level = max(0.0, min(1.5, float(level)))
        if self.mic_level > 0 and self.mic_muted:
            self.mic_muted = False
            self.settings.set("zoom.mic.muted", False)
        self.settings.set("zoom.mic.level", self.mic_level)
        self._apply_gains()

    def set_mic_muted(self, muted: bool) -> None:
        self.mic_muted = bool(muted)
        self.settings.set("zoom.mic.muted", self.mic_muted)
        self._apply_gains()

    def set_system_level(self, level: float) -> None:
        self.system_level = max(0.0, min(1.5, float(level)))
        if self.system_level > 0 and self.system_muted:
            self.system_muted = False
            self.settings.set("zoom.system.muted", False)
        self.settings.set("zoom.system.level", self.system_level)
        self._apply_gains()

    def set_system_muted(self, muted: bool) -> None:
        self.system_muted = bool(muted)
        self.settings.set("zoom.system.muted", self.system_muted)
        self._apply_gains()

    def poll_meters(self) -> None:
        l, r = self.bus.mixer.take_peaks()
        self.meter.update(l, r)
        ml, mr = self.bus.mic_source.take_peaks()
        self.mic_meter.update(ml, mr)
        sl, sr = self.bus.system_source.take_peaks()
        self.system_meter.update(sl, sr)

    def reconcile(self) -> None:
        self.stop()
        self.warning = None
        self._apply_gains()
        if not self.is_on:
            self.mic.set_sending(False)
            self.system.set_sending(False)
            self.status = "Off"
            AwakeHold.release("zoom_feed")
            return

        if not self.output_uid:
            self.mic.set_sending(False)
            self.system.set_sending(False)
            self.status = "Choose a virtual audio device (e.g. VB-Cable Input) in Settings → Audio."
            return

        conflict_msg = self.conflict(self.output_uid)
        if conflict_msg:
            self.mic.set_sending(False)
            self.system.set_sending(False)
            self.status = conflict_msg
            return

        dev = self.routing.find_output(self.output_uid)
        if dev is None:
            self.mic.set_sending(False)
            self.system.set_sending(False)
            self.status = "Selected video conferencing output device is not connected."
            return

        if self.output_uid == self.routing.system_default_output_uid:
            self.warning = (
                "This device is Windows’s default speaker. Set your call app’s speaker to "
                "headphones or hall speakers so the call does not hear itself."
            )

        if sd is None:
            self.status = "Audio engine unavailable."
            return

        def _cb(outdata: np.ndarray, frames: int, _ti: object, _st: object) -> None:
            outdata[:] = self.bus.mixer.render(frames)

        try:
            self._stream = sd.OutputStream(
                samplerate=SAMPLE_RATE,
                blocksize=BLOCK_FRAMES,
                device=dev.index,
                channels=2,
                dtype="float32",
                extra_settings=_wasapi_auto_convert_for(dev.index),
                callback=_cb,
            )
            self._stream.start()
            self.is_running = True
            self.status = f"Sending to {dev.name} at {SAMPLE_RATE // 1000} kHz."
            self.mic.set_sending(True)
            self.system.set_sending(True)
            AwakeHold.set("zoom_feed", AwakeLevel.SYSTEM)
        except Exception as exc:
            self.is_running = False
            self.status = f"Could not start call audio: {exc}"
            self.mic.set_sending(False)
            self.system.set_sending(False)

    def stop(self) -> None:
        self.is_running = False
        AwakeHold.release("zoom_feed")
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
