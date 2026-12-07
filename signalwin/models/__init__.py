"""Data models for SignalWin (direct port of SignalVue/Models/)."""

from .appearance import AppearanceMode
from .camera_box import (
    CameraBox,
    CameraBoxCorner,
    CameraBoxPlacement,
    CameraBoxSize,
)
from .cue_file import CueFile, CueFileEntry, CueFileSlide, NewerCueFileVersionError
from .cue_filter import CueFilter, CueRow
from .large_view import LargeView, LargeViewKind, LargeViewLayout
from .media_item import CueSlide, EndAction, EndSpec, MediaItem, MediaType, RemoteVideo
from .pointer_style import (
    CursorMode,
    IdleHide,
    PointerGeometry,
    PointerShape,
    PointerSize,
    PointerStyle,
    PointerTint,
)
from .scaling import ScalingMode
from .screen_target import ScreenCrop, ScreenTarget, ScreenTargetKind
from .video_standard import VideoFamily, VideoStandard, VirtualFormat

__all__ = [
    "AppearanceMode",
    "CameraBox",
    "CameraBoxCorner",
    "CameraBoxPlacement",
    "CameraBoxSize",
    "CueFile",
    "CueFileEntry",
    "CueFileSlide",
    "NewerCueFileVersionError",
    "CueFilter",
    "CueRow",
    "LargeView",
    "LargeViewKind",
    "LargeViewLayout",
    "CueSlide",
    "EndAction",
    "EndSpec",
    "MediaItem",
    "MediaType",
    "RemoteVideo",
    "CursorMode",
    "IdleHide",
    "PointerGeometry",
    "PointerShape",
    "PointerSize",
    "PointerStyle",
    "PointerTint",
    "ScalingMode",
    "ScreenCrop",
    "ScreenTarget",
    "ScreenTargetKind",
    "VideoFamily",
    "VideoStandard",
    "VirtualFormat",
]
