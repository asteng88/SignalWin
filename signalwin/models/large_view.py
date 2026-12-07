"""LargeView and LargeViewLayout models (port of LargeView.swift)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class LargeViewKind(str, Enum):
    PREVIEW = "preview"
    PROGRAM = "program"
    CAMERA = "camera"


@dataclass(frozen=True)
class LargeView:
    kind: LargeViewKind
    camera_id: str | None = None

    @classmethod
    def preview(cls) -> "LargeView":
        return cls(LargeViewKind.PREVIEW)

    @classmethod
    def program(cls) -> "LargeView":
        return cls(LargeViewKind.PROGRAM)

    @classmethod
    def camera(cls, camera_id: str) -> "LargeView":
        return cls(LargeViewKind.CAMERA, camera_id=camera_id)


@dataclass(frozen=True)
class LargeViewLayout:
    big: float
    side: float

    CHROME: float = 88.0
    SIDE_MIN: float = 180.0
    SIDE_MAX: float = 360.0
    SMALLEST: float = 100.0

    @classmethod
    def fit(cls, width: float, height: float, gap: float = 8.0) -> "LargeViewLayout":
        wanted = max(cls.SIDE_MIN, min(cls.SIDE_MAX, width * 0.24))
        by_width = width - gap - wanted
        by_height = (height - cls.CHROME) * (16.0 / 9.0)
        big = max(min(by_width, by_height), cls.SMALLEST)
        side = max(min(wanted, big * 0.6), min(140.0, big))
        return cls(big=big, side=side)
