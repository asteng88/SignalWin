"""CountdownSpec, CountdownStyle, and CountdownTheme models for live broadcast countdown cues."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from typing import Any


class CountdownStyle(str, Enum):
    MODERN = "modern"
    TRADITIONAL = "traditional"
    TEXT_ONLY = "text_only"
    CHRONOGRAPH = "chronograph"
    FLIP = "flip"
    PROGRESS_BAR = "progress_bar"

    @property
    def title(self) -> str:
        return {
            CountdownStyle.MODERN: "Modern Ring",
            CountdownStyle.TRADITIONAL: "Traditional Dial",
            CountdownStyle.TEXT_ONLY: "Text Only",
            CountdownStyle.CHRONOGRAPH: "Chronograph",
            CountdownStyle.FLIP: "Split-Flap",
            CountdownStyle.PROGRESS_BAR: "Cinema Bar",
        }[self]

    @property
    def subtitle(self) -> str:
        return {
            CountdownStyle.MODERN: "Sleek glowing progress ring with crisp tabular digits",
            CountdownStyle.TRADITIONAL: "Classic analog watch face with sweeping hands & Roman indices",
            CountdownStyle.TEXT_ONLY: "Pure minimalist full-screen typography with zero chrome",
            CountdownStyle.CHRONOGRAPH: "Precision mechanical dial with minute & tenths sub-dials",
            CountdownStyle.FLIP: "Iconic retro mechanical split-flap board with animated flips",
            CountdownStyle.PROGRESS_BAR: "Widescreen bold digits anchored over a luminous progress bar",
        }[self]

    @classmethod
    def from_raw(cls, raw: str | None) -> "CountdownStyle":
        if not raw:
            return cls.MODERN
        try:
            return cls(str(raw).strip().lower())
        except ValueError:
            return cls.MODERN


class CountdownTheme(str, Enum):
    STUDIO_BLUE = "studio_blue"
    WARM_GOLD = "warm_gold"
    DEEP_PURPLE = "deep_purple"
    EMERALD = "emerald"
    MONOCHROME = "monochrome"
    CRIMSON = "crimson"

    @property
    def title(self) -> str:
        return {
            CountdownTheme.STUDIO_BLUE: "Studio Blue",
            CountdownTheme.WARM_GOLD: "Warm Gold",
            CountdownTheme.DEEP_PURPLE: "Deep Purple",
            CountdownTheme.EMERALD: "Emerald",
            CountdownTheme.MONOCHROME: "Pure White",
            CountdownTheme.CRIMSON: "Crimson",
        }[self]

    @property
    def palette(self) -> dict[str, tuple[int, int, int]]:
        """RGB tuples for (bg_top, bg_bottom, accent, accent_soft, text, muted, track, warn)."""
        return {
            CountdownTheme.STUDIO_BLUE: {
                "bg_top": (10, 18, 34),
                "bg_bottom": (5, 9, 18),
                "accent": (56, 146, 255),
                "accent_soft": (124, 190, 255),
                "text": (246, 250, 255),
                "muted": (152, 174, 206),
                "track": (32, 48, 76),
                "warn": (255, 112, 92),
            },
            CountdownTheme.WARM_GOLD: {
                "bg_top": (24, 19, 14),
                "bg_bottom": (10, 8, 6),
                "accent": (236, 188, 92),
                "accent_soft": (252, 224, 152),
                "text": (255, 250, 240),
                "muted": (196, 178, 146),
                "track": (64, 52, 36),
                "warn": (248, 108, 78),
            },
            CountdownTheme.DEEP_PURPLE: {
                "bg_top": (28, 14, 48),
                "bg_bottom": (11, 6, 22),
                "accent": (176, 112, 255),
                "accent_soft": (218, 184, 255),
                "text": (250, 246, 255),
                "muted": (188, 168, 220),
                "track": (60, 38, 92),
                "warn": (255, 116, 134),
            },
            CountdownTheme.EMERALD: {
                "bg_top": (9, 24, 22),
                "bg_bottom": (5, 11, 12),
                "accent": (46, 212, 138),
                "accent_soft": (132, 242, 192),
                "text": (244, 255, 250),
                "muted": (144, 188, 172),
                "track": (28, 62, 54),
                "warn": (255, 136, 86),
            },
            CountdownTheme.MONOCHROME: {
                "bg_top": (18, 19, 22),
                "bg_bottom": (6, 6, 8),
                "accent": (242, 246, 252),
                "accent_soft": (200, 210, 224),
                "text": (255, 255, 255),
                "muted": (158, 166, 178),
                "track": (52, 56, 64),
                "warn": (255, 98, 88),
            },
            CountdownTheme.CRIMSON: {
                "bg_top": (28, 12, 16),
                "bg_bottom": (10, 5, 7),
                "accent": (244, 78, 92),
                "accent_soft": (255, 148, 156),
                "text": (255, 246, 247),
                "muted": (196, 150, 158),
                "track": (68, 32, 40),
                "warn": (255, 186, 76),
            },
        }[self]

    @property
    def accent_hex(self) -> str:
        r, g, b = self.palette["accent"]
        return f"#{r:02X}{g:02X}{b:02X}"

    @classmethod
    def from_raw(cls, raw: str | None) -> "CountdownTheme":
        if not raw:
            return cls.STUDIO_BLUE
        try:
            return cls(str(raw).strip().lower())
        except ValueError:
            return cls.STUDIO_BLUE


COUNTDOWN_CUE_SOURCE = "Countdown"


@dataclass(frozen=True)
class CountdownSpec:
    """Configuration for a real-time rendered broadcast countdown timer cue."""

    duration_seconds: float = 300.0
    style: CountdownStyle = CountdownStyle.MODERN
    theme: CountdownTheme = CountdownTheme.STUDIO_BLUE
    title: str = ""
    background: str = "theme"  # "theme" | "black" | WelcomeBackground key
    warn_final_ten: bool = True
    fade_to_black: bool = True
    fade_duration: float = 1.5

    def __post_init__(self) -> None:
        dur = max(1.0, min(86_400.0, float(self.duration_seconds)))
        f_dur = max(0.2, min(10.0, float(self.fade_duration)))
        object.__setattr__(self, "duration_seconds", dur)
        object.__setattr__(self, "fade_duration", f_dur)
        object.__setattr__(self, "title", str(self.title or "").strip())
        object.__setattr__(self, "background", str(self.background or "theme").strip())

    def formatted_duration(self) -> str:
        total = int(round(self.duration_seconds))
        h = total // 3600
        m = (total % 3600) // 60
        s = total % 60
        if h > 0:
            return f"{h}:{m:02d}:{s:02d}"
        return f"{m}:{s:02d}"

    def default_cue_name(self) -> str:
        dur_str = self.formatted_duration()
        if self.title:
            return f"{self.title} ({dur_str})"
        return f"Countdown {dur_str} — {self.style.title}"

    def cache_hash(self) -> str:
        raw = (
            f"{int(round(self.duration_seconds))}|{self.style.value}|{self.theme.value}|"
            f"{self.title}|{self.background}|{int(self.warn_final_ten)}"
        )
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]

    def to_dict(self) -> dict[str, Any]:
        return {
            "durationSeconds": self.duration_seconds,
            "style": self.style.value,
            "theme": self.theme.value,
            "title": self.title,
            "background": self.background,
            "warnFinalTen": self.warn_final_ten,
            "fadeToBlack": self.fade_to_black,
            "fadeDuration": self.fade_duration,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CountdownSpec":
        return cls(
            duration_seconds=float(data.get("durationSeconds", 300.0)),
            style=CountdownStyle.from_raw(data.get("style")),
            theme=CountdownTheme.from_raw(data.get("theme")),
            title=str(data.get("title") or ""),
            background=str(data.get("background") or "theme"),
            warn_final_ten=bool(data.get("warnFinalTen", True)),
            fade_to_black=bool(data.get("fadeToBlack", True)),
            fade_duration=float(data.get("fadeDuration", 1.5)),
        )
