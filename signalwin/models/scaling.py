"""ScalingMode model (port of ScalingMode.swift)."""

from __future__ import annotations

from enum import Enum


class ScalingMode(str, Enum):
    FIT = "Fit"
    FILL = "Fill (crop)"
    STRETCH = "Stretch"

    @classmethod
    def from_raw(cls, value: str | None) -> "ScalingMode":
        for mode in cls:
            if mode.value == value:
                return mode
        return cls.FIT
