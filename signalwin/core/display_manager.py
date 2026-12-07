"""DisplayManager & ScreenRouter — Windows multi-monitor enumeration, modes, and output routing.

Ports: DisplayManager.swift and ScreenRouter.swift.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from screeninfo import get_monitors

from ..models.scaling import ScalingMode
from ..models.video_standard import VideoFamily, VideoStandard
from .settings_store import SettingsStore, shared_settings

try:
    import win32api
    import win32con
except Exception:  # pragma: no cover
    win32api = win32con = None  # type: ignore[assignment]


class OutputSource(str, Enum):
    OFF = "Off"
    PROGRAM = "Program"
    PREVIEW = "Preview"
    MULTIVIEW = "Multiview"

    @classmethod
    def from_raw(cls, raw: str | None) -> "OutputSource":
        for s in cls:
            if s.value == raw:
                return s
        return cls.OFF


@dataclass(frozen=True)
class SystemMode:
    width: int
    height: int
    rate: float
    interlaced: bool = False

    @property
    def id(self) -> str:
        tag = "i" if self.interlaced else "p"
        return f"{self.width}x{self.height}@{self.rate:g}{tag}"

    @property
    def group_id(self) -> str:
        return f"{self.width}x{self.height}"

    @property
    def label(self) -> str:
        unit = "fields/s" if self.interlaced else "fps"
        std = VideoStandard.matching(self.width, self.height, self.rate, self.interlaced)
        suffix = " · broadcast standard" if std else ""
        return f"{self.rate:g} {unit}{suffix}"


@dataclass
class DisplayInfo:
    key: str
    device_name: str
    name: str
    x: int
    y: int
    width: int
    height: int
    is_primary: bool
    is_virtual: bool = False
    current_rate: float = 60.0
    modes: list[SystemMode] = field(default_factory=list)

    @property
    def current_mode_label(self) -> str:
        if self.is_virtual:
            return f"{self.width}×{self.height} · virtual screen"
        return f"{self.width}×{self.height} @ {self.current_rate:g} Hz"

    def resolution_groups(self) -> list[tuple[str, list[SystemMode]]]:
        groups: dict[str, list[SystemMode]] = {}
        for m in self.modes:
            groups.setdefault(m.group_id, []).append(m)
        items = sorted(
            groups.items(),
            key=lambda kv: (kv[1][0].width * kv[1][0].height, kv[1][0].width),
            reverse=True,
        )
        return items


@dataclass
class ScreenSettings:
    source: OutputSource = OutputSource.OFF
    scaling: ScalingMode = ScalingMode.FIT
    use_broadcast: bool = False
    family: VideoFamily = VideoFamily.HD1080P
    standard_id: str = "1080p59.94"
    group_id: str = ""
    mode_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source.value,
            "scaling": self.scaling.value,
            "useBroadcast": self.use_broadcast,
            "family": self.family.value,
            "standardID": self.standard_id,
            "groupID": self.group_id,
            "modeID": self.mode_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ScreenSettings":
        if not isinstance(data, dict):
            return cls()
        try:
            fam = VideoFamily(data.get("family", VideoFamily.HD1080P.value))
        except ValueError:
            fam = VideoFamily.HD1080P
        return cls(
            source=OutputSource.from_raw(data.get("source")),
            scaling=ScalingMode.from_raw(data.get("scaling")),
            use_broadcast=bool(data.get("useBroadcast", False)),
            family=fam,
            standard_id=str(data.get("standardID", "1080p59.94")),
            group_id=str(data.get("groupID", "")),
            mode_id=str(data.get("modeID", "")),
        )


def _enumerate_win32_modes(device_name: str) -> tuple[float, list[SystemMode]]:
    if sys.platform != "win32" or win32api is None or not device_name:
        return (60.0, [])
    current_rate = 60.0
    try:
        cur = win32api.EnumDisplaySettings(device_name, win32con.ENUM_CURRENT_SETTINGS)
        current_rate = float(cur.DisplayFrequency or 60)
    except Exception:
        pass
    seen: set[str] = set()
    modes: list[SystemMode] = []
    idx = 0
    while idx < 500:
        try:
            dm = win32api.EnumDisplaySettings(device_name, idx)
        except Exception:
            break
        idx += 1
        w = int(dm.PelsWidth)
        h = int(dm.PelsHeight)
        r = float(dm.DisplayFrequency or 60)
        interlaced = bool(getattr(dm, "DisplayFlags", 0) & 0x2)
        if w < 640 or h < 480:
            continue
        m = SystemMode(width=w, height=h, rate=r, interlaced=interlaced)
        if m.id not in seen:
            seen.add(m.id)
            modes.append(m)
    modes.sort(key=lambda m: (m.width * m.height, m.rate), reverse=True)
    return (current_rate, modes)


class DisplayManager:
    """Enumerates connected Windows monitors and applies display modes."""

    def __init__(self) -> None:
        self.displays: list[DisplayInfo] = []
        self.on_change: list[Callable[[], None]] = []
        self.rescan()

    @property
    def output_displays(self) -> list[DisplayInfo]:
        """All non-primary displays available to carry an output."""
        return [d for d in self.displays if not d.is_primary]

    def rescan(self) -> list[DisplayInfo]:
        found: list[DisplayInfo] = []
        try:
            monitors = get_monitors()
        except Exception:
            monitors = []

        for idx, m in enumerate(monitors, start=1):
            dev_name = str(getattr(m, "name", "") or f"DISPLAY{idx}")
            is_prim = bool(getattr(m, "is_primary", idx == 1))
            rate, modes = _enumerate_win32_modes(dev_name)
            friendly = f"Display {idx}" + (" (Main)" if is_prim else "")
            found.append(
                DisplayInfo(
                    key=dev_name,
                    device_name=dev_name,
                    name=friendly,
                    x=int(m.x),
                    y=int(m.y),
                    width=int(m.width),
                    height=int(m.height),
                    is_primary=is_prim,
                    is_virtual=False,
                    current_rate=rate,
                    modes=modes,
                )
            )
        self.displays = found
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass
        return found

    def apply_mode(self, display: DisplayInfo, mode: SystemMode) -> tuple[bool, str]:
        """Apply resolution & refresh rate to a Windows display."""
        if sys.platform != "win32" or win32api is None:
            return (False, "Display mode switching is only supported on Windows.")
        try:
            dm = win32api.EnumDisplaySettings(display.device_name, win32con.ENUM_CURRENT_SETTINGS)
            dm.PelsWidth = mode.width
            dm.PelsHeight = mode.height
            dm.DisplayFrequency = int(round(mode.rate))
            dm.Fields = (
                win32con.DM_PELSWIDTH | win32con.DM_PELSHEIGHT | win32con.DM_DISPLAYFREQUENCY
            )
            res = win32api.ChangeDisplaySettingsEx(display.device_name, dm, 0)
            if res == win32con.DISP_CHANGE_SUCCESSFUL:
                self.rescan()
                return (True, f"Applied {mode.width}×{mode.height} @ {mode.rate:g} Hz.")
            return (False, f"Windows declined that format (code {res}).")
        except Exception as exc:
            return (False, f"Could not apply format: {exc}")


class ScreenRouter:
    """Persists per-display ScreenSettings and coordinates full-screen output windows."""

    def __init__(self, display_manager: DisplayManager, settings: SettingsStore | None = None) -> None:
        self.display_manager = display_manager
        self.settings = settings or shared_settings()
        raw = self.settings.get("screens.settings") or {}
        self.by_key: dict[str, ScreenSettings] = {
            k: ScreenSettings.from_dict(v) for k, v in raw.items() if isinstance(k, str)
        }
        self.on_change: list[Callable[[], None]] = []

    def get(self, key: str) -> ScreenSettings:
        if key not in self.by_key:
            self.by_key[key] = ScreenSettings()
        return self.by_key[key]

    def update(self, key: str, spec: ScreenSettings) -> None:
        self.by_key[key] = spec
        self.settings.set("screens.settings", {k: v.to_dict() for k, v in self.by_key.items()})
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass

    def active_outputs(self) -> list[tuple[DisplayInfo, ScreenSettings]]:
        out: list[tuple[DisplayInfo, ScreenSettings]] = []
        for disp in self.display_manager.output_displays:
            cfg = self.get(disp.key)
            if cfg.source is not OutputSource.OFF:
                out.append((disp, cfg))
        return out
