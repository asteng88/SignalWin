"""Tests for JW Mode Meetings tab, weekly media extraction, and cue auto-creation."""

from __future__ import annotations

import datetime
import sqlite3
import tkinter as tk
from pathlib import Path

import pytest
from PIL import Image

from signalwin.core.display_manager import DisplayManager, ScreenRouter
from signalwin.core.media_manager import MediaManager
from signalwin.core.settings_store import SettingsStore
from signalwin.core.virtual_camera import VirtualCameraManager
from signalwin.jw.meetings import (
    BibleStudyTarget,
    GoverningBodyUpdate,
    MeetingKind,
    MeetingMediaItem,
    MidweekMeeting,
    WeekendMeeting,
    WeeklyMeetingsBundle,
    _extract_document_media,
    _extract_wol_cbs_links,
    _extract_wol_webpubvid_hints,
    _insert_before_concluding_song,
    _parse_wol_hash_range,
    build_midweek_cues,
    build_weekend_cues,
    fallback_mwb_issue,
    fallback_watchtower_issues,
    find_local_video_for_remote,
    format_song_label,
    format_week_label,
    monday_of_week,
    parse_governing_body_updates,
    parse_wol_issue,
)
from signalwin.models.media_item import MediaType, RemoteVideo
from signalwin.ui.bottom_tabs import BottomTabs


def _make_fake_jwpub_folder(folder: Path, *, kind: MeetingKind) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    # Create dummy content + decorative thumbnail images
    Image.new("RGB", (64, 64), (30, 80, 140)).save(folder / "100_univ_sqr.jpg")
    Image.new("RGB", (160, 90), (40, 110, 180)).save(folder / "100_univ_cnt_1.jpg")
    Image.new("RGB", (160, 90), (80, 140, 90)).save(folder / "100_univ_cnt_2.jpg")

    db = folder / "pub.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE Document (DocumentId INT, MepsDocumentId INT, Title TEXT, ContextTitle TEXT)"
    )
    conn.execute(
        "CREATE TABLE Multimedia (MultimediaId INT, MimeType TEXT, FilePath TEXT, Caption TEXT, "
        "KeySymbol TEXT, Track INT, IssueTagNumber INT, MepsDocumentId INT)"
    )
    conn.execute(
        "CREATE TABLE DocumentMultimedia (DocumentMultimediaId INT, DocumentId INT, MultimediaId INT, BeginParagraphOrdinal INT)"
    )

    if kind is MeetingKind.MIDWEEK:
        conn.execute(
            "INSERT INTO Document VALUES (1, 202026405, 'November 30–December 6', NULL)"
        )
        media_rows = [
            (1, "image/jpeg", "100_univ_sqr.jpg", "", None, None, 0, None),
            (2, "video/mp4", "", "", "sjjm", 65, 0, None),
            (3, "image/jpeg", "100_univ_cnt_1.jpg", "Ezekiel vision", None, None, 0, None),
            (4, "video/mp4", "", "", "nwtsv", 260, 0, None),
            (5, "video/mp4", "", "", "sjjm", 63, 0, None),
            (6, "video/mp4", "", "", "sjjm", 134, 0, None),
        ]
    else:
        conn.execute(
            "INSERT INTO Document VALUES (1, 2026566, 'Guard Against the Spirit', 'NOVEMBER 30–DECEMBER 6, 2026')"
        )
        media_rows = [
            (1, "image/jpeg", "100_univ_sqr.jpg", "", None, None, 0, None),
            (2, "video/mp4", "", "", "sjjm", 22, 0, None),
            (3, "image/jpeg", "100_univ_cnt_1.jpg", "Study pic 1", None, None, 0, None),
            (4, "image/jpeg", "100_univ_cnt_2.jpg", "Study pic 2", None, None, 0, None),
            (5, "video/mp4", "", "", "sjjm", 124, 0, None),
        ]

    for idx, row in enumerate(media_rows, start=1):
        conn.execute("INSERT INTO Multimedia VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
        conn.execute("INSERT INTO DocumentMultimedia VALUES (?, 1, ?, ?)", (idx, row[0], idx))

    conn.commit()
    conn.close()


def test_meeting_date_and_issue_helpers() -> None:
    sun = datetime.date(2026, 12, 6)
    mon = monday_of_week(sun)
    assert mon == datetime.date(2026, 11, 30)
    assert format_week_label(mon) == "Nov 30 – Dec 6, 2026"
    assert parse_wol_issue("Life and Ministry Meeting Workbook—2026 | November") == "202611"
    assert parse_wol_issue("The Watchtower (Study)—2026 | September") == "202609"
    assert fallback_mwb_issue(mon) == "202611"
    assert "202609" in fallback_watchtower_issues(mon)
    assert format_song_label(65, {65: "65. Move Ahead!"}) == "Song 65 – Move Ahead!"
    assert format_song_label(99, {}) == "Song 99"


def test_extract_document_media_and_cue_builders(tmp_path: Path) -> None:
    week_start = datetime.date(2026, 11, 30)
    song_titles = {22: "22. The Kingdom Is in Place", 42: "42. Prayer of God's Servant", 63: "63. Witnesses", 65: "65. Move Ahead!", 124: "124. Ever Loyal", 134: "134. Children"}

    mwb_dir = tmp_path / "mwb"
    _make_fake_jwpub_folder(mwb_dir, kind=MeetingKind.MIDWEEK)
    mw_title, mw_items = _extract_document_media(
        mwb_dir,
        meeting_kind=MeetingKind.MIDWEEK,
        week_start=week_start,
        target_meps_id=202026405,
        video_title_hints=["Introduction to Ezekiel"],
        song_titles=song_titles,
    )
    assert mw_title == "November 30–December 6"
    # Decorative _sqr thumbnail must be skipped -> 5 content items remain
    assert len(mw_items) == 5
    assert [i.section for i in mw_items] == [
        "Opening Song",
        "Treasures",
        "Treasures",
        "Middle Song",
        "Concluding Song",
    ]
    assert mw_items[2].title == "Introduction to Ezekiel"

    # Uncheck one item and verify build_midweek_cues skips it
    mw_items[1].included = False
    mw_cues = build_midweek_cues(
        MidweekMeeting(week_start=week_start, week_label="Nov 30 – Dec 6, 2026", items=mw_items),
        tmp_path / "videos",
    )
    assert len(mw_cues) == 4
    assert mw_cues[0].name == "Song 65 – Move Ahead!"
    assert mw_cues[0].needs_download is True

    # Weekend Watchtower extraction + Public Talk speaker song & media assembly
    wt_dir = tmp_path / "wt"
    _make_fake_jwpub_folder(wt_dir, kind=MeetingKind.WEEKEND)
    wt_title, wt_items = _extract_document_media(
        wt_dir,
        meeting_kind=MeetingKind.WEEKEND,
        week_start=week_start,
        song_titles=song_titles,
    )
    assert wt_title == "Guard Against the Spirit"
    assert len(wt_items) == 4
    assert [i.section for i in wt_items] == ["Middle Song", "Watchtower Study", "Watchtower Study", "Concluding Song"]

    speaker_pic = tmp_path / "TalkSlide.png"
    Image.new("RGB", (128, 72), (10, 20, 30)).save(speaker_pic)

    wk_cues = build_weekend_cues(
        WeekendMeeting(week_start=week_start, week_label="Nov 30 – Dec 6, 2026", article_title=wt_title, watchtower_items=wt_items),
        tmp_path / "videos",
        opening_song=42,
        speaker_media=[speaker_pic],
        song_titles=song_titles,
    )
    assert len(wk_cues) == 6
    assert wk_cues[0].name == "Song 42 – Prayer of God's Servant"
    assert wk_cues[1].name == "TalkSlide" and wk_cues[1].type is MediaType.IMAGE
    assert wk_cues[2].name == "Song 22 – The Kingdom Is in Place"
    assert wk_cues[5].name == "Song 124 – Ever Loyal"


def test_treasures_label_and_bible_study_book_extraction(tmp_path: Path) -> None:
    # 1. WOL CBS link parsing, paragraph range parsing, and webpubvid title/issue extraction
    mwb_html = """
    <h2>TREASURES FROM GOD’S WORD</h2>
    <p data-pid="5">1. First Talk</p>
    <h2>APPLY YOURSELF TO THE FIELD MINISTRY</h2>
    <p data-pid="20">3. Starting a Conversation</p>
    <p data-pid="30">8. Congregation Bible Study (30 min.) <a href="/wol/pc/r1/lp-e/202026405/10/0">wcg chap. 19</a></p>
    <p data-pid="32">Concluding Comments (3 min.) | <a href="/wol/pc/r1/lp-e/202026405/11/0">Song 134</a></p>
    """
    assert _extract_wol_cbs_links(mwb_html) == ["/wol/pc/r1/lp-e/202026405/10/0"]
    assert _parse_wol_hash_range("/wol/d/r1/lp-e/1102009053#h=20:0-30:0") == (20, 30)
    assert _parse_wol_hash_range("/wol/d/r1/lp-e/1102025919") == (None, None)

    cbs_html = '<a data-video="webpubvid://?pub=jwbai&amp;issue=201509&amp;track=1&amp;langwritten=E">Make a Success of Your Singleness (5:15)</a>'
    v_titles, v_issues = _extract_wol_webpubvid_hints(cbs_html)
    assert v_titles == {("jwbai", 1): "Make a Success of Your Singleness (5:15)"}
    assert v_issues == {("jwbai", 1): 201509}

    # 2. Book JWPUB with decorative stripe (1200x85), SVG (cat=6), real pictures (1200x675), and video
    book_dir = tmp_path / "wcg_E"
    book_dir.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 85), (10, 10, 10)).save(book_dir / "1102025961_univ_cnt_1.jpg")
    Image.new("RGB", (1200, 675), (40, 80, 140)).save(book_dir / "1102025919_univ_cnt_1.jpg")
    Image.new("RGB", (1200, 675), (60, 120, 80)).save(book_dir / "1102025919_univ_cnt_2.jpg")
    (book_dir / "1102025919_E_seg_01.svg").write_text("<svg/>", encoding="utf-8")

    db = book_dir / "wcg_E.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE Document (DocumentId INT, MepsDocumentId INT, Title TEXT, ContextTitle TEXT)")
    conn.execute(
        "CREATE TABLE Multimedia (MultimediaId INT, MimeType TEXT, FilePath TEXT, Caption TEXT, "
        "Label TEXT, CategoryType INT, KeySymbol TEXT, Track INT, IssueTagNumber INT, MepsDocumentId INT)"
    )
    conn.execute(
        "CREATE TABLE DocumentMultimedia (DocumentMultimediaId INT, DocumentId INT, MultimediaId INT, BeginParagraphOrdinal INT)"
    )
    conn.execute("INSERT INTO Document VALUES (25, 1102025919, 'They Fulfilled a Difficult Vow', '19 JEPHTHAH')")
    rows = [
        (1, "image/svg+xml", "1102025919_E_seg_01.svg", "", "Page spread", 6, None, None, 0, None, 1),
        (2, "image/jpeg", "1102025961_univ_cnt_1.jpg", "", "", 8, None, None, 0, None, 1),  # 1200x85 stripe -> skip
        (3, "image/jpeg", "1102025919_univ_cnt_1.jpg", "", "Jephthah kneeling in prayer", 8, None, None, 0, None, 9),
        (4, "image/jpeg", "1102025919_univ_cnt_2.jpg", "Picture A", "Alt text", 8, None, None, 0, None, 25),
        (5, "video/mp4", "", "", "", -1, "jwbai", 1, 0, None, 28),
    ]
    for mm_id, mime, fp, cap, lbl, cat, ks, tr, iss, meps, para in rows:
        conn.execute("INSERT INTO Multimedia VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (mm_id, mime, fp, cap, lbl, cat, ks, tr, iss, meps))
        conn.execute("INSERT INTO DocumentMultimedia VALUES (?, 25, ?, ?)", (mm_id, mm_id, para))
    conn.commit()
    conn.close()

    # Full chapter extraction: skips SVG & 1200x85 stripe, uses Label when Caption is empty, resolves video title & issue
    wk = datetime.date(2026, 11, 30)
    doc_t, full_items = _extract_document_media(
        book_dir,
        meeting_kind=MeetingKind.MIDWEEK,
        week_start=wk,
        target_meps_id=1102025919,
        video_title_map=v_titles,
        video_issue_map=v_issues,
        section_override="Bible Study · WCG",
    )
    assert doc_t == "They Fulfilled a Difficult Vow"
    assert [it.title for it in full_items] == [
        "Jephthah kneeling in prayer",
        "Picture A",
        "Make a Success of Your Singleness (5:15)",
    ]
    assert full_items[2].remote_video == RemoteVideo(pub="jwbai", track=1, issue=201509, language="E")

    # Partial chapter extraction (para 20..30) skips para 9 picture and keeps para 25 & 28
    _, partial_items = _extract_document_media(
        book_dir,
        meeting_kind=MeetingKind.MIDWEEK,
        week_start=wk,
        target_meps_id=1102025919,
        video_title_map=v_titles,
        video_issue_map=v_issues,
        para_range=(20, 30),
        section_override="Bible Study · WCG",
    )
    assert [it.title for it in partial_items] == ["Picture A", "Make a Success of Your Singleness (5:15)"]

    # Inserting CBS items places them right before Concluding Song
    mw_list = [
        MeetingMediaItem("Song 65", "Opening Song", "song", song_number=65),
        MeetingMediaItem("Treasures Pic", "Treasures", "image"),
        MeetingMediaItem("Song 63", "Middle Song", "song", song_number=63),
        MeetingMediaItem("Song 134", "Concluding Song", "song", song_number=134),
    ]
    _insert_before_concluding_song(mw_list, partial_items)
    assert [it.title for it in mw_list] == [
        "Song 65",
        "Treasures Pic",
        "Song 63",
        "Picture A",
        "Make a Success of Your Singleness (5:15)",
        "Song 134",
    ]


def test_songs_folder_detection_and_reuse(tmp_path: Path) -> None:
    from signalwin.core.media_library import MediaLibrary
    from signalwin.jw.songs_and_videos import JWSongs

    lib = MediaLibrary(tmp_path)
    songs_dir = lib.songs_folder
    assert songs_dir.name == "Songs" and songs_dir.is_dir()
    assert any(a.name == "Songs" for a in lib.usage())

    # Seed Song 22 and Song 63 in Songs folder
    s22 = songs_dir / "sjjm_E_022_r720P.mp4"
    s63 = songs_dir / "Song 63 - Witnesses.mp4"
    tiny = songs_dir / "sjjm_E_005_r720P.mp4"  # too small -> ignored
    s22.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
    s63.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
    tiny.write_bytes(b"short")

    found = JWSongs.downloaded_song_numbers(songs_dir)
    assert found == {22, 63}
    assert JWSongs.find_local_song(22, songs_dir) == s22
    assert JWSongs.find_local_song(63, songs_dir) == s63
    assert JWSongs.find_local_song(124, songs_dir) is None

    # JWSongs.cues reuses local Songs files directly (no download needed) and marks missing ones pending
    cues = JWSongs.cues([22, 124], lib.videos_folder, songs_folder=songs_dir)
    assert len(cues) == 2
    assert cues[0].path == s22 and cues[0].needs_download is False and cues[0].is_missing is False
    assert cues[1].needs_download is True and cues[1].remote is not None and cues[1].remote.track == 124

    # build_weekend_cues reuses Song 22 locally while keeping Song 124 pending
    wk_start = datetime.date(2026, 11, 30)
    wt = WeekendMeeting(
        week_start=wk_start,
        week_label="Nov 30 – Dec 6, 2026",
        watchtower_items=[
            MeetingMediaItem("Song 22 – Kingdom", "Middle Song", "song", remote_video=RemoteVideo(pub="sjjm", track=22), song_number=22),
            MeetingMediaItem("Song 124 – Ever Loyal", "Concluding Song", "song", remote_video=RemoteVideo(pub="sjjm", track=124), song_number=124),
        ],
    )
    wk_cues = build_weekend_cues(wt, lib.videos_folder, songs_folder=songs_dir, opening_song=63)
    assert len(wk_cues) == 3
    assert wk_cues[0].path == s63 and wk_cues[0].needs_download is False
    assert wk_cues[1].path == s22 and wk_cues[1].needs_download is False
    assert wk_cues[2].needs_download is True


def test_governing_body_updates_parsing_and_videos_cache(tmp_path: Path) -> None:
    from signalwin.core.media_library import MediaLibrary

    payload = {
        "category": {
            "media": [
                {
                    "naturalKey": "docid-1112024055_E_1_VIDEO",
                    "title": "2026 Governing Body Update #2",
                    "durationFormattedHHMM": "10:12",
                    "firstPublished": "2026-03-06T12:00:00.000Z",
                },
                {
                    "naturalKey": "docid-1112024071_E_1_VIDEO",
                    "title": "2026 Governing Body Update #7",
                    "durationFormattedHHMM": "12:49",
                    "firstPublished": "2026-10-16T12:00:00.000Z",
                },
                {
                    "naturalKey": "docid-1112024071_E_2_VIDEO",
                    "title": "2026 Governing Body Update #7 (Audio Description)",
                    "durationFormattedHHMM": "12:49",
                    "firstPublished": "2026-10-16T12:00:00.000Z",
                },
                {
                    "naturalKey": "docid-1112024068_E_1_VIDEO",
                    "title": "2026 Governing Body Update #6",
                    "durationFormattedHHMM": "14:15",
                    "firstPublished": "2026-09-04T12:00:00.000Z",
                },
                {
                    "naturalKey": "docid-1112023099_E_1_VIDEO",
                    "title": "2025 Governing Body Update #8",
                    "durationFormattedHHMM": "15:00",
                    "firstPublished": "2025-11-21T12:00:00.000Z",
                },
                {
                    "naturalKey": "docid-1112024080_E_1_VIDEO",
                    "title": "Special News Report: Convention Relief",
                    "durationFormattedHHMM": "04:30",
                    "firstPublished": "2026-10-20T12:00:00.000Z",
                },
            ]
        }
    }

    # 2026: newest-first, excludes Audio Description, 2025, and non-GB news
    updates_2026 = parse_governing_body_updates(payload, target_year=2026)
    assert [u.title for u in updates_2026] == [
        "2026 Governing Body Update #7",
        "2026 Governing Body Update #6",
        "2026 Governing Body Update #2",
    ]
    assert updates_2026[0].doc_id == 1112024071
    assert updates_2026[0].remote == RemoteVideo(doc_id=1112024071, language="E")

    # Early-year fallback (2027 has no updates yet -> falls back to 2026)
    updates_2027 = parse_governing_body_updates(payload, target_year=2027)
    assert [u.doc_id for u in updates_2027] == [1112024071, 1112024068, 1112024055]

    # Videos folder lookup & reuse in build_midweek_cues
    lib = MediaLibrary(tmp_path)
    videos_dir = lib.videos_folder
    assert videos_dir.name == "Videos" and videos_dir.is_dir()

    gb_file = videos_dir / "1112024071_E_cnt_1_r720P.mp4"
    gb_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
    other_track = videos_dir / "nwtsv_E_021_r720P.mp4"
    other_track.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)

    assert find_local_video_for_remote(RemoteVideo(doc_id=1112024071, language="E"), videos_dir) == gb_file
    assert find_local_video_for_remote(RemoteVideo(doc_id=1112024068, language="E"), videos_dir) is None
    # track=1 must NOT match track=21
    assert find_local_video_for_remote(RemoteVideo(pub="nwtsv", track=1, language="E"), videos_dir) is None
    assert find_local_video_for_remote(RemoteVideo(pub="nwtsv", track=21, language="E"), videos_dir) == other_track

    wk = datetime.date(2026, 11, 30)
    mw = MidweekMeeting(
        week_start=wk,
        week_label="Nov 30 – Dec 6, 2026",
        items=[
            MeetingMediaItem(
                title="2026 Governing Body Update #7",
                section="Living as Christians · GB Update",
                kind="video",
                remote_video=RemoteVideo(doc_id=1112024071, language="E"),
            ),
            MeetingMediaItem(
                title="2026 Governing Body Update #6",
                section="Living as Christians · GB Update",
                kind="video",
                remote_video=RemoteVideo(doc_id=1112024068, language="E"),
            ),
        ],
    )
    cues = build_midweek_cues(mw, videos_dir)
    assert len(cues) == 2
    assert cues[0].path == gb_file and cues[0].needs_download is False and cues[0].is_missing is False
    assert cues[1].needs_download is True and cues[1].remote is not None and cues[1].remote.doc_id == 1112024068


def test_meetings_tab_visibility_and_auto_create_cues(tmp_path: Path) -> None:
    from signalwin.core.media_library import MediaLibrary
    from signalwin.models.media_item import MediaItem
    from signalwin.ui.main_window import MainWindow
    from signalwin.ui.widgets import DownloadingIndicator

    root = tk.Tk()
    root.withdraw()
    settings = SettingsStore(tmp_path / "settings.json")
    app = MainWindow(
        root,
        settings=settings,
        enable_audio_streams=False,
        auto_discover_cameras=False,
        restore_autosave=False,
    )
    app.media.library = MediaLibrary(tmp_path / "lib")
    media = app.media

    try:
        root.update_idletasks()

        # JW Mode OFF by default -> Meetings tab in top Cues bar must NOT be visible
        assert app.cue_panel.has_meetings_tab is False

        # Turn JW Mode ON -> Meetings tab appears immediately in top Cues bar
        settings.set("jw.mode", True)
        app.cue_panel.refresh()
        root.update_idletasks()
        assert app.cue_panel.has_meetings_tab is True

        dlg = app.open_meetings(auto_fetch=False)
        mp = dlg.panel
        wk = mp.week_start
        img1 = tmp_path / "wt_pic.png"
        spk1 = tmp_path / "speaker_1.png"
        spk2 = tmp_path / "speaker_2.png"
        for p in (img1, spk1, spk2):
            Image.new("RGB", (64, 36), (50, 70, 90)).save(p)

        mp.bundle = WeeklyMeetingsBundle(
            week_start=wk,
            week_label=format_week_label(wk),
            midweek=MidweekMeeting(
                week_start=wk,
                week_label=format_week_label(wk),
                items=[
                    MeetingMediaItem("Song 65 – Move Ahead!", "Opening Song", "song", remote_video=RemoteVideo(pub="sjjm", track=65), song_number=65),
                    MeetingMediaItem("Midweek Picture", "Midweek Meeting", "image", image_path=img1),
                ],
            ),
            weekend=WeekendMeeting(
                week_start=wk,
                week_label=format_week_label(wk),
                article_title="Test Watchtower Study",
                watchtower_items=[
                    MeetingMediaItem("Song 22 – Kingdom", "Middle Song", "song", remote_video=RemoteVideo(pub="sjjm", track=22), song_number=22),
                    MeetingMediaItem("WT Study Pic", "Watchtower Study", "image", image_path=img1),
                    MeetingMediaItem("Song 124 – Ever Loyal", "Concluding Song", "song", remote_video=RemoteVideo(pub="sjjm", track=124), song_number=124),
                ],
            ),
            song_titles={42: "42. Prayer of God's Servant"},
        )

        # Weekend mode: choose Opening Song + import regular Speaker Media + .jwlplaylist -> Auto-Create Cues
        import zipfile

        pl_path = tmp_path / "SundayTalk.jwlplaylist"
        pl_db = tmp_path / "userData.db"
        conn = sqlite3.connect(pl_db)
        conn.execute("CREATE TABLE PlaylistItem (PlaylistItemId INT, Label TEXT, StartTrimOffsetTicks INT)")
        conn.execute("CREATE TABLE TagMap (PlaylistItemId INT, Position INT)")
        conn.execute("CREATE TABLE IndependentMedia (IndependentMediaId INT, FilePath TEXT, MimeType TEXT)")
        conn.execute("CREATE TABLE PlaylistItemIndependentMediaMap (PlaylistItemId INT, IndependentMediaId INT)")
        conn.execute(
            "CREATE TABLE Location (LocationId INT, KeySymbol TEXT, Track INT, IssueTagNumber INT, DocumentId INT, MepsLanguage INT)"
        )
        conn.execute(
            "CREATE TABLE PlaylistItemLocationMap (PlaylistItemId INT, LocationId INT, MajorMultimediaType INT)"
        )
        conn.execute("INSERT INTO PlaylistItem VALUES (1, 'Playlist Slide', 0)")
        conn.execute("INSERT INTO PlaylistItem VALUES (2, 'Talk Video Clip', 50000000)")  # 5.0s trim
        conn.execute("INSERT INTO TagMap VALUES (1, 0)")
        conn.execute("INSERT INTO TagMap VALUES (2, 1)")
        conn.execute("INSERT INTO IndependentMedia VALUES (10, 'slide_a.png', 'image/png')")
        conn.execute("INSERT INTO PlaylistItemIndependentMediaMap VALUES (1, 10)")
        conn.execute("INSERT INTO Location VALUES (20, 'nwtsv', 15, 0, 0, 0)")
        conn.execute("INSERT INTO PlaylistItemLocationMap VALUES (2, 20, 1)")
        conn.commit()
        conn.close()

        pl_img = tmp_path / "slide_a.png"
        Image.new("RGB", (64, 36), (30, 90, 130)).save(pl_img)
        with zipfile.ZipFile(pl_path, "w") as zf:
            zf.write(pl_db, "userData.db")
            zf.write(pl_img, "slide_a.png")

        mp.downloads = None  # don't hit network during unit test
        mp.set_meeting_kind(MeetingKind.WEEKEND)
        mp.set_opening_song(42)
        mp.import_speaker_media([spk1, spk2])
        mp.move_speaker_media(1, -1)  # swap spk2 before spk1
        mp.import_speaker_media([pl_path])
        # Verify persistence round-trip reloads both files & .jwlplaylist entries
        mp._load_week_state()
        assert len(mp._speaker_media) == 4
        root.update_idletasks()

        count = mp.auto_create_cues()
        assert count == 8
        assert [c.name for c in media.media_items] == [
            "Song 42 – Prayer of God's Servant",
            "speaker_2",
            "speaker_1",
            "Playlist Slide",
            "Talk Video Clip",
            "Song 22 – Kingdom",
            "WT Study Pic",
            "Song 124 – Ever Loyal",
        ]
        assert media.media_items[3].type is MediaType.IMAGE and media.media_items[3].is_missing is False
        assert media.media_items[4].needs_download is True
        assert media.media_items[4].remote == RemoteVideo(pub="nwtsv", track=15, language="E")
        assert abs(media.media_items[4].start_seconds - 5.0) < 0.05

        # Midweek mode with Governing Body Update insertion (before Concluding Song) & Replace list = True
        mp.bundle.midweek.items.append(
            MeetingMediaItem(
                "Song 134 – Children",
                "Concluding Song",
                "song",
                remote_video=RemoteVideo(pub="sjjm", track=134),
                song_number=134,
            )
        )
        gb_saved = app.media.library.videos_folder / "1112024071_E_cnt_1_r720P.mp4"
        gb_saved.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
        gb_upd = GoverningBodyUpdate(
            doc_id=1112024071,
            title="2026 Governing Body Update #7",
            duration="12:49",
            year=wk.year,
            published="2026-10-16",
            remote=RemoteVideo(doc_id=1112024071, language="E"),
        )
        mp.set_meeting_kind(MeetingKind.MIDWEEK)
        inserted = mp.insert_governing_body_update(gb_upd, target_kind=MeetingKind.MIDWEEK, auto_download=False)
        assert inserted is not None
        # Deduplication check
        mp.insert_governing_body_update(gb_upd, target_kind=MeetingKind.MIDWEEK, auto_download=False)
        assert [it.title for it in mp.bundle.midweek.items] == [
            "Song 65 – Move Ahead!",
            "Midweek Picture",
            "2026 Governing Body Update #7",
            "Song 134 – Children",
        ]

        mp._replace_list = True
        count_mw = mp.auto_create_cues()
        assert count_mw == 4
        assert [c.name for c in media.media_items] == [
            "Song 65 – Move Ahead!",
            "Midweek Picture",
            "2026 Governing Body Update #7",
            "Song 134 – Children",
        ]
        # Cached Governing Body Update in Videos folder is immediately ready (no download needed)
        assert media.media_items[2].path == gb_saved and media.media_items[2].needs_download is False
        # Default transitions: Songs & Videos -> Fade to Main Camera; Still Images -> Stay on Screen (manual)
        from signalwin.models.media_item import EndAction

        assert media.media_items[0].on_end is EndAction.CAMERA and media.media_items[0].end_fade is True  # Song 65
        assert media.media_items[1].on_end is EndAction.FREEZE and media.media_items[1].end_fade is False  # Still Image
        assert media.media_items[2].on_end is EndAction.CAMERA and media.media_items[2].end_fade is True  # GB Update Video
        assert media.media_items[3].on_end is EndAction.CAMERA and media.media_items[3].end_fade is True  # Song 134
        mp.remove_meeting_item(mp.bundle.midweek.items, inserted)
        assert len(mp.bundle.midweek.items) == 3
        dlg.destroy()

        # Verify animated Downloading indicator on active/queued cue cards & top header bar
        # media.media_items has Song 65 (needs_download), Midweek Pic (ready), GB Update #7 (ready in Videos), Song 134 (needs_download)
        c_dl = media.media_items[0]
        app.downloads.is_running = True
        app.downloads.current_cue_id = c_dl.id
        app.downloads.current_progress = 0.52
        app.downloads.overall = 0.26
        app.downloads.status = "Downloading Song 65 (1 of 2)…"
        app._on_download_changed()
        root.update_idletasks()

        assert app._header_dl_visible is True
        assert isinstance(app._header_dl_indicator, DownloadingIndicator)
        assert len(app.cue_panel._dl_cards) == 2
        assert app.cue_panel._dl_cards[0].dl_state == "active"
        assert "Downloading" in app.cue_panel._dl_cards[0]._downloading_detail_text()
        assert "52%" in app.cue_panel._dl_cards[0]._downloading_detail_text()
        assert app.cue_panel._dl_cards[1].dl_state == "queued"

        app.downloads.is_running = False
        app.downloads.current_cue_id = None
        app._on_download_changed()
        root.update_idletasks()
        assert app._header_dl_visible is False
        assert len(app.cue_panel._dl_cards) == 0

        # Turn JW Mode OFF -> Meetings tab hides cleanly
        settings.set("jw.mode", False)
        app._on_jw_mode_changed(False)
        root.update_idletasks()
        assert app.cue_panel.has_meetings_tab is False
    finally:
        app.shutdown()
        root.destroy()


def test_meeting_section_classification_and_badges() -> None:
    from signalwin.ui.meeting_sections import (
        SECTIONS,
        render_section_badge_pil,
        section_for_cue_source,
        section_for_midweek_label,
    )

    assert set(SECTIONS.keys()) == {
        "opening",
        "treasures",
        "apply",
        "living",
        "public_talk",
        "watchtower",
    }

    # Midweek raw section labels -> official workbook section styles
    assert section_for_midweek_label("Opening Song").key == "opening"
    assert section_for_midweek_label("Treasures").key == "treasures"
    assert section_for_midweek_label("Treasures From God's Word").key == "treasures"
    assert section_for_midweek_label("Apply Yourself").key == "apply"
    assert section_for_midweek_label("Apply Yourself to the Field Ministry").key == "apply"
    assert section_for_midweek_label("Middle Song").key == "living"
    assert section_for_midweek_label("Living as Christians").key == "living"
    assert section_for_midweek_label("Living as Christians · GB Update").key == "living"
    assert section_for_midweek_label("Bible Study").key == "living"
    assert section_for_midweek_label("Concluding Song").key == "living"

    # Cue MediaItem.source -> colored section headers for both Midweek & Weekend
    assert section_for_cue_source("Midweek · Opening Song").key == "opening"
    assert section_for_cue_source("Midweek · Treasures").key == "treasures"
    assert section_for_cue_source("Midweek · Apply Yourself").key == "apply"
    assert section_for_cue_source("Midweek · Living as Christians").key == "living"
    assert section_for_cue_source("Midweek · Bible Study").key == "living"
    assert section_for_cue_source("Midweek · Concluding Song").key == "living"
    assert section_for_cue_source("Public Talk · Opening Song").key == "public_talk"
    assert section_for_cue_source("Public Talk · Speaker Media").key == "public_talk"
    assert section_for_cue_source("Watchtower · Opening Song").key == "watchtower"
    assert section_for_cue_source("Watchtower · Study").key == "watchtower"
    assert section_for_cue_source("Watchtower · Concluding Song").key == "watchtower"
    assert section_for_cue_source("Speaker Playlist.jwlplaylist") is None
    assert section_for_cue_source("") is None

    # Every section icon badge renders a crisp non-empty RGBA image
    for sec in SECTIONS.values():
        img = render_section_badge_pil(sec, size=24)
        assert img.size == (24, 24)
        assert img.mode == "RGBA"
        # Ensure icon pixels are actually drawn (not solid/blank)
        extrema = img.getextrema()
        assert extrema[3][1] == 255


def test_cue_list_sections_meeting_canvas_and_smooth_resize(tmp_path: Path) -> None:
    import ctypes
    from ctypes import wintypes
    import sys
    import time

    from signalwin.core.media_library import MediaLibrary
    from signalwin.core.media_manager import MediaManager
    from signalwin.jw.songs_and_videos import VideoDownloadManager
    from signalwin.models.appearance import AppearanceMode
    from signalwin.models.media_item import MediaItem
    from signalwin.ui.cue_list_panel import CueListPanel
    from signalwin.ui.meetings_tab import _MeetingItemsCanvas
    from signalwin.ui.theme import apply_modernttk_theme, install_smooth_resize

    root = tk.Tk()
    root.withdraw()
    try:
        apply_modernttk_theme(root, AppearanceMode.DARK)
        lib = MediaLibrary(tmp_path / "lib")
        mm = MediaManager(library=lib, settings=SettingsStore(tmp_path / "s.json"))
        dl = VideoDownloadManager(mm)
        panel = CueListPanel(root, media=mm, downloads=dl, callbacks={})
        panel.pack(fill="both", expand=True)

        # 1) Midweek cues grouped into all 4 colored workbook sections
        p_vid = tmp_path / "clip.mp4"
        p_img = tmp_path / "pic.png"
        mw_cues = [
            MediaItem(name="Song 65", type=MediaType.VIDEO, path=p_vid, source="Midweek · Opening Song"),
            MediaItem(name="Treasures Picture", type=MediaType.IMAGE, path=p_img, source="Midweek · Treasures"),
            MediaItem(name="Ministry Video", type=MediaType.VIDEO, path=p_vid, source="Midweek · Apply Yourself"),
            MediaItem(name="Song 120", type=MediaType.VIDEO, path=p_vid, source="Midweek · Middle Song"),
            MediaItem(name="Congregation Bible Study", type=MediaType.IMAGE, path=p_img, source="Midweek · Bible Study"),
            MediaItem(name="Song 134", type=MediaType.VIDEO, path=p_vid, source="Midweek · Concluding Song"),
        ]
        mm.media_items = list(mw_cues)
        panel.refresh()
        root.update_idletasks()
        assert [hdr.section.key for hdr in panel._section_headers] == [
            "opening",
            "treasures",
            "apply",
            "living",
        ]

        # 2) Weekend cues grouped into Public Talk + Watchtower Study collapsible section boxes
        wk_cues = [
            MediaItem(name="Song 10", type=MediaType.VIDEO, path=p_vid, source="Public Talk · Opening Song"),
            MediaItem(name="Speaker Slide 1", type=MediaType.IMAGE, path=p_img, source="Public Talk · Speaker Media"),
            MediaItem(name="Song 22", type=MediaType.VIDEO, path=p_vid, source="Watchtower · Opening Song"),
            MediaItem(name="WT Study Picture", type=MediaType.IMAGE, path=p_img, source="Watchtower · Study"),
            MediaItem(name="Song 124", type=MediaType.VIDEO, path=p_vid, source="Watchtower · Concluding Song"),
        ]
        mm.media_items = list(wk_cues)
        panel.refresh()
        root.update_idletasks()
        assert [hdr.section.key for hdr in panel._section_headers] == [
            "public_talk",
            "watchtower",
        ]
        assert len(panel._section_boxes) == 2
        assert panel._section_boxes[0].expanded is True
        assert panel._section_boxes[0].body.winfo_manager() == "pack"

        # Collapse Public Talk -> body unmaps & state persists across refresh()
        panel._section_boxes[0].toggle()
        root.update_idletasks()
        assert panel._section_boxes[0].expanded is False
        assert "public_talk" in panel._collapsed_sections
        assert panel._section_boxes[0].body.winfo_manager() == ""

        panel.refresh()
        root.update_idletasks()
        assert panel._section_boxes[0].expanded is False
        assert panel._section_boxes[1].expanded is True

        # Expand Public Talk again -> body remaps
        panel._section_boxes[0].toggle()
        root.update_idletasks()
        assert panel._section_boxes[0].expanded is True
        assert "public_talk" not in panel._collapsed_sections
        assert panel._section_boxes[0].body.winfo_manager() == "pack"

        # Plain non-meeting cues produce zero section headers
        mm.media_items = [MediaItem(name="Custom Clip", type=MediaType.VIDEO, path=p_vid)]
        panel.refresh()
        root.update_idletasks()
        assert panel._section_headers == []

        # 3) Single-HWND _MeetingItemsCanvas grouped sections, checkbox click, & in-place saved pill update
        items = [
            MeetingMediaItem(
                "Song 65 – Move Ahead!",
                "Opening Song",
                "song",
                remote_video=RemoteVideo(pub="sjjm", track=65),
                song_number=65,
            ),
            MeetingMediaItem("Treasures Pic", "Treasures", "image"),
            MeetingMediaItem("Ministry Clip", "Apply Yourself", "video", remote_video=RemoteVideo(pub="nwtsv", track=9)),
            MeetingMediaItem("Song 120", "Middle Song", "song", remote_video=RemoteVideo(pub="sjjm", track=120), song_number=120),
        ]
        canvas = _MeetingItemsCanvas(
            root,
            items=items,
            songs_folder=lib.songs_folder,
            videos_folder=lib.videos_folder,
            grouped=True,
        )
        canvas.pack(fill="x")
        root.update_idletasks()
        canvas._redraw()

        sec_keys = [obj.key for kind, _y, _h, obj in canvas._layout if kind == "section"]
        assert sec_keys == ["opening", "treasures", "apply", "living"]
        assert len(canvas._row_hits) == 4
        assert canvas.winfo_reqheight() > 140

        y0, y1, _idx0, it0, _rm0 = canvas._row_hits[0]
        assert it0 is items[0] and it0.included is True
        ev = type("E", (), {"x": 20, "y": int((y0 + y1) / 2)})()
        canvas._on_click(ev)  # type: ignore[arg-type]
        assert items[0].included is False

        # Save Song 65 locally -> update_saved_states() picks it up in-place
        (lib.songs_folder / "sjjm_E_065_r720P.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
        canvas.update_saved_states()
        assert 65 in canvas._saved_songs

        # 4) Win32 pure-GDI smooth resize hook lifecycle
        if sys.platform == "win32":
            class _Rect(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetAncestor.restype = wintypes.HWND
            user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
            user32.SendMessageW.restype = ctypes.c_ssize_t

            dlg = tk.Toplevel(root)
            dlg.geometry("360x240")
            tk.Label(dlg, text="Smooth Resize Test").pack(fill="both", expand=True)
            install_smooth_resize(dlg)
            for _ in range(5):
                root.update()
                time.sleep(0.015)

            ref = getattr(dlg, "_smooth_resize_ref", None)
            assert ref is not None
            _cb, st = ref
            anc = int(user32.GetAncestor(dlg.winfo_id(), 2))
            assert st["hooked_hwnd"] == anc

            rc = _Rect(0, 0, 420, 300)
            user32.SendMessageW(anc, 0x0214, 8, ctypes.byref(rc))
            assert st["active"] is True
            user32.SendMessageW(anc, 0x0232, 0, None)
            assert st["active"] is False
            dlg.destroy()
    finally:
        root.destroy()
