"""MediaItem, MediaType, EndAction, CueSlide, RemoteVideo models (port of MediaItem.swift)."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from .countdown import CountdownSpec
from .screen_target import ScreenTarget

AUDIO_EXTENSIONS: frozenset[str] = frozenset({".mp3", ".m4a", ".aac", ".wav", ".aif", ".aiff", ".flac", ".ogg"})
IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".heic"})
VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".wmv", ".mpg", ".mpeg", ".ts"})


class MediaType(str, Enum):
    VIDEO = "video"
    IMAGE = "image"
    CAMERA = "camera"
    SCREEN = "screen"

    @property
    def tint_hex(self) -> str:
        return {
            MediaType.VIDEO: "#E62E29",
            MediaType.IMAGE: "#1F66F2",
            MediaType.CAMERA: "#F2B800",
            MediaType.SCREEN: "#8C45D9",
        }[self]


class EndAction(str, Enum):
    FREEZE = "freeze"
    STOP = "stop"
    NEXT = "next"
    LOOP = "loop"
    CAMERA = "camera"

    def is_available(self, media_type: MediaType) -> bool:
        if media_type in (MediaType.CAMERA, MediaType.SCREEN):
            return False
        if media_type is MediaType.IMAGE and self is EndAction.LOOP:
            return False
        return True

    @property
    def can_wait(self) -> bool:
        return self in (EndAction.STOP, EndAction.NEXT, EndAction.CAMERA)

    @property
    def can_fade(self) -> bool:
        return self in (EndAction.STOP, EndAction.NEXT, EndAction.CAMERA)

    @property
    def tint_hex(self) -> str:
        return {
            EndAction.FREEZE: "#1F66F2",
            EndAction.STOP: "#E62E29",
            EndAction.NEXT: "#1FA852",
            EndAction.LOOP: "#F2B800",
            EndAction.CAMERA: "#F2B800",
        }[self]

    def short_label(self, is_image: bool = False) -> str:
        if self is EndAction.FREEZE:
            return "Stay" if is_image else "Freeze"
        return {
            EndAction.STOP: "Black",
            EndAction.NEXT: "Next",
            EndAction.LOOP: "Loop",
            EndAction.CAMERA: "Camera",
        }[self]

    def title(self, is_image: bool = False) -> str:
        if self is EndAction.FREEZE:
            return "Stay on screen" if is_image else "Freeze on last frame"
        return {
            EndAction.STOP: "Go to black",
            EndAction.NEXT: "Play next cue",
            EndAction.LOOP: "Loop",
            EndAction.CAMERA: "Go to camera",
        }[self]

    def subtitle(self, is_image: bool = False) -> str:
        if self is EndAction.FREEZE:
            return "Stays on screen until you move on" if is_image else "Holds the last frame until you move on"
        return {
            EndAction.STOP: "Goes to black (or your idle screen)",
            EndAction.NEXT: "Plays the next cue in the list",
            EndAction.LOOP: "Repeats this video over and over",
            EndAction.CAMERA: "Switches to your main camera",
        }[self]


@dataclass
class EndSpec:
    action: EndAction = EndAction.CAMERA
    hold_seconds: float = 0.0
    fade: bool = True
    loop_count: int = 0  # 0 = continuous, >0 = play N times total
    after_loop: EndAction = EndAction.CAMERA  # Action after finite loop_count completes


@dataclass(frozen=True)
class RemoteVideo:
    pub: str | None = None
    track: int | None = None
    issue: int | None = None
    doc_id: int | None = None
    language: str = "E"
    audio_book: int | None = None

    @property
    def short_name(self) -> str:
        if self.audio_book is not None:
            return "Bible audio"
        if self.pub and self.track is not None:
            if self.pub == "sjjm":
                return f"Song {self.track}"
            return f"{self.pub} {self.track}"
        if self.doc_id is not None:
            return f"Video {self.doc_id}"
        return "Video"

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"language": self.language}
        if self.pub is not None:
            d["pub"] = self.pub
        if self.track is not None:
            d["track"] = self.track
        if self.issue is not None:
            d["issue"] = self.issue
        if self.doc_id is not None:
            d["docID"] = self.doc_id
        if self.audio_book is not None:
            d["audioBook"] = self.audio_book
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RemoteVideo":
        return cls(
            pub=data.get("pub"),
            track=data.get("track"),
            issue=data.get("issue"),
            doc_id=data.get("docID"),
            language=str(data.get("language") or "E"),
            audio_book=data.get("audioBook"),
        )


@dataclass(frozen=True)
class CueSlide:
    start: float
    path: Path


@dataclass
class MediaItem:
    name: str
    path: Path
    type: MediaType
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    on_end: EndAction = EndAction.FREEZE
    hold_seconds: float = 0.0
    end_fade: bool = False
    loop_count: int = 0  # 0 = continuous loop, >0 = loop N times total
    after_loop: EndAction = EndAction.FREEZE  # Follow-up action after finite N loops
    is_missing: bool = False
    camera_id: str | None = None
    screen: ScreenTarget | None = None
    source: str | None = None
    remote: RemoteVideo | None = None
    start_seconds: float = 0.0
    start_is_auto: bool = False
    end_seconds: float = 0.0
    cover_path: Path | None = None
    slides: list[CueSlide] = field(default_factory=list)
    hides_camera_box: bool = False
    countdown: CountdownSpec | None = None

    VERSE_PICTURE_SOURCE: str = "Bible verse"
    BIBLE_READING_SOURCE: str = "Bible audio"
    AUDIO_TINT_HEX: str = "#1FA852"

    @property
    def is_audio(self) -> bool:
        return self.type is MediaType.VIDEO and self.path.suffix.lower() in AUDIO_EXTENSIONS

    @property
    def tint_hex(self) -> str:
        if self.is_audio:
            return self.AUDIO_TINT_HEX
        return self.type.tint_hex

    @property
    def is_scripture(self) -> bool:
        if self.type is MediaType.IMAGE:
            return self.source == self.VERSE_PICTURE_SOURCE
        if self.type is MediaType.VIDEO:
            return self.remote is not None and self.remote.audio_book is not None
        return False

    @classmethod
    def imported_source(cls, name: str) -> str:
        if name in (cls.VERSE_PICTURE_SOURCE, cls.BIBLE_READING_SOURCE):
            return f"{name} (imported)"
        return name

    @property
    def needs_download(self) -> bool:
        return self.remote is not None and self.is_missing

    @property
    def is_countdown(self) -> bool:
        return self.countdown is not None

    @property
    def is_file_backed(self) -> bool:
        return self.type not in (MediaType.CAMERA, MediaType.SCREEN) and self.countdown is None

    @property
    def is_live(self) -> bool:
        return self.type in (MediaType.CAMERA, MediaType.SCREEN)

    @staticmethod
    def slide_index(seconds: float, slides: list[CueSlide]) -> int:
        if not slides:
            return 0
        idx = 0
        for i, s in enumerate(slides):
            if s.start <= seconds + 0.05:
                idx = i
        return idx

    @staticmethod
    def sanitized_seconds(s: float | None) -> float:
        if s is None or not math.isfinite(s) or s <= 0:
            return 0.0
        return min(float(s), 172_800.0)

    @staticmethod
    def whole_seconds(s: float | None) -> int:
        if s is None or not math.isfinite(s):
            return 0
        return int(max(0.0, min(1_000_000_000.0, round(float(s)))))

    @staticmethod
    def kind_of_path(path: Path) -> MediaType | None:
        ext = path.suffix.lower()
        if ext in IMAGE_EXTENSIONS:
            return MediaType.IMAGE
        if ext in VIDEO_EXTENSIONS or ext in AUDIO_EXTENSIONS:
            return MediaType.VIDEO
        return None
