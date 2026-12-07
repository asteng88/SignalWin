"""Unit tests for SignalWin data models."""

from __future__ import annotations

from pathlib import Path

import pytest

from signalwin.models import (
    CameraBox,
    CameraBoxCorner,
    CameraBoxPlacement,
    CameraBoxSize,
    CueFile,
    CueFileEntry,
    CueFilter,
    CueSlide,
    EndAction,
    LargeViewLayout,
    MediaItem,
    MediaType,
    NewerCueFileVersionError,
    PointerGeometry,
    RemoteVideo,
    ScalingMode,
    ScreenCrop,
    ScreenTarget,
    ScreenTargetKind,
    VideoStandard,
)


def test_camera_box_placement_and_snapping() -> None:
    p = CameraBoxPlacement.from_corner_size(CameraBoxCorner.BOTTOM_RIGHT, CameraBoxSize.MEDIUM)
    assert p.corner is CameraBoxCorner.BOTTOM_RIGHT
    assert p.size is CameraBoxSize.MEDIUM
    fx, fy, fw, fh = CameraBox.frame(1920, 1080, p)
    assert pytest.approx(fw / fh, rel=1e-3) == 16.0 / 9.0
    assert fx > 1000 and fy > 500

    # Drag near center snaps to x=0.5, y=0.5
    center = CameraBoxPlacement(x=0.51, y=0.49, width=0.28)
    snapped = CameraBox.moved(center, 0.0, 0.0, 1920, 1080)
    assert snapped.x == 0.5
    assert snapped.y == 0.5

    # Resize pulling top-left keeps bottom-right anchored and preserves 16:9
    resized = CameraBox.resized(p, CameraBoxCorner.TOP_LEFT, -120.0, -60.0, 1920, 1080)
    assert resized.width > p.width
    assert CameraBoxPlacement.MIN_WIDTH <= resized.width <= CameraBoxPlacement.MAX_WIDTH


def test_camera_box_visibility_rules() -> None:
    img_cue = MediaItem(name="Slide", path=Path("a.png"), type=MediaType.IMAGE)
    cam_cue = MediaItem(name="Main Cam", path=Path("/"), type=MediaType.CAMERA, camera_id="cam:0")
    hidden_cue = MediaItem(name="Chart", path=Path("c.png"), type=MediaType.IMAGE, hides_camera_box=True)

    assert CameraBox.shows("cam:0", img_cue, fading_out=False, hall=False, on_hall=False)
    assert not CameraBox.shows("cam:0", img_cue, fading_out=False, hall=True, on_hall=False)
    assert CameraBox.shows("cam:0", img_cue, fading_out=False, hall=True, on_hall=True)
    assert not CameraBox.shows("cam:0", cam_cue, fading_out=False, hall=False, on_hall=True)
    assert not CameraBox.shows("cam:0", hidden_cue, fading_out=False, hall=False, on_hall=True)
    assert not CameraBox.shows("cam:0", img_cue, fading_out=True, hall=False, on_hall=True)


def test_cue_file_v1_v2_and_newer_version_guard() -> None:
    normal = MediaItem(name="Intro", path=Path("C:/media/intro.mp4"), type=MediaType.VIDEO, on_end=EndAction.NEXT)
    cf1 = CueFile(scaling=ScalingMode.FILL, cues=[CueFileEntry.from_item(normal)])
    text1 = cf1.dumps()
    loaded1 = CueFile.loads(text1)
    assert loaded1.version == 1
    assert loaded1.scaling is ScalingMode.FILL
    assert loaded1.cues[0].name == "Intro"

    hidden = MediaItem(
        name="Slide",
        path=Path("C:/media/s.png"),
        type=MediaType.IMAGE,
        hides_camera_box=True,
    )
    cf2 = CueFile(cues=[CueFileEntry.from_item(hidden)])
    loaded2 = CueFile.loads(cf2.dumps())
    assert loaded2.version == 2
    assert loaded2.cues[0].hide_camera_box is True

    with pytest.raises(NewerCueFileVersionError):
        CueFile.loads('{"version": 99, "scaling": "Fit", "cues": []}')


def test_cue_filter_matches_keeping_and_auto_reset() -> None:
    vid = MediaItem(name="V", path=Path("a.mp4"), type=MediaType.VIDEO)
    pic = MediaItem(name="P", path=Path("b.png"), type=MediaType.IMAGE)
    verse = MediaItem(name="John 3:16", path=Path("v.png"), type=MediaType.IMAGE, source="Bible verse")
    reading = MediaItem(
        name="Gen 1:1-3",
        path=Path("g.mp3"),
        type=MediaType.VIDEO,
        remote=RemoteVideo(pub="nwt", track=1, audio_book=1),
        source="Bible audio",
    )
    items = [vid, pic, verse, reading]

    # Bible reading matches BOTH Scriptures and Audio; verse picture is NOT in Pictures
    assert CueFilter.SCRIPTURES.matches(verse)
    assert CueFilter.SCRIPTURES.matches(reading)
    assert CueFilter.AUDIO.matches(reading)
    assert not CueFilter.PICTURES.matches(verse)

    # Keeping live cue preserves it in filtered rows with its original 1-based cue number
    rows = CueFilter.PICTURES.rows(items, keeping={vid.id})
    assert [(r.number, r.item.id) for r in rows] == [(1, vid.id), (2, pic.id)]

    # Adding a cue of another type resets filter back to ALL
    cam = MediaItem(name="Cam", path=Path("/"), type=MediaType.CAMERA, camera_id="cam:0")
    assert CueFilter.PICTURES.after(items, items + [cam]) is CueFilter.ALL


def test_screen_crop_and_conferencing_rules() -> None:
    crop = ScreenCrop(top=500, bottom=500, left=500, right=500)
    x, y, w, h = crop.kept(800, 600)
    assert w >= 39.9 and h >= 39.9

    zoom_win = ScreenTarget(kind=ScreenTargetKind.WINDOW, bundle_id="zoom.exe", app_name="Zoom", sound=True)
    assert zoom_win.is_conferencing_app
    assert zoom_win.sound_on is False

    disp = ScreenTarget(kind=ScreenTargetKind.DISPLAY, display_id=1, display_name="Display 1")
    assert disp.sound_on is False


def test_misc_models() -> None:
    slides = [CueSlide(0.0, Path("s1.png")), CueSlide(5.0, Path("s2.png")), CueSlide(12.0, Path("s3.png"))]
    assert MediaItem.slide_index(0.0, slides) == 0
    assert MediaItem.slide_index(4.96, slides) == 1  # 50ms lead tolerance
    assert MediaItem.slide_index(13.0, slides) == 2

    lv = LargeViewLayout.fit(1200, 700)
    assert lv.big > lv.side >= 180

    assert VideoStandard.matching(1920, 1080, 59.94, False) is not None
    assert PointerGeometry.normalize(50, 50, 0, 0, 100, 100) == (0.5, 0.5)
    assert PointerGeometry.normalize(-1, 50, 0, 0, 100, 100) is None
