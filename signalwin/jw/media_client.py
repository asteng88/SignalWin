"""JWMediaClient — jw.org GETPUBMEDIALINKS resolver and validated downloader.

Port of JWMediaClient.swift.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..models.media_item import RemoteVideo

PUB_MEDIA_ENDPOINT = "https://b.jw-cdn.org/apis/pub-media/GETPUBMEDIALINKS"
USER_AGENT = "SignalWin/0.1 (Windows)"


class JWMediaError(RuntimeError):
    def __init__(self, kind: str, message: str) -> None:
        self.kind = kind
        super().__init__(message)

    @classmethod
    def no_video(cls) -> "JWMediaError":
        return cls("noVideo", "jw.org has no downloadable video for this.")

    @classmethod
    def not_in_language(cls) -> "JWMediaError":
        return cls("notInLanguage", "jw.org doesn’t have this in the language asked for.")

    @classmethod
    def server(cls, code: int) -> "JWMediaError":
        return cls("server", f"jw.org answered with an error ({code}).")

    @classmethod
    def incomplete(cls) -> "JWMediaError":
        return cls("incomplete", "The download ended early.")

    @classmethod
    def wrong_content(cls) -> "JWMediaError":
        return cls(
            "wrongContent",
            "What arrived isn’t the file that was asked for. A network sign-in page can do this: "
            "check the internet connection and try again.",
        )


@dataclass(frozen=True)
class ResolvedVideo:
    title: str
    url: str
    file_name: str
    bytes: int
    height: int


class JWMediaClient:
    """Resolves jw.org media links and validates downloaded bytes and magic headers."""

    @staticmethod
    def is_complete(size: int, expected: int) -> bool:
        if size <= 0:
            return False
        if expected <= 0:
            return True
        return abs(size - expected) <= (expected // 100)

    @staticmethod
    def holds(kind_ext: str, file_path: Path) -> bool:
        """Magic-byte / HTML captive-portal validator (port of JWMediaClient.holds)."""
        try:
            with file_path.open("rb") as f:
                head = f.read(64)
        except OSError:
            return False
        if len(head) < 4:
            return False
        ext = kind_ext.lower().lstrip(".")
        if ext in ("mp4", "m4v", "m4a", "mov"):
            if len(head) < 8:
                return False
            box = head[4:8]
            return box in (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip")
        if ext == "mp3":
            if head[:3] == b"ID3":
                return True
            return head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
        if ext in ("epub", "jwpub", "zip"):
            return head[:2] == b"PK"
        stripped = head.lstrip()
        return bool(stripped) and stripped[0] != ord("<")

    @staticmethod
    def display_title(raw: str | None, remote: RemoteVideo) -> str:
        if not raw or not raw.strip():
            return remote.short_name
        clean = raw.strip()
        if remote.pub == "sjjm" and remote.track is not None:
            m = re.match(r"^\s*\d+\.\s*(.+)$", clean)
            if m:
                return f"Song {remote.track} \u2013 {m.group(1).strip()}"
        return clean

    @classmethod
    def pick(
        cls,
        payload: dict[str, Any],
        language: str,
        max_height: int,
        remote: RemoteVideo,
        fmt: str,
    ) -> ResolvedVideo:
        files = payload.get("files")
        if not isinstance(files, dict) or not files:
            raise JWMediaError.no_video()
        lang_map = files.get(language)
        if lang_map is None:
            raise JWMediaError.not_in_language()
        items = lang_map.get(fmt) if isinstance(lang_map, dict) else None
        if not isinstance(items, list) or not items:
            raise JWMediaError.no_video()

        valid = [it for it in items if isinstance(it, dict) and isinstance(it.get("file"), dict) and it["file"].get("url")]
        if not valid:
            raise JWMediaError.no_video()

        under = [it for it in valid if int(it.get("frameHeight") or 0) <= max_height]
        if under:
            chosen = max(under, key=lambda it: int(it.get("frameHeight") or 0))
        else:
            chosen = min(valid, key=lambda it: int(it.get("frameHeight") or 0))

        url = str(chosen["file"]["url"])
        parsed = urllib.parse.urlparse(url)
        fname = os.path.basename(parsed.path) or f"media.{fmt.lower()}"
        return ResolvedVideo(
            title=cls.display_title(chosen.get("title"), remote),
            url=url,
            file_name=fname,
            bytes=int(chosen.get("filesize") or 0),
            height=int(chosen.get("frameHeight") or 0),
        )

    def resolve(self, remote: RemoteVideo, max_height: int = 720) -> ResolvedVideo:
        fmt = "MP4" if remote.audio_book is None else "MP3"
        params: dict[str, str] = {
            "output": "json",
            "fileformat": fmt,
            "alllangs": "0",
            "langwritten": remote.language,
        }
        if remote.audio_book is not None:
            params["pub"] = "nwt"
            params["booknum"] = str(remote.audio_book)
            if remote.track is not None:
                params["track"] = str(remote.track)
        elif remote.pub is not None:
            params["pub"] = remote.pub
            if remote.track is not None:
                params["track"] = str(remote.track)
            if remote.issue is not None:
                params["issue"] = str(remote.issue)
        elif remote.doc_id is not None:
            params["docid"] = str(remote.doc_id)

        url = f"{PUB_MEDIA_ENDPOINT}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                code = resp.getcode() or 200
                if not (200 <= code < 300):
                    raise JWMediaError.no_video() if code == 404 else JWMediaError.server(code)
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise JWMediaError.no_video() if exc.code == 404 else JWMediaError.server(exc.code) from exc

        return self.pick(payload, remote.language, max_height, remote, fmt)

    def download(
        self,
        video: ResolvedVideo,
        folder: Path,
        progress: Callable[[float], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / video.file_name
        ext = dest.suffix.lstrip(".")

        # Cache hit check
        if dest.is_file():
            try:
                sz = dest.stat().st_size
                if self.is_complete(sz, video.bytes) and self.holds(ext, dest):
                    if progress:
                        progress(1.0)
                    return dest
            except OSError:
                pass

        tmp = folder / f".incoming-{uuid.uuid4().hex}"
        req = urllib.request.Request(video.url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                code = resp.getcode() or 200
                if not (200 <= code < 300):
                    raise JWMediaError.server(code)
                expected = video.bytes
                if expected <= 0:
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        expected = int(cl)
                received = 0
                with tmp.open("wb") as out:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("Download cancelled.")
                        chunk = resp.read(65_536)
                        if not chunk:
                            break
                        out.write(chunk)
                        received += len(chunk)
                        if progress and expected > 0:
                            progress(min(0.99, received / expected))

            size = tmp.stat().st_size
            if not self.is_complete(size, video.bytes):
                raise JWMediaError.incomplete()
            if not self.holds(ext, tmp):
                raise JWMediaError.wrong_content()
            os.replace(tmp, dest)
            if progress:
                progress(1.0)
            return dest
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
