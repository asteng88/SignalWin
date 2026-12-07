"""CueFilter model (port of CueFilter.swift)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable

from .media_item import MediaItem, MediaType


@dataclass(frozen=True)
class CueRow:
    number: int  # 1-based index in full list
    item: MediaItem

    @property
    def id(self) -> str:
        return self.item.id


class CueFilter(str, Enum):
    ALL = "all"
    VIDEOS = "videos"
    PICTURES = "pictures"
    SCRIPTURES = "scriptures"
    AUDIO = "audio"
    CAMERAS = "cameras"
    SCREENS = "screens"

    @property
    def title(self) -> str:
        return {
            CueFilter.ALL: "All cues",
            CueFilter.VIDEOS: "Videos",
            CueFilter.PICTURES: "Pictures",
            CueFilter.SCRIPTURES: "Scriptures",
            CueFilter.AUDIO: "Audio",
            CueFilter.CAMERAS: "Cameras",
            CueFilter.SCREENS: "Screens",
        }[self]

    def matches(self, item: MediaItem) -> bool:
        if self is CueFilter.ALL:
            return True
        if self is CueFilter.VIDEOS:
            return item.type is MediaType.VIDEO and not item.is_audio
        if self is CueFilter.PICTURES:
            return item.type is MediaType.IMAGE and not item.is_scripture
        if self is CueFilter.SCRIPTURES:
            return item.is_scripture
        if self is CueFilter.AUDIO:
            return item.is_audio
        if self is CueFilter.CAMERAS:
            return item.type is MediaType.CAMERA
        if self is CueFilter.SCREENS:
            return item.type is MediaType.SCREEN
        return False

    def count(self, items: list[MediaItem]) -> int:
        if self is CueFilter.ALL:
            return len(items)
        return sum(1 for item in items if self.matches(item))

    @classmethod
    def choices(cls, items: list[MediaItem]) -> list[tuple["CueFilter", int]]:
        out: list[tuple[CueFilter, int]] = [(cls.ALL, len(items))]
        for f in cls:
            if f is cls.ALL:
                continue
            c = f.count(items)
            if c > 0:
                out.append((f, c))
        return out

    def rows(self, items: list[MediaItem], keeping: Iterable[str] = ()) -> list[CueRow]:
        keep_set = set(keeping)
        result: list[CueRow] = []
        for idx, item in enumerate(items, start=1):
            if self is CueFilter.ALL or self.matches(item) or item.id in keep_set:
                result.append(CueRow(number=idx, item=item))
        return result

    def after(self, old_items: list[MediaItem], new_items: list[MediaItem]) -> "CueFilter":
        """Auto-reset to ALL if a newly added cue doesn't match or no matching cues remain."""
        if self is CueFilter.ALL:
            return self
        old_ids = {i.id for i in old_items}
        added = [i for i in new_items if i.id not in old_ids]
        if any(not self.matches(i) for i in added):
            return CueFilter.ALL
        if self.count(new_items) == 0:
            return CueFilter.ALL
        return self
