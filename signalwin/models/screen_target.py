"""ScreenTarget and ScreenCrop models (port of ScreenTarget.swift)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


CONFERENCING_PROCESS_NAMES: tuple[str, ...] = (
    "zoom.exe",
    "ms-teams.exe",
    "teams.exe",
    "webexmta.exe",
    "ciscocollabhost.exe",
    "ptoneclk.exe",
    "skype.exe",
    "slack.exe",
    "discord.exe",
)

CONFERENCING_BUNDLE_PREFIXES: tuple[str, ...] = (
    "us.zoom.",
    "com.microsoft.teams",
    "com.cisco.webex",
    "cisco-systems.spark",
    "com.webex.",
    "com.apple.facetime",
    "com.skype.",
    "com.tinyspeck.slackmacgap",
    "com.hnc.discord",
)


class ScreenTargetKind(str, Enum):
    WINDOW = "window"
    APP = "app"
    DISPLAY = "display"


@dataclass
class ScreenCrop:
    top: float = 0.0
    left: float = 0.0
    bottom: float = 0.0
    right: float = 0.0

    SMALLEST: float = 40.0

    @property
    def is_empty(self) -> bool:
        return self.top <= 0 and self.left <= 0 and self.bottom <= 0 and self.right <= 0

    def kept(self, width: float, height: float) -> tuple[float, float, float, float]:
        """Return (x, y, w, h) guaranteed at least 40x40 when source allows."""
        if width <= 0 or height <= 0:
            return (0.0, 0.0, 0.0, 0.0)
        l = max(0.0, self.left)
        r = max(0.0, self.right)
        t = max(0.0, self.top)
        b = max(0.0, self.bottom)

        min_w = min(self.SMALLEST, width)
        min_h = min(self.SMALLEST, height)

        if width - l - r < min_w and (l + r) > 0:
            avail = max(0.0, width - min_w)
            scale = avail / (l + r)
            l *= scale
            r *= scale
        if height - t - b < min_h and (t + b) > 0:
            avail = max(0.0, height - min_h)
            scale = avail / (t + b)
            t *= scale
            b *= scale

        return (l, t, max(0.0, width - l - r), max(0.0, height - t - b))

    def to_dict(self) -> dict[str, float]:
        return {
            "top": self.top,
            "left": self.left,
            "bottom": self.bottom,
            "right": self.right,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ScreenCrop":
        if not data:
            return cls()
        return cls(
            top=float(data.get("top", 0.0)),
            left=float(data.get("left", 0.0)),
            bottom=float(data.get("bottom", 0.0)),
            right=float(data.get("right", 0.0)),
        )


@dataclass
class ScreenTarget:
    kind: ScreenTargetKind
    bundle_id: str | None = None  # Windows: exe name lowercase (e.g. "chrome.exe") or macOS bundleID
    app_name: str | None = None
    window_title: str | None = None
    display_id: int | None = None
    display_name: str | None = None
    sound: bool | None = None
    crop: ScreenCrop | None = None
    pointer: bool | None = None
    # Ephemeral per-session HWND / window ID (intentionally NOT serialized)
    window_id: int | None = None

    @property
    def is_conferencing_app(self) -> bool:
        if not self.bundle_id:
            return False
        low = self.bundle_id.lower()
        if low in CONFERENCING_PROCESS_NAMES:
            return True
        return any(low.startswith(p) for p in CONFERENCING_BUNDLE_PREFIXES)

    @property
    def sound_on(self) -> bool:
        if self.is_conferencing_app:
            return False
        if self.sound is not None:
            return self.sound
        return self.kind is not ScreenTargetKind.DISPLAY

    @property
    def crop_value(self) -> ScreenCrop:
        return self.crop if self.crop is not None else ScreenCrop()

    @property
    def pointer_on(self) -> bool:
        return bool(self.pointer)

    @property
    def cue_name(self) -> str:
        if self.kind is ScreenTargetKind.WINDOW:
            app = self.app_name or "Window"
            if self.window_title:
                return f"{app}: {self.window_title}"
            return app
        if self.kind is ScreenTargetKind.APP:
            return self.app_name or "App"
        return self.display_name or "Desktop"

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind.value}
        if self.bundle_id is not None:
            d["bundleID"] = self.bundle_id
        if self.app_name is not None:
            d["appName"] = self.app_name
        if self.window_title is not None:
            d["windowTitle"] = self.window_title
        if self.display_id is not None:
            d["displayID"] = self.display_id
        if self.display_name is not None:
            d["displayName"] = self.display_name
        if self.sound is not None:
            d["sound"] = self.sound
        if self.crop is not None and not self.crop.is_empty:
            d["crop"] = self.crop.to_dict()
        if self.pointer is not None:
            d["pointer"] = self.pointer
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScreenTarget":
        kind_raw = data.get("kind", "window")
        try:
            kind = ScreenTargetKind(kind_raw)
        except ValueError:
            kind = ScreenTargetKind.WINDOW
        crop_raw = data.get("crop")
        return cls(
            kind=kind,
            bundle_id=data.get("bundleID"),
            app_name=data.get("appName"),
            window_title=data.get("windowTitle"),
            display_id=data.get("displayID"),
            display_name=data.get("displayName"),
            sound=data.get("sound"),
            crop=ScreenCrop.from_dict(crop_raw) if crop_raw else None,
            pointer=data.get("pointer"),
            window_id=None,
        )
