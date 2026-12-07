"""JWSongs, JWVideos, and VideoDownloadManager (ports JWSongs.swift, JWVideos.swift, VideoDownloadManager.swift)."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..core.media_library import LibraryBusyError, LibraryUse
from ..core.media_manager import MediaManager
from ..models.media_item import MediaItem, MediaType, RemoteVideo
from .media_client import PUB_MEDIA_ENDPOINT, USER_AGENT, JWMediaClient, ResolvedVideo


class JWSongs:
    MIN_SONG = 1
    MAX_SONG = 164
    _SONG_FILE_RE = re.compile(r"(?:^|[^a-z0-9])(?:sjjm_[a-z]{1,4}_0*(\d+)|song[\s_-]*0*(\d+))(?:[^0-9]|$)", re.IGNORECASE)

    @classmethod
    def song_number_from_filename(cls, file_name: str) -> int | None:
        """Extract song number (1..164) from a downloaded song filename like 'sjjm_E_063_r720P.mp4' or 'Song 63.mp4'."""
        low = file_name.lower()
        if low.startswith(".") or low.startswith("pending-") or not low.endswith((".mp4", ".m4v", ".mov", ".mp3", ".m4a")):
            return None
        m = cls._SONG_FILE_RE.search(file_name)
        if not m:
            return None
        raw = m.group(1) or m.group(2)
        if not raw:
            return None
        n = int(raw)
        return n if cls.MIN_SONG <= n <= cls.MAX_SONG else None

    @classmethod
    def downloaded_songs_map(cls, songs_folder: Path, language: str = "E") -> dict[int, Path]:
        """Scan ``songs_folder`` and return ``{song_number: file_path}`` for all valid downloaded songs."""
        out: dict[int, Path] = {}
        if not songs_folder.is_dir():
            return out
        lang_tag = f"_{language.lower()}_"
        try:
            entries = sorted(songs_folder.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return out
        for p in entries:
            if not p.is_file():
                continue
            num = cls.song_number_from_filename(p.name)
            if num is None:
                continue
            try:
                if p.stat().st_size < 1024:
                    continue
            except OSError:
                continue
            # Prefer matching language / higher resolution if multiple files exist for same song
            prev = out.get(num)
            if prev is None:
                out[num] = p
            elif lang_tag in p.name.lower() and lang_tag not in prev.name.lower():
                out[num] = p
            elif p.stat().st_size > prev.stat().st_size and (
                (lang_tag in p.name.lower()) == (lang_tag in prev.name.lower())
            ):
                out[num] = p
        return out

    @classmethod
    def downloaded_song_numbers(cls, songs_folder: Path, language: str = "E") -> set[int]:
        return set(cls.downloaded_songs_map(songs_folder, language=language).keys())

    @classmethod
    def find_local_song(cls, song_num: int, songs_folder: Path, language: str = "E") -> Path | None:
        if not (cls.MIN_SONG <= song_num <= cls.MAX_SONG):
            return None
        return cls.downloaded_songs_map(songs_folder, language=language).get(song_num)

    @classmethod
    def resolve_all(cls, language: str = "E", max_height: int = 720) -> dict[int, ResolvedVideo]:
        """Resolve downloadable MP4 metadata for all songs 1..164 in a single jw.org API request."""
        params = urllib.parse.urlencode(
            {
                "output": "json",
                "fileformat": "MP4",
                "alllangs": "0",
                "langwritten": language,
                "pub": "sjjm",
            }
        )
        url = f"{PUB_MEDIA_ENDPOINT}?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        items = data.get("files", {}).get(language, {}).get("MP4", [])
        by_track: dict[int, list[dict]] = {}
        for it in items:
            if not isinstance(it, dict):
                continue
            tr = it.get("track")
            if isinstance(tr, int) and cls.MIN_SONG <= tr <= cls.MAX_SONG:
                fobj = it.get("file")
                if isinstance(fobj, dict) and fobj.get("url"):
                    by_track.setdefault(tr, []).append(it)

        resolved: dict[int, ResolvedVideo] = {}
        for tr, candidates in by_track.items():
            under = [it for it in candidates if int(it.get("frameHeight") or 0) <= max_height]
            chosen = (
                max(under, key=lambda it: int(it.get("frameHeight") or 0))
                if under
                else min(candidates, key=lambda it: int(it.get("frameHeight") or 0))
            )
            dl_url = str(chosen["file"]["url"])
            fname = Path(urllib.parse.urlparse(dl_url).path).name or f"sjjm_{language}_{tr:03d}.mp4"
            rv = RemoteVideo(pub="sjjm", track=tr, language=language)
            resolved[tr] = ResolvedVideo(
                title=JWMediaClient.display_title(chosen.get("title"), rv),
                url=dl_url,
                file_name=fname,
                bytes=int(chosen.get("filesize") or 0),
                height=int(chosen.get("frameHeight") or 0),
            )
        return resolved

    @classmethod
    def numbers_from(cls, text: str) -> list[int]:
        tokens = re.split(r"[,;\s]+", text.strip())
        seen: set[int] = set()
        out: list[int] = []
        for tok in tokens:
            if not tok:
                continue
            if "-" in tok:
                parts = tok.split("-")
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    a, b = int(parts[0]), int(parts[1])
                    if a <= b:
                        for n in range(a, b + 1):
                            if cls.MIN_SONG <= n <= cls.MAX_SONG and n not in seen:
                                seen.add(n)
                                out.append(n)
            elif tok.isdigit():
                n = int(tok)
                if cls.MIN_SONG <= n <= cls.MAX_SONG and n not in seen:
                    seen.add(n)
                    out.append(n)
        return out

    @classmethod
    def load_titles(cls, language: str = "E") -> dict[int, str]:
        params = urllib.parse.urlencode(
            {
                "output": "json",
                "fileformat": "MP4",
                "alllangs": "0",
                "langwritten": language,
                "pub": "sjjm",
            }
        )
        url = f"{PUB_MEDIA_ENDPOINT}?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        titles: dict[int, str] = {}
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            items = data.get("files", {}).get(language, {}).get("MP4", [])
            for it in items:
                track = it.get("track")
                title = it.get("title")
                if isinstance(track, int) and cls.MIN_SONG <= track <= cls.MAX_SONG and isinstance(title, str):
                    if track not in titles:
                        titles[track] = title.strip()
        except Exception:
            pass
        return titles

    @classmethod
    def cues(
        cls,
        numbers: list[int],
        videos_folder: Path,
        language: str = "E",
        *,
        songs_folder: Path | None = None,
        song_titles: dict[int, str] | None = None,
    ) -> list[MediaItem]:
        target_dir = songs_folder or videos_folder
        existing = cls.downloaded_songs_map(target_dir, language=language) if songs_folder is not None else {}
        out: list[MediaItem] = []
        for n in numbers:
            if not (cls.MIN_SONG <= n <= cls.MAX_SONG):
                continue
            remote = RemoteVideo(pub="sjjm", track=n, language=language)
            raw_title = (song_titles or {}).get(n)
            disp_name = JWMediaClient.display_title(raw_title, remote) if raw_title else f"Song {n}"
            local = existing.get(n)
            if local is not None and local.is_file():
                out.append(
                    MediaItem(
                        name=disp_name,
                        path=local,
                        type=MediaType.VIDEO,
                        remote=None,
                        is_missing=False,
                        source="Songbook",
                    )
                )
            else:
                out.append(
                    MediaItem(
                        name=disp_name,
                        path=target_dir / f"pending-sjjm-{n}.mp4",
                        type=MediaType.VIDEO,
                        remote=remote,
                        is_missing=True,
                        source="Songbook",
                    )
                )
        return out


@dataclass(frozen=True)
class JWVideoEntry:
    id: str
    title: str
    duration: str
    thumbnail_url: str | None
    remote: RemoteVideo | None

    @property
    def has_audio_description(self) -> bool:
        return "audio description" in self.title.lower()


class JWVideos:
    _DOCID_RE = re.compile(r"^docid-(\d+)_")
    _PUB_RE = re.compile(r"^pub-([A-Za-z0-9-]+?)_(?:[A-Z]{1,3}_)?(?:(\d{6,8})_)?(\d+)_VIDEO$")

    @classmethod
    def remote_from_key(cls, key: str, language: str = "E") -> RemoteVideo | None:
        m = cls._DOCID_RE.match(key)
        if m:
            return RemoteVideo(doc_id=int(m.group(1)), language=language)
        m2 = cls._PUB_RE.match(key)
        if m2:
            pub = m2.group(1)
            issue = int(m2.group(2)) if m2.group(2) else None
            track = int(m2.group(3))
            return RemoteVideo(pub=pub, track=track, issue=issue, language=language)
        return None

    @classmethod
    def latest(cls, language: str = "E") -> list[JWVideoEntry]:
        url = f"https://b.jw-cdn.org/apis/mediator/v1/categories/{language}/LatestVideos?detailed=1&clientType=www"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        media_list = data.get("category", {}).get("media", [])
        out: list[JWVideoEntry] = []
        for item in media_list:
            key = str(item.get("naturalKey") or "")
            if not key:
                continue
            images = item.get("images") or {}
            thumb = (images.get("lss") or {}).get("lg") or (images.get("wss") or {}).get("lg")
            out.append(
                JWVideoEntry(
                    id=key,
                    title=str(item.get("title") or key),
                    duration=str(item.get("durationFormattedHHMM") or ""),
                    thumbnail_url=thumb,
                    remote=cls.remote_from_key(key, language),
                )
            )
        return out

    @classmethod
    def search(cls, query: str, language: str = "E", limit: int = 30) -> list[JWVideoEntry]:
        q = query.strip()
        if not q:
            return cls.latest(language)
        tok_req = urllib.request.Request("https://b.jw-cdn.org/tokens/jworg.jwt", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(tok_req, timeout=15) as resp:
            token = resp.read().decode("utf-8").strip()

        params = urllib.parse.urlencode({"q": q, "limit": str(limit)})
        url = f"https://b.jw-cdn.org/apis/search/results/{language}/videos?{params}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        out: list[JWVideoEntry] = []
        for res in data.get("results") or []:
            lank = str(res.get("lank") or "")
            if not lank:
                continue
            raw_title = str(res.get("title") or lank)
            clean_title = re.sub(r"<[^>]+>", "", raw_title).strip()
            img_obj = res.get("image") or {}
            out.append(
                JWVideoEntry(
                    id=lank,
                    title=clean_title,
                    duration=str(res.get("duration") or ""),
                    thumbnail_url=img_obj.get("url"),
                    remote=cls.remote_from_key(lank, language),
                )
            )
        return out

    @staticmethod
    def find_local_video(remote: RemoteVideo, videos_folder: Path) -> Path | None:
        """Locate an already-downloaded video in ``videos_folder`` matching ``remote.doc_id`` or ``pub/track``."""
        if not videos_folder.is_dir():
            return None
        try:
            entries = sorted(videos_folder.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return None

        lang_tag = f"_{remote.language.lower()}_"
        pub_pat = (
            re.compile(rf"^{re.escape(remote.pub.lower())}_[a-z]+_(?:.*_)?0*{remote.track}(?:_|\.)")
            if (remote.pub and remote.track is not None)
            else None
        )
        candidates: list[Path] = []
        for p in entries:
            if not p.is_file():
                continue
            low = p.name.lower()
            if low.startswith(".") or low.startswith("pending-") or not low.endswith((".mp4", ".m4v", ".mov")):
                continue
            try:
                if p.stat().st_size < 1024:
                    continue
            except OSError:
                continue
            if remote.doc_id is not None and low.startswith(f"{remote.doc_id}_"):
                candidates.append(p)
            elif pub_pat is not None and pub_pat.search(low):
                candidates.append(p)

        if not candidates:
            return None
        candidates.sort(key=lambda p: (lang_tag in p.name.lower(), p.stat().st_size), reverse=True)
        return candidates[0]

    @staticmethod
    def cue(video: JWVideoEntry, videos_folder: Path) -> MediaItem | None:
        if video.remote is None:
            return None
        r = video.remote
        tag = f"pending-{r.pub or 'doc'}-{r.track or r.doc_id or 0}.mp4"
        return MediaItem(
            name=video.title,
            path=videos_folder / tag,
            type=MediaType.VIDEO,
            remote=r,
            is_missing=True,
            source="jw.org",
        )


class VideoDownloadManager:
    """Sequential background downloader for pending remote jw.org cues (port of VideoDownloadManager.swift)."""

    def __init__(self, media: MediaManager) -> None:
        self.media = media
        self.is_running: bool = False
        self.status: str = ""
        self.overall: float = 0.0
        self.current_cue_id: str | None = None
        self.current_progress: float = 0.0
        self.failures: list[str] = []
        self.on_change: list[Callable[[], None]] = []
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_prog_notify: float = 0.0

    def start(self, max_height: int | None = None) -> None:
        if self.is_running:
            return
        mh = max_height or self.media.settings.get_int("video.maxHeight", 720)
        try:
            LibraryUse.begin_writing()
        except LibraryBusyError as exc:
            self.status = str(exc)
            self._notify()
            return

        self.is_running = True
        self.overall = 0.0
        self.failures = []
        self.status = "Preparing downloads…"
        self._cancel.clear()
        self._notify()

        def _worker() -> None:
            tried: set[str] = set()
            total_done = 0
            cancelled = False
            client = JWMediaClient()
            videos_folder = self.media.library.videos_folder
            songs_folder = self.media.library.songs_folder
            try:
                while True:
                    queue = [
                        c for c in list(self.media.media_items) if c.needs_download and c.id not in tried
                    ]
                    if not queue:
                        break
                    for idx, cue in enumerate(queue):
                        if self._cancel.is_set():
                            cancelled = True
                            break
                        tried.add(cue.id)
                        remote = cue.remote
                        if remote is None:
                            continue
                        try:
                            self.current_cue_id = cue.id
                            self.current_progress = 0.0
                            is_song = remote.pub == "sjjm" and remote.track is not None
                            dest_folder = songs_folder if is_song else videos_folder

                            # Instant cache hit if song already exists in Songs folder or video exists in Videos folder
                            if is_song and remote.track is not None:
                                cached_song = JWSongs.find_local_song(remote.track, songs_folder, remote.language)
                                if cached_song is not None and cached_song.is_file():
                                    cue.path = cached_song
                                    cue.is_missing = False
                                    self.current_progress = 1.0
                                    total_done += 1
                                    self.media._mark_edited()
                                    self.media._notify()
                                    continue
                            elif remote.audio_book is None:
                                cached_vid = JWVideos.find_local_video(remote, videos_folder)
                                if cached_vid is not None and cached_vid.is_file():
                                    cue.path = cached_vid
                                    cue.is_missing = False
                                    self.current_progress = 1.0
                                    total_done += 1
                                    self.media._mark_edited()
                                    self.media._notify()
                                    continue

                            self.status = f"Looking up {cue.name} ({idx + 1} of {len(queue)})…"
                            self._notify()
                            video = client.resolve(remote, max_height=mh)
                            self.status = f"Downloading {video.title} ({idx + 1} of {len(queue)})…"
                            self._notify()

                            def _prog(f: float, i: int = idx, n: int = len(queue)) -> None:
                                self.current_progress = max(0.0, min(1.0, float(f)))
                                self.overall = (i + self.current_progress) / max(1, n)
                                now = time.monotonic()
                                if f >= 0.99 or (now - self._last_prog_notify) >= 0.10:
                                    self._last_prog_notify = now
                                    self._notify()

                            file_path = client.download(video, dest_folder, progress=_prog, cancel_event=self._cancel)
                            cue.path = file_path
                            if remote.audio_book is None:
                                cue.name = video.title
                            cue.is_missing = False
                            self.current_progress = 1.0
                            total_done += 1
                            self.media._mark_edited()
                            self.media._notify()
                        except InterruptedError:
                            cancelled = True
                            break
                        except Exception as exc:
                            self.failures.append(f"{cue.name}: {exc}")
                        finally:
                            self.current_cue_id = None
                            self.current_progress = 0.0
                    if cancelled:
                        break
            finally:
                LibraryUse.end_writing()
                self.media.refresh_missing()
                self.media.auto_skip_pending()
                self.is_running = False
                self.current_cue_id = None
                self.current_progress = 0.0
                if cancelled:
                    self.status = "Download stopped."
                elif self.failures:
                    self.status = (
                        f"{len(self.failures)} of {total_done + len(self.failures)} couldn’t be downloaded: "
                        + " ".join(self.failures)
                    )
                elif total_done > 0:
                    noun = "video" if total_done == 1 else "videos"
                    self.status = f"Downloaded {total_done} {noun}."
                else:
                    self.status = ""
                self._notify()

        self._thread = threading.Thread(target=_worker, name="signalwin-dl", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass


class SongbookDownloadManager:
    """Resumable background downloader for all 164 JW songs into ``MediaLibrary.songs_folder``."""

    def __init__(self, media: MediaManager) -> None:
        self.media = media
        self.is_running: bool = False
        self.status: str = ""
        self.overall: float = 0.0
        self.done_count: int = 0
        self.total_count: int = JWSongs.MAX_SONG
        self.current_song: int | None = None
        self.current_title: str = ""
        self.failures: list[str] = []
        self.on_change: list[Callable[[], None]] = []
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_prog_notify: float = 0.0

    def start(self, *, language: str = "E", max_height: int | None = None) -> None:
        if self.is_running:
            return
        mh = max_height or self.media.settings.get_int("video.maxHeight", 720)
        try:
            LibraryUse.begin_writing()
        except LibraryBusyError as exc:
            self.status = str(exc)
            self._notify()
            return

        self.is_running = True
        self.overall = 0.0
        self.done_count = 0
        self.total_count = JWSongs.MAX_SONG
        self.current_song = None
        self.current_title = ""
        self.failures = []
        self.status = "Loading song catalog from jw.org…"
        self._cancel.clear()
        self._notify()

        def _worker() -> None:
            cancelled = False
            newly_downloaded = 0
            client = JWMediaClient()
            songs_folder = self.media.library.songs_folder
            try:
                catalog = JWSongs.resolve_all(language=language, max_height=mh)
                all_nums = sorted(catalog.keys())
                self.total_count = len(all_nums) or JWSongs.MAX_SONG
                existing = JWSongs.downloaded_song_numbers(songs_folder, language=language)
                self.done_count = sum(1 for n in all_nums if n in existing)
                missing = [n for n in all_nums if n not in existing]
                self.overall = self.done_count / max(1, self.total_count)

                if not missing:
                    self.status = f"All {self.total_count} songs are already in the Songs folder."
                    self._notify()
                    return

                self._notify()
                for n in missing:
                    if self._cancel.is_set():
                        cancelled = True
                        break
                    video = catalog[n]
                    self.current_song = n
                    self.current_title = video.title
                    self.status = f"Downloading {video.title} ({self.done_count + 1} of {self.total_count})…"
                    self._notify()

                    def _prog(f: float, done_base: int = self.done_count, tot: int = self.total_count) -> None:
                        self.overall = (done_base + max(0.0, min(1.0, f))) / max(1, tot)
                        now = time.monotonic()
                        if f >= 0.99 or (now - self._last_prog_notify) >= 0.12:
                            self._last_prog_notify = now
                            self._notify()

                    try:
                        client.download(video, songs_folder, progress=_prog, cancel_event=self._cancel)
                        self.done_count += 1
                        newly_downloaded += 1
                        self.overall = self.done_count / max(1, self.total_count)
                        # If any cue currently in the list was waiting for this song, mark it ready immediately!
                        saved_path = JWSongs.find_local_song(n, songs_folder, language)
                        if saved_path is not None:
                            changed_any = False
                            for cue in list(self.media.media_items):
                                if cue.needs_download and cue.remote and cue.remote.pub == "sjjm" and cue.remote.track == n:
                                    cue.path = saved_path
                                    cue.is_missing = False
                                    changed_any = True
                            if changed_any:
                                self.media._mark_edited()
                                self.media._notify()
                        self._notify()
                    except InterruptedError:
                        cancelled = True
                        break
                    except Exception as exc:
                        self.failures.append(f"Song {n}: {exc}")
                        self._notify()
            except Exception as exc:
                self.failures.append(str(exc))
            finally:
                LibraryUse.end_writing()
                self.is_running = False
                self.current_song = None
                self.current_title = ""
                if cancelled:
                    self.status = f"Stopped ({self.done_count} of {self.total_count} songs saved in Songs folder)."
                elif self.failures:
                    self.status = (
                        f"Downloaded {newly_downloaded} songs ({len(self.failures)} failed; "
                        f"{self.done_count}/{self.total_count} saved)."
                    )
                else:
                    self.status = f"All {self.done_count} songs saved in the Songs folder."
                self._notify()

        self._thread = threading.Thread(target=_worker, name="signalwin-dl-all-songs", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass
