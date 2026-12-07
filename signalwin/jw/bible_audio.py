"""JWBibleAudio — 66 Bible books, jw.org MP3 verse markers, contiguous runs, and reading cues.

Port of JWBibleAudio.swift.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..models.media_item import CueSlide, EndAction, MediaItem, MediaType, RemoteVideo
from .media_client import PUB_MEDIA_ENDPOINT, USER_AGENT


@dataclass(frozen=True)
class BibleBook:
    id: int
    name: str
    chapters: int


@dataclass(frozen=True)
class VerseMarker:
    verse: int
    start: float
    duration: float


BIBLE_BOOKS: tuple[BibleBook, ...] = (
    # Hebrew-Aramaic Scriptures (1..39)
    BibleBook(1, "Genesis", 50),
    BibleBook(2, "Exodus", 40),
    BibleBook(3, "Leviticus", 27),
    BibleBook(4, "Numbers", 36),
    BibleBook(5, "Deuteronomy", 34),
    BibleBook(6, "Joshua", 24),
    BibleBook(7, "Judges", 21),
    BibleBook(8, "Ruth", 4),
    BibleBook(9, "1 Samuel", 31),
    BibleBook(10, "2 Samuel", 24),
    BibleBook(11, "1 Kings", 22),
    BibleBook(12, "2 Kings", 25),
    BibleBook(13, "1 Chronicles", 29),
    BibleBook(14, "2 Chronicles", 36),
    BibleBook(15, "Ezra", 10),
    BibleBook(16, "Nehemiah", 13),
    BibleBook(17, "Esther", 10),
    BibleBook(18, "Job", 42),
    BibleBook(19, "Psalms", 150),
    BibleBook(20, "Proverbs", 31),
    BibleBook(21, "Ecclesiastes", 12),
    BibleBook(22, "Song of Solomon", 8),
    BibleBook(23, "Isaiah", 66),
    BibleBook(24, "Jeremiah", 52),
    BibleBook(25, "Lamentations", 5),
    BibleBook(26, "Ezekiel", 48),
    BibleBook(27, "Daniel", 12),
    BibleBook(28, "Hosea", 14),
    BibleBook(29, "Joel", 3),
    BibleBook(30, "Amos", 9),
    BibleBook(31, "Obadiah", 1),
    BibleBook(32, "Jonah", 4),
    BibleBook(33, "Micah", 7),
    BibleBook(34, "Nahum", 3),
    BibleBook(35, "Habakkuk", 3),
    BibleBook(36, "Zephaniah", 3),
    BibleBook(37, "Haggai", 2),
    BibleBook(38, "Zechariah", 14),
    BibleBook(39, "Malachi", 4),
    # Christian Greek Scriptures (40..66)
    BibleBook(40, "Matthew", 28),
    BibleBook(41, "Mark", 16),
    BibleBook(42, "Luke", 24),
    BibleBook(43, "John", 21),
    BibleBook(44, "Acts", 28),
    BibleBook(45, "Romans", 16),
    BibleBook(46, "1 Corinthians", 16),
    BibleBook(47, "2 Corinthians", 13),
    BibleBook(48, "Galatians", 6),
    BibleBook(49, "Ephesians", 6),
    BibleBook(50, "Philippians", 4),
    BibleBook(51, "Colossians", 4),
    BibleBook(52, "1 Thessalonians", 5),
    BibleBook(53, "2 Thessalonians", 3),
    BibleBook(54, "1 Timothy", 6),
    BibleBook(55, "2 Timothy", 4),
    BibleBook(56, "Titus", 3),
    BibleBook(57, "Philemon", 1),
    BibleBook(58, "Hebrews", 13),
    BibleBook(59, "James", 5),
    BibleBook(60, "1 Peter", 5),
    BibleBook(61, "2 Peter", 3),
    BibleBook(62, "1 John", 5),
    BibleBook(63, "2 John", 1),
    BibleBook(64, "3 John", 1),
    BibleBook(65, "Jude", 1),
    BibleBook(66, "Revelation", 22),
)

BIBLE_BOOKS_BY_ID: dict[int, BibleBook] = {b.id: b for b in BIBLE_BOOKS}


class JWBibleAudio:
    @staticmethod
    def seconds(text: str) -> float:
        acc = 0.0
        for part in text.strip().split(":"):
            acc = acc * 60.0 + float(part)
        return acc

    @classmethod
    def parse_markers(cls, payload: dict[str, Any], language: str = "E") -> list[VerseMarker]:
        mp3s = payload.get("files", {}).get(language, {}).get("MP3", [])
        if not mp3s:
            return []
        raw_markers = (mp3s[0].get("markers") or {}).get("markers") or []
        out: list[VerseMarker] = []
        for m in raw_markers:
            try:
                v = int(m["verseNumber"])
                st = cls.seconds(str(m["startTime"]))
                dur = cls.seconds(str(m["duration"]))
                out.append(VerseMarker(verse=v, start=st, duration=dur))
            except Exception:
                continue
        out.sort(key=lambda x: x.verse)
        return out

    @classmethod
    def fetch_markers(cls, book: int, chapter: int, language: str = "E") -> list[VerseMarker]:
        params = urllib.parse.urlencode(
            {
                "output": "json",
                "fileformat": "MP3",
                "alllangs": "0",
                "langwritten": language,
                "pub": "nwt",
                "booknum": str(book),
                "track": str(chapter),
            }
        )
        url = f"{PUB_MEDIA_ENDPOINT}?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return cls.parse_markers(data, language)

    @staticmethod
    def runs(verses: set[int] | list[int]) -> list[list[int]]:
        ordered = sorted(set(verses))
        if not ordered:
            return []
        groups: list[list[int]] = [[ordered[0]]]
        for v in ordered[1:]:
            if v == groups[-1][-1] + 1:
                groups[-1].append(v)
            else:
                groups.append([v])
        return groups

    @classmethod
    def cues(
        cls,
        book: int,
        chapter: int,
        verses: set[int],
        markers: list[VerseMarker],
        videos_folder: Path,
        language: str = "E",
        cover: Callable[[list[int]], Path | None] | None = None,
        slides: Callable[[list[VerseMarker]], list[CueSlide]] | None = None,
    ) -> list[MediaItem]:
        by_v = {m.verse: m for m in markers if m.verse in verses}
        book_name = BIBLE_BOOKS_BY_ID[book].name if book in BIBLE_BOOKS_BY_ID else f"Book {book}"
        out: list[MediaItem] = []
        for run_vs in cls.runs(set(by_v.keys())):
            run_markers = [by_v[v] for v in run_vs]
            first, last = run_markers[0], run_markers[-1]
            label = (
                f"{book_name} {chapter}:{first.verse}"
                if first.verse == last.verse
                else f"{book_name} {chapter}:{first.verse}-{last.verse}"
            )
            remote = RemoteVideo(pub="nwt", track=chapter, language=language, audio_book=book)
            cue_slides: list[CueSlide] = []
            cover_path: Path | None = None
            if slides is not None:
                made = slides(run_markers)
                if made:
                    cover_path = made[0].path
                    if len(made) > 1:
                        cue_slides = made
            elif cover is not None:
                cover_path = cover(run_vs)

            out.append(
                MediaItem(
                    name=label,
                    path=videos_folder / f"pending-nwt-{book}-{chapter}.mp3",
                    type=MediaType.VIDEO,
                    on_end=EndAction.STOP,
                    is_missing=True,
                    source=MediaItem.BIBLE_READING_SOURCE,
                    remote=remote,
                    start_seconds=first.start,
                    end_seconds=last.start + last.duration,
                    cover_path=cover_path,
                    slides=cue_slides,
                )
            )
        return out
