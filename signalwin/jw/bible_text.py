"""BibleText & BibleTextStore — NWT EPUB downloader, installer, and XHTML verse parser.

Port of BibleText.swift.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from ..core.media_library import LibraryUse, MediaLibrary
from .bible_audio import BIBLE_BOOKS
from .media_client import PUB_MEDIA_ENDPOINT, USER_AGENT, JWMediaClient, ResolvedVideo
from .models import JWImportError, safe_unzip


class BibleText:
    """Loaded New World Translation EPUB chapter index and verse parser."""

    _NAV_RE = re.compile(r"bibleversenav(\d+)_(\d+)")

    def __init__(self, folder: Path, chapters: dict[int, dict[int, Path]]) -> None:
        self.folder = folder
        self.chapters = chapters

    @property
    def has_every_chapter(self) -> bool:
        for book in BIBLE_BOOKS:
            ch_map = self.chapters.get(book.id)
            if not ch_map or len(ch_map) < book.chapters:
                return False
        return True

    @classmethod
    def load(cls, folder: Path) -> "BibleText":
        oebps = folder / "OEBPS"
        if not oebps.is_dir():
            raise JWImportError("Not a valid Bible EPUB folder.")
        chapters: dict[int, dict[int, Path]] = {}
        for xhtml in oebps.glob("*.xhtml"):
            if "-extracted" in xhtml.name:
                continue
            try:
                head = xhtml.read_bytes()[:400_000].decode("utf-8", errors="ignore")
            except OSError:
                continue
            m = cls._NAV_RE.search(head)
            if not m:
                continue
            book, chap = int(m.group(1)), int(m.group(2))
            if not re.search(rf'id="chapter{chap}_verse\d+"', head):
                continue
            chapters.setdefault(book, {})[chap] = xhtml
        if not chapters:
            raise JWImportError("That doesn’t look like a Bible publication.")
        return cls(folder=folder, chapters=chapters)

    def verses(self, book: int, chapter: int) -> list[tuple[int, str]]:
        path = self.chapters.get(book, {}).get(chapter)
        if path is None or not path.is_file():
            return []
        raw = path.read_text(encoding="utf-8", errors="ignore")
        return self.parse(raw, chapter)

    @staticmethod
    def parse(raw_html: str, chapter: int) -> list[tuple[int, str]]:
        body_idx = raw_html.find("<body")
        s = raw_html[body_idx:] if body_idx >= 0 else raw_html
        fn_idx = s.find('<div class="groupFootnote"')
        if fn_idx >= 0:
            s = s[:fn_idx]

        s = re.sub(r'<p class="w_navigation[^>]*>.*?</p>', "", s, flags=re.DOTALL)
        s = re.sub(r'<a epub:type="noteref"[^>]*>.*?</a>', "", s, flags=re.DOTALL)
        s = re.sub(r'<span id="chapter\d+_verse(\d+)"></span>', "\x01\\1\x02", s)
        s = re.sub(r"<strong><sup>\d+</sup></strong>", "", s)
        s = re.sub(r'<span class="w_ch"><strong>\d+</strong>\s*</span>', "", s)
        s = s.replace("</p>", "\n")
        s = re.sub(r"<[^>]+>", "", s)
        s = html.unescape(s)

        parts = s.split("\x01")[1:]
        out: list[tuple[int, str]] = []
        for seg in parts:
            if "\x02" not in seg:
                continue
            num_s, body = seg.split("\x02", 1)
            if not num_s.isdigit():
                continue
            clean = re.sub(r"\s+", " ", body).strip()
            if clean:
                out.append((int(num_s), clean))
        return out


class BibleTextStore:
    """Downloads, validates, and caches the NWT Bible EPUB in Publications/nwt-epub/."""

    def __init__(self, library: MediaLibrary) -> None:
        self.library = library

    @property
    def folder(self) -> Path:
        return self.library.publications_folder / "nwt-epub"

    def installed(self) -> BibleText | None:
        if not self.folder.is_dir():
            return None
        try:
            bt = BibleText.load(self.folder)
            if self.library.is_complete(self.folder):
                return bt
            if bt.has_every_chapter:
                self.library.mark_complete(self.folder)
                return bt
        except Exception:
            pass
        return None

    def download_and_install(
        self,
        language: str = "E",
        progress: Callable[[str, float], None] | None = None,
    ) -> BibleText:
        existing = self.installed()
        if existing is not None:
            return existing

        LibraryUse.begin_writing()
        tmp_dir = Path(tempfile.mkdtemp(prefix="signalwin-nwt-"))
        staged = self.library.staging(self.library.publications_folder)
        try:
            if progress:
                progress("Looking up Bible text on jw.org…", 0.05)
            params = urllib.parse.urlencode(
                {
                    "output": "json",
                    "fileformat": "EPUB",
                    "alllangs": "0",
                    "langwritten": language,
                    "pub": "nwt",
                }
            )
            req = urllib.request.Request(f"{PUB_MEDIA_ENDPOINT}?{params}", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            epubs = data.get("files", {}).get(language, {}).get("EPUB", [])
            if not epubs:
                raise JWImportError("Could not find NWT Bible EPUB on jw.org.")
            item = epubs[0]
            url = str(item["file"]["url"])
            filesize = int(item.get("filesize") or 0)
            rv = ResolvedVideo(title="NWT Bible", url=url, file_name="nwt.epub", bytes=filesize, height=0)

            client = JWMediaClient()
            epub_path = client.download(
                rv,
                tmp_dir,
                progress=(lambda f: progress("Downloading Bible text…", 0.1 + 0.7 * f)) if progress else None,
            )
            if progress:
                progress("Unpacking Bible text…", 0.85)
            safe_unzip(epub_path, staged)
            bt = BibleText.load(staged)
            if not bt.has_every_chapter:
                raise JWImportError("The Bible didn’t arrive whole. Try again.")
            self.library.replace(self.folder, staged)
            if progress:
                progress("Ready", 1.0)
            return BibleText.load(self.folder)
        except Exception:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            LibraryUse.end_writing()
