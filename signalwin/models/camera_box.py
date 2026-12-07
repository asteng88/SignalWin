"""CameraBox PiP placement, snapping, and visibility math (port of CameraBox.swift)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .media_item import MediaItem


class CameraBoxCorner(str, Enum):
    TOP_LEFT = "topLeft"
    TOP_RIGHT = "topRight"
    BOTTOM_LEFT = "bottomLeft"
    BOTTOM_RIGHT = "bottomRight"

    @property
    def title(self) -> str:
        return {
            CameraBoxCorner.TOP_LEFT: "Top left",
            CameraBoxCorner.TOP_RIGHT: "Top right",
            CameraBoxCorner.BOTTOM_LEFT: "Bottom left",
            CameraBoxCorner.BOTTOM_RIGHT: "Bottom right",
        }[self]


class CameraBoxSize(str, Enum):
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"

    @property
    def title(self) -> str:
        return self.value.capitalize()

    @property
    def share(self) -> float:
        return {
            CameraBoxSize.SMALL: 0.20,
            CameraBoxSize.MEDIUM: 0.28,
            CameraBoxSize.LARGE: 0.36,
        }[self]


def _clamp(val: float, lo: float, hi: float, fallback: float) -> float:
    if not math.isfinite(val):
        return fallback
    return max(lo, min(hi, val))


@dataclass(frozen=True)
class CameraBoxPlacement:
    """Normalized Camera Box position and width share."""

    x: float = 1.0
    y: float = 1.0
    width: float = 0.28

    MIN_WIDTH: float = 0.12
    MAX_WIDTH: float = 0.60

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", _clamp(float(self.x), 0.0, 1.0, 1.0))
        object.__setattr__(self, "y", _clamp(float(self.y), 0.0, 1.0, 1.0))
        object.__setattr__(
            self,
            "width",
            _clamp(float(self.width), self.MIN_WIDTH, self.MAX_WIDTH, 0.28),
        )

    @classmethod
    def from_corner_size(
        cls,
        corner: CameraBoxCorner = CameraBoxCorner.BOTTOM_RIGHT,
        size: CameraBoxSize = CameraBoxSize.MEDIUM,
    ) -> "CameraBoxPlacement":
        x = 1.0 if corner in (CameraBoxCorner.TOP_RIGHT, CameraBoxCorner.BOTTOM_RIGHT) else 0.0
        y = 1.0 if corner in (CameraBoxCorner.BOTTOM_LEFT, CameraBoxCorner.BOTTOM_RIGHT) else 0.0
        return cls(x=x, y=y, width=size.share)

    @property
    def corner(self) -> CameraBoxCorner | None:
        tol = 0.0005
        for c in CameraBoxCorner:
            p = CameraBoxPlacement.from_corner_size(c, CameraBoxSize.MEDIUM)
            if abs(self.x - p.x) < tol and abs(self.y - p.y) < tol:
                return c
        return None

    @property
    def size(self) -> CameraBoxSize | None:
        tol = 0.0005
        for s in CameraBoxSize:
            if abs(self.width - s.share) < tol:
                return s
        return None

    def to_list(self) -> list[float]:
        return [self.x, self.y, self.width]

    @classmethod
    def from_list(cls, raw: list[float] | None) -> "CameraBoxPlacement | None":
        if not raw or len(raw) != 3:
            return None
        return cls(x=raw[0], y=raw[1], width=raw[2])


class CameraBox:
    """Pure PiP geometry, snapping, resizing, and visibility rules."""

    MARGIN: float = 0.025
    FADE_SECONDS: float = 0.3
    SNAP: float = 0.025

    @classmethod
    def frame(
        cls,
        picture_w: float,
        picture_h: float,
        place: CameraBoxPlacement,
    ) -> tuple[float, float, float, float]:
        """Return (x, y, w, h) in top-left picture coordinates."""
        if picture_w <= 0 or picture_h <= 0:
            return (0.0, 0.0, 0.0, 0.0)
        gap = picture_w * cls.MARGIN
        tallest = max(picture_h - 2.0 * gap, 0.0)
        w = min(picture_w * place.width, tallest * (16.0 / 9.0))
        h = w * (9.0 / 16.0)
        avail_x = max(picture_w - 2.0 * gap - w, 0.0)
        avail_y = max(picture_h - 2.0 * gap - h, 0.0)
        x = gap + place.x * avail_x
        y = gap + place.y * avail_y
        return (x, y, w, h)

    @classmethod
    def moved(
        cls,
        start: CameraBoxPlacement,
        dx: float,
        dy: float,
        picture_w: float,
        picture_h: float,
    ) -> CameraBoxPlacement:
        if picture_w <= 0 or picture_h <= 0:
            return start
        fx, fy, fw, fh = cls.frame(picture_w, picture_h, start)
        gap = picture_w * cls.MARGIN
        avail_x = max(picture_w - 2.0 * gap - fw, 0.0)
        avail_y = max(picture_h - 2.0 * gap - fh, 0.0)
        nx = (fx + dx - gap) / avail_x if avail_x > 1e-6 else start.x
        ny = (fy + dy - gap) / avail_y if avail_y > 1e-6 else start.y
        nx = max(0.0, min(1.0, nx))
        ny = max(0.0, min(1.0, ny))

        snap_px = cls.SNAP * picture_w
        if avail_x > 1e-6:
            for target in (0.0, 0.5, 1.0):
                if abs(nx - target) * avail_x <= snap_px:
                    nx = target
                    break
        if avail_y > 1e-6:
            for target in (0.0, 0.5, 1.0):
                if abs(ny - target) * avail_y <= snap_px:
                    ny = target
                    break
        return CameraBoxPlacement(x=nx, y=ny, width=start.width)

    @classmethod
    def resized(
        cls,
        start: CameraBoxPlacement,
        pulling: CameraBoxCorner,
        dx: float,
        dy: float,
        picture_w: float,
        picture_h: float,
    ) -> CameraBoxPlacement:
        if picture_w <= 0 or picture_h <= 0:
            return start
        fx, fy, fw, fh = cls.frame(picture_w, picture_h, start)
        gap = picture_w * cls.MARGIN

        # Anchor is opposite corner
        pull_right = pulling in (CameraBoxCorner.TOP_RIGHT, CameraBoxCorner.BOTTOM_RIGHT)
        pull_bottom = pulling in (CameraBoxCorner.BOTTOM_LEFT, CameraBoxCorner.BOTTOM_RIGHT)

        anchor_x = fx if pull_right else (fx + fw)
        anchor_y = fy if pull_bottom else (fy + fh)

        pulled_x = (fx + fw + dx) if pull_right else (fx + dx)
        pulled_y = (fy + fh + dy) if pull_bottom else (fy + dy)

        raw_w = (pulled_x - anchor_x) if pull_right else (anchor_x - pulled_x)
        raw_h = (pulled_y - anchor_y) if pull_bottom else (anchor_y - pulled_y)

        # Keep 16:9 using the dominant drag dimension
        cand_w = max(raw_w, raw_h * (16.0 / 9.0))

        # Clamp by bounds from anchor to margin
        max_w_horiz = (picture_w - gap - anchor_x) if pull_right else (anchor_x - gap)
        max_h_vert = (picture_h - gap - anchor_y) if pull_bottom else (anchor_y - gap)
        max_w_bounds = min(max_w_horiz, max_h_vert * (16.0 / 9.0))

        min_w = picture_w * CameraBoxPlacement.MIN_WIDTH
        max_w = min(picture_w * CameraBoxPlacement.MAX_WIDTH, max_w_bounds)
        new_w = max(min_w, min(max_w, cand_w))

        # Snap width to named sizes within (SNAP / 2) * picture_w
        snap_w = (cls.SNAP / 2.0) * picture_w
        for sz in CameraBoxSize:
            target_w = picture_w * sz.share
            if min_w <= target_w <= max_w and abs(new_w - target_w) <= snap_w:
                new_w = target_w
                break

        new_h = new_w * (9.0 / 16.0)
        new_x_px = anchor_x if pull_right else (anchor_x - new_w)
        new_y_px = anchor_y if pull_bottom else (anchor_y - new_h)

        avail_x = max(picture_w - 2.0 * gap - new_w, 0.0)
        avail_y = max(picture_h - 2.0 * gap - new_h, 0.0)
        nx = (new_x_px - gap) / avail_x if avail_x > 1e-6 else start.x
        ny = (new_y_px - gap) / avail_y if avail_y > 1e-6 else start.y
        return CameraBoxPlacement(x=nx, y=ny, width=new_w / picture_w)

    @staticmethod
    def shows(
        camera: str | None,
        cue: "MediaItem | None",
        fading_out: bool,
        hall: bool,
        on_hall: bool,
    ) -> bool:
        if camera is None or cue is None or fading_out:
            return False
        if cue.hides_camera_box:
            return False
        from .media_item import MediaType

        if cue.type is MediaType.CAMERA and cue.camera_id == camera:
            return False
        return (not hall) or on_hall
