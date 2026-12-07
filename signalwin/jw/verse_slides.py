"""VerseSlides & ReadingCues — readable Bible slide pagination, long-verse splitting, and timing.

Ports: VerseSlides.swift and ReadingCues.swift.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

from ..models.media_item import CueSlide, MediaItem
from .bible_audio import BIBLE_BOOKS_BY_ID, JWBibleAudio, VerseMarker
from .verse_image import VerseImage, VerseStyle, format_reference


class SlideLayout(str, Enum):
    ONE = "One picture"
    FIT = "Slides that stay readable"
    PER_VERSE = "A slide for each verse"


class SlideReadability(str, Enum):
    LARGER = "Larger"
    MEDIUM = "Medium"
    SMALLER = "Smaller"

    @property
    def minimum_points(self) -> float:
        return {
            SlideReadability.LARGER: 72.0,
            SlideReadability.MEDIUM: 56.0,
            SlideReadability.SMALLER: 44.0,
        }[self]


@dataclass(frozen=True)
class SlidePart:
    verse: int
    text: str
    continuation: bool = False

    @property
    def drawn_tuple(self) -> tuple[int, str]:
        return (0 if self.continuation else self.verse, self.text)


@dataclass
class PlannedSlide:
    start: float
    parts: list[SlidePart]
    reference: str = ""
    common_points: float | None = None

    @property
    def drawn_verses(self) -> list[tuple[int, str]]:
        return [p.drawn_tuple for p in self.parts]

    @property
    def verse_numbers(self) -> list[int]:
        return sorted({p.verse for p in self.parts})


PUNCT_ENDINGS = set(".;:,!?\u2014\u201D")


class VerseSlides:
    @classmethod
    def _split_long_verse(
        cls,
        verse_num: int,
        text: str,
        marker: VerseMarker,
        style: VerseStyle,
        min_pts: float,
    ) -> list[PlannedSlide]:
        words = text.split(" ")
        pieces: list[tuple[str, bool]] = []
        begin = 0
        while begin < len(words):
            cont = begin > 0
            end = begin + 1
            while end <= len(words):
                cand = " ".join(words[begin:end])
                drawn = [(0 if cont else verse_num, cand)]
                if VerseImage.fitting_size(drawn, style) >= min_pts:
                    end += 1
                else:
                    break
            fit_end = max(begin + 1, end - 1)
            if fit_end < len(words):
                enough = begin + max((fit_end - begin) // 2, 1)
                for back in range(fit_end, enough - 1, -1):
                    w = words[back - 1]
                    if w and w[-1] in PUNCT_ENDINGS:
                        fit_end = back
                        break
            pieces.append((" ".join(words[begin:fit_end]), cont))
            begin = fit_end

        total_chars = max(1, sum(len(t) for t, _ in pieces))
        slides: list[PlannedSlide] = []
        chars_before = 0
        for piece_text, cont in pieces:
            offset = marker.duration * (chars_before / total_chars)
            slides.append(
                PlannedSlide(
                    start=marker.start + offset,
                    parts=[SlidePart(verse=verse_num, text=piece_text, continuation=cont)],
                )
            )
            chars_before += len(piece_text)
        return slides

    @classmethod
    def plan(
        cls,
        book_name: str,
        chapter: int,
        markers: list[VerseMarker],
        verse_texts: dict[int, str],
        style: VerseStyle,
        layout: SlideLayout = SlideLayout.FIT,
        readability: SlideReadability = SlideReadability.MEDIUM,
    ) -> list[PlannedSlide]:
        if not markers:
            return []

        if layout is SlideLayout.ONE:
            parts = [SlidePart(m.verse, verse_texts.get(m.verse, "")) for m in markers if verse_texts.get(m.verse)]
            if not parts:
                return []
            ref = format_reference(book_name, chapter, [p.verse for p in parts])
            return [PlannedSlide(start=markers[0].start, parts=parts, reference=ref, common_points=None)]

        min_pts = readability.minimum_points
        slides: list[PlannedSlide] = []

        if layout is SlideLayout.PER_VERSE:
            for m in markers:
                txt = verse_texts.get(m.verse, "").strip()
                if not txt:
                    continue
                if VerseImage.fitting_size([(m.verse, txt)], style) < min_pts:
                    slides.extend(cls._split_long_verse(m.verse, txt, m, style, min_pts))
                else:
                    slides.append(PlannedSlide(start=m.start, parts=[SlidePart(m.verse, txt)]))
            common = 120.0
        else:
            # FIT: greedily pack consecutive verses while fitting_size >= min_pts
            cur_parts: list[SlidePart] = []
            cur_start: float = markers[0].start
            for m in markers:
                txt = verse_texts.get(m.verse, "").strip()
                if not txt:
                    continue
                cand_part = SlidePart(m.verse, txt)
                if not cur_parts:
                    if VerseImage.fitting_size([cand_part.drawn_tuple], style) < min_pts:
                        slides.extend(cls._split_long_verse(m.verse, txt, m, style, min_pts))
                    else:
                        cur_parts = [cand_part]
                        cur_start = m.start
                else:
                    trial = [p.drawn_tuple for p in cur_parts] + [cand_part.drawn_tuple]
                    if VerseImage.fitting_size(trial, style) >= min_pts:
                        cur_parts.append(cand_part)
                    else:
                        slides.append(PlannedSlide(start=cur_start, parts=cur_parts))
                        cur_parts = []
                        if VerseImage.fitting_size([cand_part.drawn_tuple], style) < min_pts:
                            slides.extend(cls._split_long_verse(m.verse, txt, m, style, min_pts))
                        else:
                            cur_parts = [cand_part]
                            cur_start = m.start
            if cur_parts:
                slides.append(PlannedSlide(start=cur_start, parts=cur_parts))
            common = (
                min(VerseImage.fitting_size(s.drawn_verses, style) for s in slides)
                if len(slides) > 1
                else None
            )

        for s in slides:
            s.reference = format_reference(book_name, chapter, s.verse_numbers)
            s.common_points = common
        return slides


@dataclass
class ReadingPick:
    book: int
    chapter: int
    verses: set[int]
    markers: list[VerseMarker]
    show_text: bool = False
    style: VerseStyle = field(default_factory=VerseStyle)
    layout: SlideLayout = SlideLayout.FIT
    readability: SlideReadability = SlideReadability.MEDIUM

    @property
    def cue_count(self) -> int:
        valid = self.verses.intersection(m.verse for m in self.markers)
        return len(JWBibleAudio.runs(valid))


def build_reading_cues(
    picks: list[ReadingPick],
    verse_lookup: Callable[[int, int], dict[int, str]],
    out_folder: Path,
    videos_folder: Path,
    language: str = "E",
    progress: Callable[[int, int], None] | None = None,
) -> list[MediaItem]:
    """Generate Bible reading cues + 1920x1080 verse slide PNGs with transactional rollback on error."""
    written: list[Path] = []
    all_cues: list[MediaItem] = []

    # Plan all slides first to report accurate total count
    planned_runs: list[tuple[ReadingPick, list[VerseMarker], list[PlannedSlide]]] = []
    total_slides = 0
    for pick in picks:
        by_v = {m.verse: m for m in pick.markers if m.verse in pick.verses}
        book_name = BIBLE_BOOKS_BY_ID[pick.book].name if pick.book in BIBLE_BOOKS_BY_ID else f"Book {pick.book}"
        vtexts = verse_lookup(pick.book, pick.chapter) if pick.show_text else {}
        for run in JWBibleAudio.runs(set(by_v.keys())):
            run_markers = [by_v[v] for v in run]
            if pick.show_text:
                plan = VerseSlides.plan(
                    book_name,
                    pick.chapter,
                    run_markers,
                    vtexts,
                    pick.style,
                    pick.layout,
                    pick.readability,
                )
            else:
                plan = []
            planned_runs.append((pick, run_markers, plan))
            total_slides += len(plan)

    done = 0
    try:
        for pick, run_markers, plan in planned_runs:
            made_slides: list[CueSlide] = []
            for idx, sl in enumerate(plan):
                img = VerseImage.render(
                    sl.drawn_verses,
                    sl.reference,
                    pick.style,
                    size=(1920, 1080),
                    max_points=sl.common_points,
                )
                path = VerseImage.write(img, out_folder, f"{sl.reference} slide {idx + 1}")
                written.append(path)
                made_slides.append(CueSlide(start=sl.start, path=path))
                done += 1
                if progress:
                    progress(done, max(1, total_slides))

            cues = JWBibleAudio.cues(
                book=pick.book,
                chapter=pick.chapter,
                verses={m.verse for m in run_markers},
                markers=run_markers,
                videos_folder=videos_folder,
                language=language,
                slides=(lambda _ms, ms=made_slides: ms) if made_slides else None,
            )
            all_cues.extend(cues)
        return all_cues
    except Exception:
        for p in written:
            p.unlink(missing_ok=True)
        raise
