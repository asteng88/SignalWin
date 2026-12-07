"""Windows sleep/display-sleep prevention (port of AwakeHold.swift)."""

from __future__ import annotations

import ctypes
import sys
import threading
from enum import IntEnum


class AwakeLevel(IntEnum):
    NONE = 0
    SYSTEM = 1
    DISPLAY = 2


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


class AwakeHold:
    """Coordinates multiple callers requesting system or display wake locks."""

    _lock = threading.Lock()
    _holders: dict[str, AwakeLevel] = {}

    @classmethod
    def set(cls, owner: str, level: AwakeLevel) -> None:
        with cls._lock:
            if level is AwakeLevel.NONE:
                cls._holders.pop(owner, None)
            else:
                cls._holders[owner] = level
            highest = max(cls._holders.values(), default=AwakeLevel.NONE)
            cls._apply(highest)

    @classmethod
    def release(cls, owner: str) -> None:
        cls.set(owner, AwakeLevel.NONE)

    @staticmethod
    def _apply(level: AwakeLevel) -> None:
        if sys.platform != "win32":
            return
        try:
            flags = ES_CONTINUOUS
            if level >= AwakeLevel.SYSTEM:
                flags |= ES_SYSTEM_REQUIRED
            if level >= AwakeLevel.DISPLAY:
                flags |= ES_DISPLAY_REQUIRED
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass
