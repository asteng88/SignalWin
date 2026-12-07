"""RecordingManager — PyAV H.264+AAC (.mp4) and AAC (.m4a) recording with QuitGuard.

Ports: RecordingManager.swift, RecordingFile.swift, RecordingAudio.swift,
RecordingCallFeed.swift, and QuitGuard.swift.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Callable

import av
import numpy as np

from .audio_engine import SAMPLE_RATE, StereoRing
from .awake_hold import AwakeHold, AwakeLevel
from .compositor import render_preview, render_program
from .display_manager import OutputSource, ScreenRouter
from .media_manager import MediaManager
from .settings_store import SettingsStore, default_recordings_folder, shared_settings
from .virtual_camera import VirtualCameraManager, VirtualCameraSource


class RecordingKind(str, Enum):
    AUDIO_VIDEO = "Audio and video"
    AUDIO_ONLY = "Audio only"

    @classmethod
    def from_raw(cls, raw: str | None) -> "RecordingKind":
        for k in cls:
            if k.value == raw:
                return k
        return cls.AUDIO_VIDEO


class RecordingSound(str, Enum):
    SIGNALVUE = "SignalWin’s sound"
    CALL_MIX = "Video-call mix"

    @classmethod
    def from_raw(cls, raw: str | None) -> "RecordingSound":
        if raw in ("Video-call mix", "callMix"):
            return cls.CALL_MIX
        return cls.SIGNALVUE


class RecordingManager:
    """Records Program/Output/Call video + audio (.mp4) or audio-only (.m4a) via PyAV."""

    def __init__(
        self,
        media: MediaManager,
        screens: ScreenRouter,
        vcam: VirtualCameraManager,
        settings: SettingsStore | None = None,
    ) -> None:
        self.media = media
        self.screens = screens
        self.vcam = vcam
        self.settings = settings or shared_settings()

        self.kind: RecordingKind = RecordingKind.from_raw(self.settings.get("record.kind"))
        self.sound: RecordingSound = RecordingSound.from_raw(self.settings.get("record.sound"))
        saved_folder = self.settings.get("record.folder")
        self.folder: Path = Path(saved_folder) if saved_folder else default_recordings_folder()
        self.folder_history: list[str] = list(self.settings.get("record.folders") or [])
        self._remember_folder(self.folder)

        self.is_recording: bool = False
        self.is_busy: bool = False
        self.started_at: float = 0.0
        self.status: str = ""
        self.is_error: bool = False
        self.last_file: Path | None = None
        self.meter_uses_call_mix: bool = False
        self.on_change: list[Callable[[], None]] = []

        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._done_ev = threading.Event()
        self._done_ev.set()

    def _remember_folder(self, folder: Path) -> None:
        s = str(folder)
        if s not in self.folder_history:
            self.folder_history.append(s)
            self.settings.set("record.folders", self.folder_history)

    def set_kind(self, kind: RecordingKind) -> None:
        self.kind = kind
        self.settings.set("record.kind", kind.value)
        self._notify()

    def set_sound(self, sound: RecordingSound) -> None:
        self.sound = sound
        self.settings.set("record.sound", sound.value)
        self._notify()

    def set_folder(self, folder: Path) -> None:
        self.folder = folder
        self.settings.set("record.folder", str(folder))
        self._remember_folder(folder)
        self._notify()

    @property
    def elapsed_seconds(self) -> float:
        if not self.is_recording:
            return 0.0
        return max(0.0, time.monotonic() - self.started_at)

    @property
    def needs_finishing(self) -> bool:
        return self.is_recording or not self._done_ev.is_set()

    def _next_output_file(self, ext: str) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("SignalWin %Y-%m-%d %H.%M.%S")
        cand = self.folder / f"{stamp}.{ext}"
        n = 2
        while cand.exists():
            cand = self.folder / f"{stamp} {n}.{ext}"
            n += 1
        return cand

    def toggle(self) -> None:
        if self.is_recording:
            self.stop()
        else:
            self.start()

    def start(self) -> bool:
        if self.is_recording or self.is_busy:
            return False

        self.is_error = False
        self.status = ""

        if self.kind is RecordingKind.AUDIO_ONLY:
            use_call_mix = self.sound is RecordingSound.CALL_MIX
            if use_call_mix and not self.media.zoom.is_running:
                self.is_error = True
                self.status = "Turn on Send to Video Conferencing to record the video-call mix."
                self._notify()
                return False
            out_path = self._next_output_file("m4a")
            self.meter_uses_call_mix = use_call_mix
            self._launch_audio_only(out_path, use_call_mix)
            return True

        # Audio + Video
        active_screens = self.screens.active_outputs()
        if active_screens:
            disp, cfg = active_screens[0]
            out_path = self._next_output_file("mp4")
            self.meter_uses_call_mix = False
            self._launch_video(
                out_path,
                source=cfg.source,
                width=min(1920, disp.width),
                height=min(1080, disp.height),
                use_call_mix=False,
                camera_backdrop=False,
            )
            return True

        if self.vcam.is_sending:
            out_path = self._next_output_file("mp4")
            use_call_mix = self.media.zoom.is_running
            self.meter_uses_call_mix = use_call_mix
            src = OutputSource.PREVIEW if self.vcam.source is VirtualCameraSource.PREVIEW else OutputSource.PROGRAM
            self._launch_video(
                out_path,
                source=src,
                width=1280,
                height=720,
                use_call_mix=use_call_mix,
                camera_backdrop=(self.vcam.source is VirtualCameraSource.CAMERA_AND_MEDIA),
            )
            return True

        # Fallback: record Program directly at 1280x720 so Windows users with 1 screen can still record easily!
        out_path = self._next_output_file("mp4")
        self.meter_uses_call_mix = False
        self._launch_video(
            out_path,
            source=OutputSource.PROGRAM,
            width=1280,
            height=720,
            use_call_mix=False,
            camera_backdrop=False,
        )
        return True

    def stop(self) -> None:
        if not self.is_recording:
            return
        self.is_busy = True
        self._stop_ev.set()
        self._notify()

    def shut_down(self, timeout: float = 30.0) -> bool:
        """Stop active recording cleanly and wait up to timeout seconds for finalization."""
        if self.is_recording:
            self.stop()
        return self._done_ev.wait(timeout=timeout)

    def _acquire_audio_ring(self, use_call_mix: bool) -> StereoRing:
        if use_call_mix:
            ring = self.media.zoom_bus.mixer.record_ring
            ring.clear()
            ring.accepting = True
            return ring
        ring = StereoRing(capacity=96_000, sample_rate=SAMPLE_RATE)
        ring.accepting = True
        self.media.program_audio.record_ring = ring
        return ring

    def _release_audio_ring(self, use_call_mix: bool) -> None:
        if use_call_mix:
            self.media.zoom_bus.mixer.record_ring.accepting = False
        else:
            if self.media.program_audio.record_ring is not None:
                self.media.program_audio.record_ring.accepting = False
                self.media.program_audio.record_ring = None

    def _launch_audio_only(self, out_path: Path, use_call_mix: bool) -> None:
        self._stop_ev.clear()
        self._done_ev.clear()
        self.is_recording = True
        self.started_at = time.monotonic()
        self.status = f"Recording audio to {out_path.name}…"
        AwakeHold.set("recording", AwakeLevel.SYSTEM)
        self._notify()

        def _worker() -> None:
            ring = self._acquire_audio_ring(use_call_mix)
            try:
                with av.open(str(out_path), mode="w", format="ipod") as container:
                    astream = container.add_stream("aac", rate=SAMPLE_RATE)
                    astream.layout = "stereo"
                    astream.bit_rate = 192_000
                    pts = 0
                    chunk = 1024
                    while not self._stop_ev.is_set():
                        if ring.available() < chunk:
                            self._stop_ev.wait(0.01)
                            continue
                        data = ring.read(chunk)
                        planar = np.ascontiguousarray(data.T, dtype=np.float32)
                        aframe = av.AudioFrame.from_ndarray(planar, format="fltp", layout="stereo")
                        aframe.sample_rate = SAMPLE_RATE
                        aframe.pts = pts
                        pts += chunk
                        for pkt in astream.encode(aframe):
                            container.mux(pkt)
                    rem = ring.available()
                    if rem > 0:
                        data = ring.read(rem)
                        planar = np.ascontiguousarray(data.T, dtype=np.float32)
                        aframe = av.AudioFrame.from_ndarray(planar, format="fltp", layout="stereo")
                        aframe.sample_rate = SAMPLE_RATE
                        aframe.pts = pts
                        for pkt in astream.encode(aframe):
                            container.mux(pkt)
                    for pkt in astream.encode():
                        container.mux(pkt)
                self.last_file = out_path
                self.is_error = False
                self.status = f"Saved recording: {out_path.name}"
            except Exception as exc:
                self.is_error = True
                self.status = f"Recording failed: {exc}"
            finally:
                self._release_audio_ring(use_call_mix)
                self.is_recording = False
                self.is_busy = False
                AwakeHold.release("recording")
                self._done_ev.set()
                self._notify()

        self._thread = threading.Thread(target=_worker, name="signalwin-rec-audio", daemon=True)
        self._thread.start()

    def _launch_video(
        self,
        out_path: Path,
        source: OutputSource,
        width: int,
        height: int,
        use_call_mix: bool,
        camera_backdrop: bool,
    ) -> None:
        # Ensure even dimensions for H.264 yuv420p
        w = max(320, width - (width % 2))
        h = max(180, height - (height % 2))
        fps = 30
        self._stop_ev.clear()
        self._done_ev.clear()
        self.is_recording = True
        self.started_at = time.monotonic()
        self.status = f"Recording video to {out_path.name}…"
        AwakeHold.set("recording", AwakeLevel.DISPLAY)
        self._notify()

        def _worker() -> None:
            ring = self._acquire_audio_ring(use_call_mix)
            try:
                # Fragmented MP4 options ensure file remains playable even if app crashes
                opts = {"movflags": "frag_keyframe+empty_moov+default_base_moof"}
                with av.open(str(out_path), mode="w", options=opts) as container:
                    vstream = container.add_stream("libx264", rate=fps)
                    vstream.width = w
                    vstream.height = h
                    vstream.pix_fmt = "yuv420p"
                    vstream.bit_rate = 6_000_000
                    vstream.options = {"preset": "veryfast", "tune": "zerolatency"}

                    astream = container.add_stream("aac", rate=SAMPLE_RATE)
                    astream.layout = "stereo"
                    astream.bit_rate = 192_000

                    v_pts = 0
                    a_pts = 0
                    samples_per_frame = SAMPLE_RATE // fps  # 1600 @ 30fps
                    interval = 1.0 / fps

                    while not self._stop_ev.is_set():
                        t0 = time.monotonic()
                        if source is OutputSource.PREVIEW:
                            rgb = render_preview(self.media, w, h)
                        else:
                            rgb = render_program(
                                self.media,
                                w,
                                h,
                                hall=False,
                                camera_backdrop=camera_backdrop,
                            )
                        vframe = av.VideoFrame.from_ndarray(rgb, format="rgb24")
                        vframe.pts = v_pts
                        v_pts += 1
                        for pkt in vstream.encode(vframe):
                            container.mux(pkt)

                        # Drain matching audio chunk (fills silence cleanly if quiet)
                        adata = ring.read(samples_per_frame)
                        planar = np.ascontiguousarray(adata.T, dtype=np.float32)
                        aframe = av.AudioFrame.from_ndarray(planar, format="fltp", layout="stereo")
                        aframe.sample_rate = SAMPLE_RATE
                        aframe.pts = a_pts
                        a_pts += samples_per_frame
                        for pkt in astream.encode(aframe):
                            container.mux(pkt)

                        rem = interval - (time.monotonic() - t0)
                        if rem > 0:
                            self._stop_ev.wait(rem)

                    for pkt in vstream.encode():
                        container.mux(pkt)
                    for pkt in astream.encode():
                        container.mux(pkt)

                self.last_file = out_path
                self.is_error = False
                self.status = f"Saved recording: {out_path.name}"
            except Exception as exc:
                self.is_error = True
                self.status = f"Recording failed: {exc}"
            finally:
                self._release_audio_ring(use_call_mix)
                self.is_recording = False
                self.is_busy = False
                AwakeHold.release("recording")
                self._done_ev.set()
                self._notify()

        self._thread = threading.Thread(target=_worker, name="signalwin-rec-video", daemon=True)
        self._thread.start()

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass
