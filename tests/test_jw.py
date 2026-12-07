"""Unit tests for JW Mode modules, Bible HTML parsing, VerseImage, VerseSlides, and YearText."""

from __future__ import annotations

from pathlib import Path

import pytest

from signalwin.jw.bible_audio import BIBLE_BOOKS, JWBibleAudio, VerseMarker
from signalwin.jw.bible_text import BibleText
from signalwin.jw.media_client import JWMediaClient, JWMediaError
from signalwin.jw.models import JWNotice
from signalwin.jw.songs_and_videos import JWSongs, JWVideos
from signalwin.jw.verse_image import BackgroundKind, VerseImage, VerseStyle, VerseTheme, built_in_backgrounds
from signalwin.jw.verse_slides import SlideLayout, SlideReadability, VerseSlides
from signalwin.jw.year_text import parse_year_text_html, render_year_text
from signalwin.models.media_item import RemoteVideo


def test_jw_songs_and_videos_parsing() -> None:
    assert JWSongs.numbers_from("1, 5-7, 5, 200, 12") == [1, 5, 6, 7, 12]
    assert len(BIBLE_BOOKS) == 66

    r1 = JWVideos.remote_from_key("docid-502018850_1_VIDEO", "E")
    assert r1 == RemoteVideo(doc_id=502018850, language="E")

    r2 = JWVideos.remote_from_key("pub-jwb_E_202501_3_VIDEO", "E")
    assert r2 == RemoteVideo(pub="jwb", issue=202501, track=3, language="E")


def test_jw_media_client_validation(tmp_path: Path) -> None:
    assert JWMediaClient.is_complete(1000, 1005)
    assert not JWMediaClient.is_complete(500, 1000)

    mp4 = tmp_path / "good.mp4"
    mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    assert JWMediaClient.holds("mp4", mp4)

    portal = tmp_path / "portal.mp4"
    portal.write_bytes(b"<!DOCTYPE html><html>Sign in</html>")
    assert not JWMediaClient.holds("mp4", portal)
    assert not JWMediaClient.holds("bin", portal)

    # Strict language check: never fall back to another language
    payload = {"files": {"S": {"MP4": [{"frameHeight": 720, "file": {"url": "https://example.com/a.mp4"}}]}}}
    with pytest.raises(JWMediaError) as exc:
        JWMediaClient.pick(payload, "E", 720, RemoteVideo(pub="sjjm", track=1, language="E"), "MP4")
    assert exc.value.kind == "notInLanguage"

    assert JWNotice.needs_confirmation(True, False) is True
    assert JWNotice.needs_confirmation(True, True) is False


def test_bible_audio_runs_and_text_parse() -> None:
    assert JWBibleAudio.runs({5, 6, 7, 9, 10, 12}) == [[5, 6, 7], [9, 10], [12]]
    assert abs(JWBibleAudio.seconds("00:01:26.706") - 86.706) < 1e-4

    sample_html = """
    <html><body>
    <p class="w_navigation">Prev Next</p>
    <p><span id="chapter1_verse1"></span><span class="w_ch"><strong>1</strong> </span>In the beginning God created the heavens and the earth.<a epub:type="noteref">*</a></p>
    <p><span id="chapter1_verse2"></span><strong><sup>2</sup></strong> Now the earth was formless &amp; desolate.</p>
    <div class="groupFootnote"><p>Footnote ignored</p></div>
    </body></html>
    """
    verses = BibleText.parse(sample_html, 1)
    assert verses == [
        (1, "In the beginning God created the heavens and the earth."),
        (2, "Now the earth was formless & desolate."),
    ]


def test_verse_image_slides_and_year_text(tmp_path: Path) -> None:
    style = VerseStyle(theme=VerseTheme.NAVY)
    img = VerseImage.render([(16, "For God loved the world so much.")], "John 3:16", style, size=(960, 540))
    assert img.size == (960, 540)

    # NTFS-safe write (colon replaced cleanly)
    out = VerseImage.write(img, tmp_path, "John 3:16")
    assert out.is_file()
    assert ":" not in out.name

    # Built-in backgrounds are bundled
    bgs = built_in_backgrounds()
    assert len(bgs) >= 2
    photo_style = VerseStyle(background_kind=BackgroundKind.PHOTO, photo_path=bgs[0])
    img_ph = VerseImage.render([(1, "In the beginning.")], "Genesis 1:1", photo_style, size=(640, 360))
    assert img_ph.size == (640, 360)

    # VerseSlides pagination & proportional timing
    markers = [
        VerseMarker(1, 0.0, 5.0),
        VerseMarker(2, 5.0, 10.0),
    ]
    long_text = " ".join(["Word"] * 120)
    slides = VerseSlides.plan(
        "Genesis",
        1,
        markers,
        {1: "Short verse.", 2: long_text},
        style,
        layout=SlideLayout.FIT,
        readability=SlideReadability.LARGER,
    )
    assert len(slides) >= 2
    assert slides[0].start == 0.0
    assert slides[1].start >= 5.0

    # Year text HTML parse & render
    yt_html = '<p class="sb">Yeartext \u201CTrust in Jehovah with all your heart.\u201D\u2014Proverbs 3:5.</p>'
    parsed = parse_year_text_html(yt_html)
    assert parsed is not None
    assert "Trust in Jehovah" in parsed[0]
    assert parsed[1] == "Proverbs 3:5"
    yt_img = render_year_text(parsed[0], parsed[1], size=(640, 360))
    assert yt_img.size == (640, 360)
