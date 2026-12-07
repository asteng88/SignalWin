"""SyncTestClip — generates 10s 1280x720 30fps lip-sync flash+beep test video (port of SyncTestClip.swift)."""

from __future__ import annotations

import math
import os
import uuid
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .settings_store import app_data_root


def generate_sync_test_clip(destination: Path | None = None) -> Path:
    """Generate a 10-second 1280x720 30fps MP4 with a 3-frame white flash + 1kHz beep every 1.0s."""
    dest = destination or (app_data_root() / "Sync Test.mp4")
    if dest.is_file() and dest.stat().st_size > 10_000:
        return dest

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".sync-{uuid.uuid4().hex}.mp4"

    width, height = 1280, 720
    fps = 30
    duration_sec = 10
    total_frames = fps * duration_sec
    sample_rate = 48_000

    # Pre-render dark frame and white flash frame
    dark_img = Image.new("RGB", (width, height), (18, 20, 26))
    draw = ImageDraw.Draw(dark_img)
    try:
        font = ImageFont.truetype("segoeui.ttf", 48)
    except Exception:
        font = ImageFont.load_default()
    draw.text((width // 2, height // 2), "AUDIO / VIDEO SYNC TEST", fill=(180, 185, 195), font=font, anchor="mm")
    dark_arr = np.asarray(dark_img, dtype=np.uint8)

    flash_img = Image.new("RGB", (width, height), (255, 255, 255))
    fdraw = ImageDraw.Draw(flash_img)
    fdraw.text((width // 2, height // 2), "FLASH + BEEP", fill=(0, 0, 0), font=font, anchor="mm")
    flash_arr = np.asarray(flash_img, dtype=np.uint8)

    try:
        with av.open(str(tmp), mode="w") as container:
            vstream = container.add_stream("libx264", rate=fps)
            vstream.width = width
            vstream.height = height
            vstream.pix_fmt = "yuv420p"

            astream = container.add_stream("aac", rate=sample_rate)
            astream.layout = "stereo"

            # Encode video frames: 3-frame (100ms) flash at the start of each second
            for i in range(total_frames):
                arr = flash_arr if (i % fps) < 3 else dark_arr
                vframe = av.VideoFrame.from_ndarray(arr, format="rgb24")
                vframe.pts = i
                for pkt in vstream.encode(vframe):
                    container.mux(pkt)
            for pkt in vstream.encode():
                container.mux(pkt)

            # Encode 10s audio: 100ms 1kHz sine wave (0.8 amp) at each second mark
            chunk = 1024
            total_samples = sample_rate * duration_sec
            pos = 0
            while pos < total_samples:
                n = min(chunk, total_samples - pos)
                idx = np.arange(pos, pos + n, dtype=np.float64)
                in_sec = idx % sample_rate
                beep_mask = in_sec < (sample_rate // 10)  # 100ms
                wave = np.where(
                    beep_mask,
                    0.8 * np.sin(2.0 * math.pi * 1000.0 * (in_sec / sample_rate)),
                    0.0,
                ).astype(np.float32)
                stereo = np.stack([wave, wave], axis=0)  # planar fltp (2, n)
                aframe = av.AudioFrame.from_ndarray(stereo, format="fltp", layout="stereo")
                aframe.sample_rate = sample_rate
                aframe.pts = pos
                for pkt in astream.encode(aframe):
                    container.mux(pkt)
                pos += n
            for pkt in astream.encode():
                container.mux(pkt)

        os.replace(tmp, dest)
        return dest
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
