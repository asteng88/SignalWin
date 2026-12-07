"""JW models, JWNotice, safe ZIP extraction, and bounded read-only SQLite reader.

Ports: JWPublication.swift, JWNotice.swift, SQLiteReader.swift.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from ..models.media_item import RemoteVideo


class JWNotice:
    TEXT = (
        "SignalWin is not an official app and is not affiliated with, or endorsed by, "
        "Watch Tower Bible and Tract Society of Pennsylvania, Jehovah’s Witnesses or jw.org. "
        "JW Mode downloads files from jw.org to this PC when you ask it to. They are for your "
        "personal, non-commercial use under jw.org’s Terms of Use. Please don’t post them online "
        "or sell them."
    )
    TERMS_URL = "https://www.jw.org/en/terms-of-use/"
    PACK_REMINDER = (
        "It contains media from jw.org, for personal use only: please don’t post it online or sell it."
    )

    @staticmethod
    def needs_confirmation(turning_on: bool, seen: bool) -> bool:
        return bool(turning_on and not seen)


class ImageRole(str, Enum):
    CONTENT = "content"
    THUMBNAIL = "thumbnail"
    COVER = "cover"


@dataclass
class JWItem:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    image_path: Path | None = None
    image_role: ImageRole = ImageRole.CONTENT
    remote_video: RemoteVideo | None = None
    caption: str | None = None

    @property
    def is_video(self) -> bool:
        return self.remote_video is not None

    @property
    def is_decorative(self) -> bool:
        return not self.is_video and self.image_role in (ImageRole.THUMBNAIL, ImageRole.COVER)


@dataclass
class JWArticle:
    id: int
    title: str
    items: list[JWItem] = field(default_factory=list)

    @property
    def picture_count(self) -> int:
        return sum(1 for i in self.items if not i.is_video and i.image_role is ImageRole.CONTENT)

    @property
    def decorative_count(self) -> int:
        return sum(1 for i in self.items if i.is_decorative)

    @property
    def video_count(self) -> int:
        return sum(1 for i in self.items if i.is_video)


@dataclass
class JWPublication:
    title: str
    symbol: str
    language: str
    folder: Path
    articles: list[JWArticle] = field(default_factory=list)
    skipped_count: int = 0


@dataclass
class JWImportOptions:
    article_ids: set[int] = field(default_factory=set)
    include_decorative_images: bool = False
    include_videos: bool = True
    excluded_item_ids: set[str] = field(default_factory=set)


class JWImportError(RuntimeError):
    pass


def safe_name(raw: str, fallback: str = "publication") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", raw).strip(" .")
    return cleaned or fallback


def safe_unzip(archive: Path, destination: Path, max_bytes: int = 16 << 30) -> None:
    """Safely extract ZIP rejecting path traversal, absolute entries, and zip bombs."""
    destination.mkdir(parents=True, exist_ok=True)
    base = destination.resolve()
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            total = 0
            for info in zf.infolist():
                name = info.filename
                if name.startswith("/") or name.startswith("\\") or ".." in Path(name).parts:
                    raise JWImportError(f"Unsafe path in archive: {name}")
                if ":" in name.split("/")[0].split("\\")[0]:
                    raise JWImportError(f"Unsafe drive path in archive: {name}")
                total += info.file_size
                if total > max_bytes:
                    raise JWImportError("Archive exceeds maximum safe uncompressed size.")
            zf.extractall(destination)
            # Post-check resolved paths stay inside destination
            for p in destination.rglob("*"):
                resolved = p.resolve()
                if resolved != base and base not in resolved.parents:
                    shutil.rmtree(destination, ignore_errors=True)
                    raise JWImportError("Archive contains a link escaping destination.")
    except zipfile.BadZipFile as exc:
        raise JWImportError("That doesn’t look like a valid archive.") from exc


class SQLiteReader:
    """Read-only SQLite wrapper with row, byte, and deadline limits (port of SQLiteReader.swift)."""

    MAX_ROWS = 200_000
    MAX_BYTES = 64 << 20
    MAX_SECONDS = 20.0

    def __init__(self, db_path: Path) -> None:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        self._conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SQLiteReader":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        deadline = time.monotonic() + self.MAX_SECONDS

        def _progress() -> int:
            return 1 if time.monotonic() > deadline else 0

        self._conn.set_progress_handler(_progress, 20_000)
        try:
            cur = self._conn.execute(sql, params)
            rows: list[dict[str, Any]] = []
            acc_bytes = 0
            for row in cur:
                if len(rows) >= self.MAX_ROWS:
                    raise JWImportError("Database query exceeded maximum row limit.")
                d = dict(row)
                for v in d.values():
                    if isinstance(v, (str, bytes)):
                        acc_bytes += len(v) + 16
                    else:
                        acc_bytes += 16
                if acc_bytes > self.MAX_BYTES:
                    raise JWImportError("Database query exceeded memory limit.")
                rows.append(d)
            return rows
        except sqlite3.OperationalError as exc:
            raise JWImportError(f"Could not read database: {exc}") from exc
        finally:
            self._conn.set_progress_handler(None, 0)
