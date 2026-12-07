"""VideoProbe — PyAV video playability, duration, thumbnails, and black-opening skip (port of VideoProbe.swift)."""

from __future__ import annotations

from pathlib import Path

import av
import numpy as np
from PIL import Image


def is_playable(path: Path) -> bool:
    """Return True if PyAV can open the file and find at least one video or audio stream."""
    if not path.is_file():
        return False
    try:
        with av.open(str(path)) as container:
            has_video = any(s.type == "video" for s in container.streams)
            has_audio = any(s.type == "audio" for s in container.streams)
            return has_video or has_audio
    except Exception:
        return False


def probe_duration(path: Path) -> float:
    """Return media duration in seconds (0.0 if unknown)."""
    try:
        with av.open(str(path)) as container:
            if container.duration is not None and container.duration > 0:
                return float(container.duration) / float(av.time_base)
            for s in container.streams:
                if s.duration and s.time_base:
                    return float(s.duration * s.time_base)
    except Exception:
        pass
    return 0.0


def extract_thumbnail(path: Path, at_seconds: float = 0.0, size: tuple[int, int] = (144, 81)) -> Image.Image | None:
    """Extract a thumbnail PIL Image from a video or image file."""
    if not path.is_file():
        return None
    ext = path.suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}:
        try:
            with Image.open(path) as img:
                rgb = img.convert("RGB")
                rgb.thumbnail(size, Image.Resampling.LANCZOS)
                return rgb
        except Exception:
            return None
    try:
        with av.open(str(path)) as container:
            vstream = next((s for s in container.streams if s.type == "video"), None)
            if vstream is None:
                return None
            target = at_seconds if at_seconds > 0 else 1.0
            if container.duration:
                dur = float(container.duration) / float(av.time_base)
                target = min(target, max(0.0, dur * 0.25))
            if target > 0:
                try:
                    container.seek(int(target * av.time_base))
                except Exception:
                    pass
            for frame in container.decode(vstream):
                img = frame.to_image().convert("RGB")
                img.thumbnail(size, Image.Resampling.LANCZOS)
                return img
    except Exception:
        return None
    return None


def _is_attached_pic(stream: av.stream.Stream) -> bool:
    disp = getattr(stream, "disposition", None)
    if disp is None:
        return False
    if isinstance(disp, int):
        return bool(int(disp) & 0x0400)
    if isinstance(getattr(disp, "attached_pic", None), bool):
        return bool(disp.attached_pic)
    try:
        return bool(int(disp) & 0x0400)
    except Exception:
        return False


def first_picture_time(
    path: Path,
    limit: float = 8.0,
    step: float = 0.1,
    threshold: float = 0.04,
) -> float | None:
    """Find first non-black video frame time (port of VideoProbe.firstPictureTime)."""
    try:
        with av.open(str(path)) as container:
            vstream = next((s for s in container.streams if s.type == "video" and not _is_attached_pic(s)), None)
            if vstream is None:
                return None
            samples: list[tuple[float, float]] = []
            last_t = -step
            for frame in container.decode(vstream):
                t = float(frame.pts * vstream.time_base) if frame.pts is not None and vstream.time_base else 0.0
                if t > limit:
                    break
                if t - last_t < step * 0.8:
                    continue
                last_t = t
                arr = frame.reformat(width=96, height=54, format="rgb24").to_ndarray()
                # Sample every other pixel brightness (0..1)
                bright = float(np.mean(arr[::2, ::2]) / 255.0)
                samples.append((t, bright))
            if not samples:
                return None
            first_idx = next((i for i, (_, b) in enumerate(samples) if b > threshold), None)
            if first_idx is None:
                return None
            first_t = samples[first_idx][0]
            # Pass 2: look 3 seconds forward to handle fade-ins (>= 90% of peak)
            window = [s for s in samples[first_idx:] if s[0] <= first_t + 3.0]
            peak = max(b for _, b in window)
            target_b = peak * 0.90
            for t, b in window:
                if b >= target_b:
                    return t
            return first_t
    except Exception:
        return None


def first_sound_time(path: Path, limit: float = 8.0, threshold: float = 0.01) -> float | None:
    """Find first audible sample time so opening music/speech is never clipped."""
    try:
        with av.open(str(path)) as container:
            astream = next((s for s in container.streams if s.type == "audio"), None)
            if astream is None:
                return None
            resampler = av.AudioResampler(format="flt", layout="mono", rate=48_000)
            elapsed_samples = 0
            max_samples = int(limit * 48_000)
            for frame in container.decode(astream):
                for rf in resampler.resample(frame):
                    arr = rf.to_ndarray().reshape(-1)
                    hits = np.flatnonzero(np.abs(arr) >= threshold)
                    if hits.size > 0:
                        return float(elapsed_samples + int(hits[0])) / 48_000.0
                    elapsed_samples += arr.size
                    if elapsed_samples >= max_samples:
                        return None
    except Exception:
        return None
    return None


def start_time_skipping_black(path: Path) -> float:
    """Return optimal start time skipping black opening without clipping early audio."""
    pic = first_picture_time(path)
    if pic is None or pic <= 0.05:
        return 0.0
    snd = first_sound_time(path, limit=min(8.0, pic + 1.0))
    if snd is not None:
        return max(0.0, min(pic, snd - 0.05))
    return max(0.0, pic)
