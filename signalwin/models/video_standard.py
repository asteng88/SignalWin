"""VideoStandard and VirtualFormat models (port of VideoStandard.swift & VirtualFormat.swift)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class VideoFamily(str, Enum):
    HD1080P = "1080p"
    HD1080I = "1080i"
    HD720P = "720p"
    SD525 = "SD NTSC (525i)"
    SD625 = "SD PAL (625i)"


@dataclass(frozen=True)
class VideoStandard:
    family: VideoFamily
    width: int
    height: int
    rate: float
    interlaced: bool

    @property
    def id(self) -> str:
        tag = "i" if self.interlaced else "p"
        rate_str = f"{self.rate:g}"
        if self.family is VideoFamily.SD525:
            return f"525i{rate_str}"
        if self.family is VideoFamily.SD625:
            return f"625i{rate_str}"
        return f"{self.height}{tag}{rate_str}"

    @property
    def rate_label(self) -> str:
        unit = "fields/s" if self.interlaced else "fps"
        return f"{self.rate:g} {unit}"

    @classmethod
    def all_standards(cls) -> list["VideoStandard"]:
        return [
            # 1080p
            cls(VideoFamily.HD1080P, 1920, 1080, 23.98, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 24.0, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 25.0, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 29.97, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 30.0, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 47.95, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 48.0, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 50.0, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 59.94, False),
            cls(VideoFamily.HD1080P, 1920, 1080, 60.0, False),
            # 1080i
            cls(VideoFamily.HD1080I, 1920, 1080, 50.0, True),
            cls(VideoFamily.HD1080I, 1920, 1080, 59.94, True),
            cls(VideoFamily.HD1080I, 1920, 1080, 60.0, True),
            # 720p
            cls(VideoFamily.HD720P, 1280, 720, 50.0, False),
            cls(VideoFamily.HD720P, 1280, 720, 59.94, False),
            cls(VideoFamily.HD720P, 1280, 720, 60.0, False),
            # SD
            cls(VideoFamily.SD525, 720, 480, 59.94, True),
            cls(VideoFamily.SD625, 720, 576, 50.0, True),
        ]

    @classmethod
    def for_family(cls, family: VideoFamily) -> list["VideoStandard"]:
        return [s for s in cls.all_standards() if s.family is family]

    @classmethod
    def matching(cls, width: int, height: int, rate: float, interlaced: bool) -> "VideoStandard | None":
        for std in cls.all_standards():
            if std.width == width and std.height == height and std.interlaced == interlaced:
                if abs(std.rate - rate) <= 0.015:
                    return std
        return None


@dataclass(frozen=True)
class VirtualFormat:
    width: int
    height: int
    rate: int

    SIZES: tuple[tuple[int, int], ...] = (
        (1280, 720),
        (1920, 1080),
        (2560, 1440),
        (3840, 2160),
    )
    RATES: tuple[int, ...] = (24, 25, 30, 50, 60)

    @property
    def id(self) -> str:
        return f"{self.width}x{self.height}@{self.rate}"

    @property
    def label(self) -> str:
        return f"{self.height}p{self.rate}"
