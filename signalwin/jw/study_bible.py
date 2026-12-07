"""StudyBible & StudyBibleStore — nwtsty downloader, double-unzip installer, and SQLite browser.

Port of StudyBible.swift.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..core.media_library import LibraryUse, MediaLibrary
from ..models.media_item import MediaItem, MediaType, RemoteVideo
from .media_client import PUB_MEDIA_ENDPOINT, USER_AGENT, JWMediaClient, ResolvedVideo
from .models import JWImportError, SQLiteReader, safe_unzip


@dataclass(frozen=True)
class StudyMediaItem:
    id: str
    title: str
    image_path: Path | None = None
    thumbnail_path: Path | None = None
    remote_video: RemoteVideo | None = None

    @property
    def is_video(self) -> bool:
        return self.remote_video is not None


@dataclass
class StudySection:
    id: int
    title: str
    items: list[StudyMediaItem] = field(default_factory=list)


class StudyBible:
    """Loaded nwtsty Study Bible media index."""

    def __init__(
        self,
        folder: Path,
        by_chapter: dict[tuple[int, int], list[StudyMediaItem]],
        intro: list[StudySection],
        appendices: dict[str, list[StudySection]],
    ) -> None:
        self.folder = folder
        self.by_chapter = by_chapter
        self.intro = intro
        self.appendices = appendices

    def books_with_media(self) -> set[int]:
        return {book for (book, _ch), items in self.by_chapter.items() if items}

    def chapters_with_media(self, book: int) -> set[int]:
        return {ch for (b, ch), items in self.by_chapter.items() if b == book and items}

    @staticmethod
    def _clean_caption(raw: str | None) -> str:
        if not raw:
            return ""
        s = re.sub(r"<[^>]+>", "", raw)
        return re.sub(r"\s+", " ", s).strip()

    @classmethod
    def _group_rows(
        cls,
        rows: list[dict[str, Any]],
        folder: Path,
        language: str,
    ) -> list[StudyMediaItem]:
        order: list[str] = []
        grouped: dict[str, list[dict[str, Any]]] = {}
        for idx, r in enumerate(rows):
            label = str(r.get("Label") or f"item-{idx}")
            if label not in grouped:
                order.append(label)
                grouped[label] = []
            grouped[label].append(r)

        out: list[StudyMediaItem] = []
        for idx, label in enumerate(order):
            grp = grouped[label]
            vid = next(
                (
                    r
                    for r in grp
                    if str(r.get("Mime") or "").startswith("video/")
                    and r.get("Key")
                    and r.get("Track")
                ),
                None,
            )
            imgs = [r for r in grp if str(r.get("Mime") or "").startswith("image/")]
            if vid is not None:
                thumb_path: Path | None = None
                for im in imgs:
                    fp = str(im.get("FilePath") or "")
                    safe = MediaLibrary.safe_pack_file(fp, folder)
                    if safe and safe.is_file():
                        thumb_path = safe
                        break
                title = cls._clean_caption(vid.get("Caption")) or label
                rv = RemoteVideo(
                    pub=str(vid["Key"]),
                    track=int(vid["Track"]),
                    language=language,
                )
                out.append(
                    StudyMediaItem(
                        id=f"vid-{label}-{idx}",
                        title=title,
                        thumbnail_path=thumb_path,
                        remote_video=rv,
                    )
                )
                continue

            if imgs:
                best = next(
                    (
                        r
                        for r in imgs
                        if "_sqs" not in str(r.get("FilePath") or "").lower()
                        and "_sqr" not in str(r.get("FilePath") or "").lower()
                    ),
                    imgs[0],
                )
                safe = MediaLibrary.safe_pack_file(str(best.get("FilePath") or ""), folder)
                if safe and safe.is_file():
                    title = cls._clean_caption(best.get("Caption")) or label
                    out.append(
                        StudyMediaItem(
                            id=f"img-{label}-{idx}",
                            title=title,
                            image_path=safe,
                            thumbnail_path=safe,
                        )
                    )
        return out

    @classmethod
    def missing_picture_share(cls, folder: Path) -> float:
        db = next(folder.glob("*.db"), None)
        if db is None:
            return 1.0
        with SQLiteReader(db) as rdr:
            rows = rdr.query("select FilePath from Multimedia where MimeType like 'image/%'")
        if not rows:
            return 0.0
        missing = 0
        for row in rows:
            safe = MediaLibrary.safe_pack_file(str(row.get("FilePath") or ""), folder)
            if not safe or not safe.is_file():
                missing += 1
        return missing / len(rows)

    @classmethod
    def load(cls, folder: Path, language: str = "E") -> "StudyBible":
        db = next(folder.glob("*.db"), None)
        if db is None:
            raise JWImportError("The Study Bible has no content database.")
        by_chapter: dict[tuple[int, int], list[StudyMediaItem]] = {}
        intro_sections: list[StudySection] = []
        appendices: dict[str, list[StudySection]] = {"A": [], "B": [], "C": []}

        with SQLiteReader(db) as rdr:
            # 1. Chapter verse multimedia
            vrows = rdr.query(
                """
                select bc.BookNumber as A, bc.ChapterNumber as B,
                       m.Label as Label, m.Caption as Caption, m.FilePath as FilePath,
                       m.MimeType as Mime, m.KeySymbol as Key, m.Track as Track
                from VerseMultimediaMap v
                join Multimedia m on m.MultimediaId = v.MultimediaId
                join BibleChapter bc on v.BibleVerseId between bc.FirstVerseId and bc.LastVerseId
                order by bc.BookNumber, bc.ChapterNumber, v.VerseMultimediaMapId
                """
            )
            buckets: dict[tuple[int, int], list[dict[str, Any]]] = {}
            for r in vrows:
                buckets.setdefault((int(r["A"]), int(r["B"])), []).append(r)

            # 2. Book intro multimedia (chapter 0)
            brows = rdr.query(
                """
                select b.BibleBookId as A, 0 as B,
                       m.Label as Label, m.Caption as Caption, m.FilePath as FilePath,
                       m.MimeType as Mime, m.KeySymbol as Key, m.Track as Track
                from BibleBook b
                join DocumentMultimedia dm on dm.DocumentId = b.IntroDocumentId
                join Multimedia m on m.MultimediaId = dm.MultimediaId
                order by b.BibleBookId, dm.DocumentMultimediaId
                """
            )
            for r in brows:
                buckets.setdefault((int(r["A"]), 0), []).append(r)

            for key, rows in buckets.items():
                items = cls._group_rows(rows, folder, language)
                if items:
                    by_chapter[key] = items

            # 3. Intro & Appendices
            doc_titles = {
                int(r["A"]): str(r.get("Title") or "")
                for r in rdr.query("select DocumentId as A, Title from Document")
            }

            def _load_sections(where_sql: str) -> list[StudySection]:
                srows = rdr.query(
                    f"""
                    select d.DocumentId as A, m.Label as Label, m.Caption as Caption,
                           m.FilePath as FilePath, m.MimeType as Mime, m.KeySymbol as Key, m.Track as Track
                    from Document d
                    join DocumentMultimedia dm on dm.DocumentId = d.DocumentId
                    join Multimedia m on m.MultimediaId = dm.MultimediaId
                    where {where_sql}
                    order by d.DocumentId, dm.DocumentMultimediaId
                    """
                )
                sec_map: dict[int, list[dict[str, Any]]] = {}
                sec_order: list[int] = []
                for r in srows:
                    did = int(r["A"])
                    if did not in sec_map:
                        sec_order.append(did)
                        sec_map[did] = []
                    sec_map[did].append(r)
                out: list[StudySection] = []
                for did in sec_order:
                    items = cls._group_rows(sec_map[did], folder, language)
                    if items:
                        out.append(StudySection(id=did, title=doc_titles.get(did, f"Section {did}"), items=items))
                return out

            intro_sections = _load_sections("d.Class = 11 or d.DocumentId = 3")
            for letter in ("A", "B", "C"):
                appendices[letter] = _load_sections(f"d.Class = 14 and d.Title like '{letter}%'")

        if not by_chapter:
            raise JWImportError("The Study Bible didn’t arrive whole. Try again.")
        return cls(folder=folder, by_chapter=by_chapter, intro=intro_sections, appendices=appendices)

    @staticmethod
    def cue_for(item: StudyMediaItem, videos_folder: Path) -> MediaItem | None:
        if item.remote_video is not None:
            r = item.remote_video
            return MediaItem(
                name=item.title,
                path=videos_folder / f"pending-{r.pub or 'doc'}-{r.track or 0}.mp4",
                type=MediaType.VIDEO,
                remote=r,
                is_missing=True,
                source="Study Bible",
                cover_path=item.thumbnail_path,
            )
        if item.image_path is not None:
            return MediaItem(
                name=item.title,
                path=item.image_path,
                type=MediaType.IMAGE,
                source="Study Bible",
            )
        return None


class StudyBibleStore:
    """Downloads, double-unzips, and caches the nwtsty Study Bible in Publications/nwtsty/."""

    def __init__(self, library: MediaLibrary) -> None:
        self.library = library

    @property
    def folder(self) -> Path:
        return self.library.publications_folder / "nwtsty"

    def installed(self, language: str = "E") -> StudyBible | None:
        if not self.folder.is_dir():
            return None
        try:
            sb = StudyBible.load(self.folder, language)
            if self.library.is_complete(self.folder):
                return sb
            if StudyBible.missing_picture_share(self.folder) < 0.02:
                self.library.mark_complete(self.folder)
                return sb
        except Exception:
            pass
        return None

    def download_and_install(
        self,
        language: str = "E",
        progress: Callable[[str, float], None] | None = None,
    ) -> StudyBible:
        existing = self.installed(language)
        if existing is not None:
            return existing

        LibraryUse.begin_writing()
        tmp_dir = Path(tempfile.mkdtemp(prefix="signalwin-nwtsty-"))
        outer_dir = tmp_dir / "outer"
        staged = self.library.staging(self.library.publications_folder)
        try:
            if progress:
                progress("Looking up Study Bible on jw.org…", 0.03)
            params = urllib.parse.urlencode(
                {
                    "output": "json",
                    "fileformat": "JWPUB",
                    "alllangs": "0",
                    "langwritten": language,
                    "pub": "nwtsty",
                }
            )
            req = urllib.request.Request(f"{PUB_MEDIA_ENDPOINT}?{params}", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            pubs = data.get("files", {}).get(language, {}).get("JWPUB", [])
            if not pubs:
                raise JWImportError("Could not find Study Bible on jw.org.")
            item = pubs[0]
            rv = ResolvedVideo(
                title="Study Bible",
                url=str(item["file"]["url"]),
                file_name="nwtsty.jwpub",
                bytes=int(item.get("filesize") or 0),
                height=0,
            )
            client = JWMediaClient()
            jwpub_path = client.download(
                rv,
                tmp_dir,
                progress=(lambda f: progress("Downloading Study Bible (~120 MB)…", 0.05 + 0.75 * f)) if progress else None,
            )
            if progress:
                progress("Unpacking Study Bible…", 0.85)
            safe_unzip(jwpub_path, outer_dir)
            contents_zip = outer_dir / "contents"
            if not contents_zip.is_file():
                raise JWImportError("That doesn’t look like a valid Study Bible publication.")
            safe_unzip(contents_zip, staged)

            # Preserve older non-.db images so existing cue lists keep their pictures
            if self.folder.is_dir():
                for old_file in self.folder.iterdir():
                    if old_file.is_file() and old_file.suffix.lower() != ".db":
                        dest = staged / old_file.name
                        if not dest.exists():
                            try:
                                shutil.copy2(old_file, dest)
                            except OSError:
                                pass

            StudyBible.load(staged, language)
            self.library.replace(self.folder, staged)
            if progress:
                progress("Ready", 1.0)
            return StudyBible.load(self.folder, language)
        except Exception:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            LibraryUse.end_writing()
