"""PointerStyle and PointerGeometry models (port of PointerStyle.swift)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .scaling import ScalingMode


class PointerShape(str, Enum):
    HALO = "halo"
    RING = "ring"
    SPOTLIGHT = "spotlight"

    @property
    def title(self) -> str:
        return self.value.capitalize()

    @property
    def detail(self) -> str:
        return {
            PointerShape.HALO: "A soft coloured disc around the pointer",
            PointerShape.RING: "A coloured circle — the picture stays clear inside",
            PointerShape.SPOTLIGHT: "Everything is dimmed except a bright circle around the pointer",
        }[self]


class PointerTint(str, Enum):
    YELLOW = "yellow"
    ORANGE = "orange"
    RED = "red"
    GREEN = "green"
    BLUE = "blue"
    WHITE = "white"

    @property
    def title(self) -> str:
        return self.value.capitalize()

    @property
    def rgb(self) -> tuple[int, int, int]:
        return {
            PointerTint.YELLOW: (255, 217, 0),
            PointerTint.ORANGE: (255, 140, 0),
            PointerTint.RED: (255, 51, 51),
            PointerTint.GREEN: (51, 217, 77),
            PointerTint.BLUE: (51, 128, 255),
            PointerTint.WHITE: (255, 255, 255),
        }[self]


class PointerSize(str, Enum):
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"

    @property
    def title(self) -> str:
        return self.value.capitalize()

    @property
    def radius_fraction(self) -> float:
        return {
            PointerSize.SMALL: 0.028,
            PointerSize.MEDIUM: 0.042,
            PointerSize.LARGE: 0.062,
        }[self]


class CursorMode(str, Enum):
    NORMAL = "normal"
    LARGER = "larger"
    HIDDEN = "hidden"

    @property
    def title(self) -> str:
        return self.value.capitalize()


class IdleHide(str, Enum):
    NEVER = "never"
    THREE = "three"
    FIVE = "five"
    TEN = "ten"

    @property
    def title(self) -> str:
        return {
            IdleHide.NEVER: "Never",
            IdleHide.THREE: "After 3 seconds",
            IdleHide.FIVE: "After 5 seconds",
            IdleHide.TEN: "After 10 seconds",
        }[self]

    @property
    def seconds(self) -> float:
        return {
            IdleHide.NEVER: 0.0,
            IdleHide.THREE: 3.0,
            IdleHide.FIVE: 5.0,
            IdleHide.TEN: 10.0,
        }[self]


@dataclass
class PointerStyle:
    shape: PointerShape = PointerShape.HALO
    tint: PointerTint = PointerTint.YELLOW
    size: PointerSize = PointerSize.MEDIUM
    clicks: bool = True
    cursor: CursorMode = CursorMode.NORMAL
    idle: IdleHide = IdleHide.NEVER


class PointerGeometry:
    @staticmethod
    def normalize(
        px: float,
        py: float,
        rx: float,
        ry: float,
        rw: float,
        rh: float,
    ) -> tuple[float, float] | None:
        if rw <= 0 or rh <= 0:
            return None
        if px < rx or px > rx + rw or py < ry or py > ry + rh:
            return None
        return ((px - rx) / rw, (py - ry) / rh)

    @staticmethod
    def picture_rect(
        aspect: float,
        bounds_w: float,
        bounds_h: float,
        mode: ScalingMode,
    ) -> tuple[float, float, float, float]:
        if bounds_w <= 0 or bounds_h <= 0 or aspect <= 0:
            return (0.0, 0.0, bounds_w, bounds_h)
        if mode is ScalingMode.STRETCH:
            return (0.0, 0.0, bounds_w, bounds_h)
        bounds_aspect = bounds_w / bounds_h
        if mode is ScalingMode.FIT:
            if aspect > bounds_aspect:
                w = bounds_w
                h = bounds_w / aspect
                return (0.0, (bounds_h - h) / 2.0, w, h)
            h = bounds_h
            w = bounds_h * aspect
            return ((bounds_w - w) / 2.0, 0.0, w, h)
        # FILL
        if aspect > bounds_aspect:
            h = bounds_h
            w = bounds_h * aspect
            return ((bounds_w - w) / 2.0, 0.0, w, h)
        w = bounds_w
        h = bounds_w / aspect
        return (0.0, (bounds_h - h) / 2.0, w, h)
