"""AppearanceMode model (port of AppearanceMode.swift)."""

from __future__ import annotations

from enum import Enum


class AppearanceMode(str, Enum):
    SYSTEM = "Match Windows"
    LIGHT = "Light"
    DARK = "Dark"

    @classmethod
    def from_stored(cls, value: str | None) -> "AppearanceMode":
        if not value:
            return cls.SYSTEM
        # Support both Windows and legacy macOS stored values
        if value in ("Match the Mac", "Match Windows", "system"):
            return cls.SYSTEM
        if value in ("Light", "light"):
            return cls.LIGHT
        if value in ("Dark", "dark"):
            return cls.DARK
        return cls.SYSTEM

    def resolve_dark(self) -> bool:
        """Return True if dark mode should be active."""
        if self is AppearanceMode.DARK:
            return True
        if self is AppearanceMode.LIGHT:
            return False
        try:
            import darkdetect

            return bool(darkdetect.isDark())
        except Exception:
            return True
