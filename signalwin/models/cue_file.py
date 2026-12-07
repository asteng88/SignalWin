"""CueFile v1/v2 JSON schema and serialization (port of CueFile.swift)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .countdown import CountdownSpec
from .media_item import CueSlide, EndAction, MediaItem, MediaType, RemoteVideo
from .scaling import ScalingMode
from .screen_target import ScreenTarget


class NewerCueFileVersionError(Exception):
    """Raised when opening a .signalvue file written by a newer SignalVue/SignalWin version."""

    def __init__(self, version: int) -> None:
        self.version = version
        super().__init__(
            f"This cue list was saved by a newer version of SignalVue (format v{version}). "
            "Update SignalWin before opening it."
        )


@dataclass
class CueFileSlide:
    start: float
    path: str


@dataclass
class CueFileEntry:
    name: str
    path: str
    type: MediaType
    on_end: EndAction = EndAction.FREEZE
    hold_seconds: float = 0.0
    source: str | None = None
    remote: RemoteVideo | None = None
    camera_id: str | None = None
    screen: ScreenTarget | None = None
    start_seconds: float | None = None
    end_seconds: float | None = None
    end_fade: bool | None = None
    loop_count: int | None = None
    after_loop: EndAction | None = None
    cover: str | None = None
    start_is_auto: bool | None = None
    slides: list[CueFileSlide] | None = None
    hide_camera_box: bool | None = None
    countdown: CountdownSpec | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "path": self.path,
            "type": self.type.value,
            "onEnd": self.on_end.value,
            "holdSeconds": self.hold_seconds,
        }
        if self.source is not None:
            d["source"] = self.source
        if self.remote is not None:
            d["remote"] = self.remote.to_dict()
        if self.camera_id is not None:
            d["cameraID"] = self.camera_id
        if self.screen is not None:
            d["screen"] = self.screen.to_dict()
        if self.start_seconds is not None and self.start_seconds > 0:
            d["startSeconds"] = self.start_seconds
            if self.start_is_auto:
                d["startIsAuto"] = True
        if self.end_seconds is not None and self.end_seconds > 0:
            d["endSeconds"] = self.end_seconds
        if self.end_fade:
            d["endFade"] = True
        if self.loop_count is not None and self.loop_count > 0:
            d["loopCount"] = int(self.loop_count)
            if self.after_loop is not None and self.after_loop not in (EndAction.FREEZE, EndAction.LOOP):
                d["afterLoop"] = self.after_loop.value
        if self.cover is not None:
            d["cover"] = self.cover
        if self.slides:
            d["slides"] = [{"start": s.start, "path": s.path} for s in self.slides]
        if self.hide_camera_box:
            d["hideCameraBox"] = True
        if self.countdown is not None:
            d["countdown"] = self.countdown.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CueFileEntry":
        mtype = MediaType(data.get("type", "video"))
        on_end_raw = data.get("onEnd", "freeze")
        try:
            on_end = EndAction(on_end_raw)
        except ValueError:
            on_end = EndAction.FREEZE
        if not on_end.is_available(mtype):
            on_end = EndAction.FREEZE

        start = MediaItem.sanitized_seconds(data.get("startSeconds"))
        end = MediaItem.sanitized_seconds(data.get("endSeconds"))
        if end > 0 and end <= start:
            end = 0.0

        slides_raw = data.get("slides")
        slides = None
        if isinstance(slides_raw, list) and slides_raw:
            parsed = [
                CueFileSlide(
                    start=MediaItem.sanitized_seconds(s.get("start")),
                    path=str(s.get("path", "")),
                )
                for s in slides_raw
                if isinstance(s, dict) and s.get("path")
            ]
            parsed.sort(key=lambda s: s.start)
            slides = parsed if parsed else None

        remote_raw = data.get("remote")
        screen_raw = data.get("screen")
        countdown_raw = data.get("countdown")

        raw_loop = data.get("loopCount")
        try:
            loop_cnt = max(0, min(999, int(raw_loop))) if raw_loop is not None else 0
        except (TypeError, ValueError):
            loop_cnt = 0

        after_loop_val: EndAction | None = None
        raw_after = data.get("afterLoop")
        if raw_after and on_end is EndAction.LOOP and loop_cnt > 0:
            try:
                parsed_after = EndAction(raw_after)
                if parsed_after is not EndAction.LOOP and parsed_after.is_available(mtype):
                    after_loop_val = parsed_after
            except ValueError:
                after_loop_val = None

        return cls(
            name=str(data.get("name", "Untitled")),
            path=str(data.get("path", "")),
            type=mtype,
            on_end=on_end,
            hold_seconds=MediaItem.sanitized_seconds(data.get("holdSeconds")),
            source=data.get("source"),
            remote=RemoteVideo.from_dict(remote_raw) if isinstance(remote_raw, dict) else None,
            camera_id=data.get("cameraID"),
            screen=ScreenTarget.from_dict(screen_raw) if isinstance(screen_raw, dict) else None,
            start_seconds=start if start > 0 else None,
            end_seconds=end if end > 0 else None,
            end_fade=bool(data.get("endFade")) if data.get("endFade") else None,
            loop_count=loop_cnt if (on_end is EndAction.LOOP and loop_cnt > 0) else None,
            after_loop=after_loop_val,
            cover=data.get("cover"),
            start_is_auto=bool(data.get("startIsAuto")) if (data.get("startIsAuto") and start > 0) else None,
            slides=slides,
            hide_camera_box=bool(data.get("hideCameraBox")) if data.get("hideCameraBox") else None,
            countdown=CountdownSpec.from_dict(countdown_raw) if isinstance(countdown_raw, dict) else None,
        )

    @classmethod
    def from_item(cls, item: MediaItem) -> "CueFileEntry":
        path_str = "/" if (item.is_live or item.is_countdown) else str(item.path)
        return cls(
            name=item.name,
            path=path_str,
            type=item.type,
            on_end=item.on_end,
            hold_seconds=item.hold_seconds,
            source=item.source,
            remote=item.remote,
            camera_id=item.camera_id,
            screen=item.screen,
            start_seconds=item.start_seconds if item.start_seconds > 0 else None,
            end_seconds=item.end_seconds if item.end_seconds > 0 else None,
            end_fade=True if item.end_fade else None,
            loop_count=item.loop_count if (item.on_end is EndAction.LOOP and item.loop_count > 0) else None,
            after_loop=(
                item.after_loop
                if (item.on_end is EndAction.LOOP and item.loop_count > 0 and item.after_loop not in (EndAction.FREEZE, EndAction.LOOP))
                else None
            ),
            cover=str(item.cover_path) if item.cover_path else None,
            start_is_auto=True if (item.start_is_auto and item.start_seconds > 0) else None,
            slides=[CueFileSlide(start=s.start, path=str(s.path)) for s in item.slides] or None,
            hide_camera_box=True if item.hides_camera_box else None,
            countdown=item.countdown,
        )

    def to_item(self) -> MediaItem:
        p = Path(self.path) if self.path else Path("/")
        is_missing = False
        if self.type not in (MediaType.CAMERA, MediaType.SCREEN) and self.countdown is None:
            is_missing = not p.is_file()
        return MediaItem(
            name=self.name,
            path=p,
            type=self.type,
            on_end=self.on_end,
            hold_seconds=self.hold_seconds,
            end_fade=bool(self.end_fade),
            loop_count=max(0, int(self.loop_count or 0)) if self.on_end is EndAction.LOOP else 0,
            after_loop=(
                self.after_loop
                if (self.on_end is EndAction.LOOP and (self.loop_count or 0) > 0 and self.after_loop is not None)
                else EndAction.FREEZE
            ),
            is_missing=is_missing,
            camera_id=self.camera_id,
            screen=self.screen,
            source=self.source,
            remote=self.remote,
            start_seconds=self.start_seconds or 0.0,
            start_is_auto=bool(self.start_is_auto),
            end_seconds=self.end_seconds or 0.0,
            cover_path=Path(self.cover) if self.cover else None,
            slides=[CueSlide(start=s.start, path=Path(s.path)) for s in (self.slides or [])],
            hides_camera_box=bool(self.hide_camera_box),
            countdown=self.countdown,
        )


@dataclass
class CueFile:
    CURRENT_VERSION: int = 2

    version: int = 1
    scaling: ScalingMode = ScalingMode.FIT
    cues: list[CueFileEntry] = field(default_factory=list)
    source_path: str | None = None
    unsaved: bool | None = None

    @classmethod
    def version_for(cls, cues: list[CueFileEntry]) -> int:
        return 2 if any(c.hide_camera_box for c in cues) else 1

    def to_dict(self) -> dict[str, Any]:
        ver = self.version_for(self.cues)
        d: dict[str, Any] = {
            "version": ver,
            "scaling": self.scaling.value,
            "cues": [c.to_dict() for c in self.cues],
        }
        if self.source_path is not None:
            d["sourcePath"] = self.source_path
        if self.unsaved is not None:
            d["unsaved"] = self.unsaved
        return d

    def dumps(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False)

    @classmethod
    def loads(cls, text: str | bytes) -> "CueFile":
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError("Cue file root must be a JSON object.")
        version = int(raw.get("version", 1))
        if version > cls.CURRENT_VERSION:
            raise NewerCueFileVersionError(version)
        scaling = ScalingMode.from_raw(raw.get("scaling"))
        cues_raw = raw.get("cues", [])
        if not isinstance(cues_raw, list):
            raise ValueError("Cue file 'cues' must be a list.")
        cues = [CueFileEntry.from_dict(c) for c in cues_raw if isinstance(c, dict)]
        return cls(
            version=version,
            scaling=scaling,
            cues=cues,
            source_path=raw.get("sourcePath"),
            unsaved=raw.get("unsaved"),
        )
