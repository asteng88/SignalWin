"""JWMeetingsFetcher — automatic weekly jw.org media loader & cue builder for Midweek and Weekend meetings.

Fetches the authoritative weekly schedule from wol.jw.org and downloads/caches the official
Meeting Workbook (``mwb``) and Watchtower Study Edition (``w``) ``.jwpub`` packages via
``GETPUBMEDIALINKS``, extracting all pictures, remote video references, and song numbers in
exact meeting order.
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
import tempfile
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from ..core.media_library import LibraryUse, MediaLibrary
from ..models.media_item import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    MediaItem,
    MediaType,
    RemoteVideo,
)
from .importers import JWPubImporter, _clean_caption, _shorten
from .media_client import PUB_MEDIA_ENDPOINT, USER_AGENT, JWMediaClient
from .models import ImageRole, SQLiteReader, safe_name, safe_unzip
from .songs_and_videos import JWSongs, JWVideos

WOL_DAILY_ENDPOINT = "https://wol.jw.org/wol/dt/r1/lp-e/{year}/{month}/{day}"

_MONTH_NUM: dict[str, int] = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

_SONG_TITLES_LOCK = threading.Lock()
_SONG_TITLES_CACHE: dict[str, dict[int, str]] = {}

_GB_UPDATES_LOCK = threading.Lock()
_GB_UPDATES_CACHE: dict[tuple[str, int], list["GoverningBodyUpdate"]] = {}

STUDIO_NEWS_REPORTS_URL = (
    "https://b.jw-cdn.org/apis/mediator/v1/categories/{language}/StudioNewsReports?detailed=1&clientType=www"
)


@dataclass(frozen=True)
class GoverningBodyUpdate:
    doc_id: int
    title: str
    duration: str
    year: int
    published: str
    remote: RemoteVideo


def parse_governing_body_updates(
    payload: dict[str, Any],
    *,
    language: str = "E",
    target_year: int | None = None,
) -> list[GoverningBodyUpdate]:
    """Parse mediator StudioNewsReports JSON into newest-first Governing Body Updates for ``target_year``.

    If ``target_year`` has no updates published yet (e.g. early January), falls back to the
    most recent year that has updates so the dropdown always shows the latest updates.
    """
    media_list = payload.get("category", {}).get("media", [])
    if not isinstance(media_list, list):
        return []

    all_updates: list[GoverningBodyUpdate] = []
    seen_ids: set[int] = set()
    for item in media_list:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        low = title.lower()
        if "governing body update" not in low or "audio description" in low:
            continue
        key = str(item.get("naturalKey") or "")
        m_doc = re.match(r"^docid-(\d+)_", key)
        if not m_doc:
            continue
        doc_id = int(m_doc.group(1))
        if doc_id in seen_ids:
            continue
        seen_ids.add(doc_id)

        pub_str = str(item.get("firstPublished") or "")
        yr = 0
        m_yr = re.search(r"\b(20\d{2})\b", title)
        if m_yr:
            yr = int(m_yr.group(1))
        elif len(pub_str) >= 4 and pub_str[:4].isdigit():
            yr = int(pub_str[:4])

        dur = str(item.get("durationFormattedHHMM") or "").strip()
        all_updates.append(
            GoverningBodyUpdate(
                doc_id=doc_id,
                title=title,
                duration=dur,
                year=yr,
                published=pub_str[:10],
                remote=RemoteVideo(doc_id=doc_id, language=language),
            )
        )

    if not all_updates:
        return []

    # Sort newest first by published date, then update number / doc_id
    def _sort_key(u: GoverningBodyUpdate) -> tuple[int, str, int]:
        m_num = re.search(r"#\s*(\d+)", u.title)
        num = int(m_num.group(1)) if m_num else 0
        return (u.year, u.published, num)

    all_updates.sort(key=_sort_key, reverse=True)

    want_year = target_year or datetime.date.today().year
    cur_year = [u for u in all_updates if u.year == want_year]
    if cur_year:
        return cur_year

    # Early-year fallback: latest available year
    latest_yr = all_updates[0].year
    return [u for u in all_updates if u.year == latest_yr]


def fetch_governing_body_updates(
    *,
    language: str = "E",
    target_year: int | None = None,
    force_refresh: bool = False,
) -> list[GoverningBodyUpdate]:
    """Fetch and cache the current year's Governing Body Update videos from jw.org (newest first)."""
    want_year = target_year or datetime.date.today().year
    cache_key = (language, want_year)
    if not force_refresh:
        with _GB_UPDATES_LOCK:
            cached = _GB_UPDATES_CACHE.get(cache_key)
            if cached:
                return list(cached)

    url = STUDIO_NEWS_REPORTS_URL.format(language=language)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    updates = parse_governing_body_updates(payload, language=language, target_year=want_year)
    if updates:
        with _GB_UPDATES_LOCK:
            _GB_UPDATES_CACHE[cache_key] = list(updates)
    return updates


def find_local_video_for_remote(remote: RemoteVideo, videos_folder: Path) -> Path | None:
    """Locate an already-downloaded video in ``videos_folder`` matching ``remote.doc_id`` or ``pub/track``."""
    return JWVideos.find_local_video(remote, videos_folder)


class MeetingKind(str, Enum):
    MIDWEEK = "midweek"
    WEEKEND = "weekend"

    @property
    def title(self) -> str:
        if self is MeetingKind.MIDWEEK:
            return "Our Christian Life & Ministry"
        return "Weekend Meeting"


@dataclass
class MeetingMediaItem:
    title: str
    section: str
    kind: str  # "song" | "video" | "image" | "local"
    image_path: Path | None = None
    remote_video: RemoteVideo | None = None
    song_number: int | None = None
    local_path: Path | None = None
    included: bool = True


@dataclass
class SpeakerMediaEntry:
    """An imported Public Talk speaker media item (local file or item from a .jwlplaylist)."""

    title: str
    path: Path
    kind: str  # "image" | "video" | "audio" | "remote"
    remote_video: RemoteVideo | None = None
    start_seconds: float = 0.0
    playlist_name: str = ""

    @classmethod
    def from_path(cls, path: Path) -> "SpeakerMediaEntry":
        ext = path.suffix.lower()
        if ext in AUDIO_EXTENSIONS:
            kind = "audio"
        elif ext in IMAGE_EXTENSIONS:
            kind = "image"
        else:
            kind = "video"
        return cls(title=path.name, path=path, kind=kind)

    @classmethod
    def from_playlist_cue(cls, cue: MediaItem, playlist_name: str) -> "SpeakerMediaEntry":
        if cue.remote is not None:
            kind = "remote"
        elif cue.path.suffix.lower() in AUDIO_EXTENSIONS:
            kind = "audio"
        elif cue.type is MediaType.IMAGE:
            kind = "image"
        else:
            kind = "video"
        return cls(
            title=cue.name or cue.path.name,
            path=cue.path,
            kind=kind,
            remote_video=cue.remote,
            start_seconds=float(cue.start_seconds or 0.0),
            playlist_name=playlist_name,
        )

    def dedupe_key(self) -> str:
        if self.remote_video is not None:
            r = self.remote_video
            return f"remote:{r.pub}:{r.track}:{r.issue}:{r.doc_id}:{r.language}:{self.start_seconds:.2f}"
        return f"file:{str(self.path).lower()}:{self.start_seconds:.2f}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "path": str(self.path),
            "kind": self.kind,
            "remote_video": self.remote_video.to_dict() if self.remote_video is not None else None,
            "start_seconds": self.start_seconds,
            "playlist_name": self.playlist_name,
        }

    @classmethod
    def from_saved(cls, raw: Any) -> "SpeakerMediaEntry | None":
        if isinstance(raw, str) and raw.strip():
            p = Path(raw)
            return cls.from_path(p) if p.is_file() else None
        if not isinstance(raw, dict):
            return None
        path_str = str(raw.get("path") or "").strip()
        if not path_str:
            return None
        p = Path(path_str)
        rv_raw = raw.get("remote_video")
        rv = RemoteVideo.from_dict(rv_raw) if isinstance(rv_raw, dict) else None
        if rv is None and not p.is_file():
            return None
        kind = str(raw.get("kind") or ("remote" if rv is not None else "video"))
        return cls(
            title=str(raw.get("title") or p.name),
            path=p,
            kind=kind,
            remote_video=rv,
            start_seconds=float(raw.get("start_seconds") or 0.0),
            playlist_name=str(raw.get("playlist_name") or ""),
        )


@dataclass(frozen=True)
class BibleStudyTarget:
    """Resolved Congregation Bible Study publication portion for a Midweek meeting."""

    pub_symbol: str
    pub_title: str
    meps_doc_id: int
    title: str
    para_start: int | None = None
    para_end: int | None = None
    video_titles: dict[tuple[str, int], str] = field(default_factory=dict)
    video_issues: dict[tuple[str, int], int] = field(default_factory=dict)


@dataclass
class MidweekMeeting:
    week_start: datetime.date
    week_label: str
    issue: str = ""
    title: str = "Our Christian Life and Ministry"
    bible_study_label: str = ""
    items: list[MeetingMediaItem] = field(default_factory=list)
    error: str | None = None


@dataclass
class WeekendMeeting:
    week_start: datetime.date
    week_label: str
    issue: str = ""
    article_title: str = ""
    watchtower_items: list[MeetingMediaItem] = field(default_factory=list)
    error: str | None = None


@dataclass
class WeeklyMeetingsBundle:
    week_start: datetime.date
    week_label: str
    midweek: MidweekMeeting
    weekend: WeekendMeeting
    song_titles: dict[int, str] = field(default_factory=dict)


def monday_of_week(d: datetime.date | None = None) -> datetime.date:
    """Return the Monday of the week containing ``d`` (default: today)."""
    ref = d or datetime.date.today()
    return ref - datetime.timedelta(days=ref.weekday())


def format_week_label(week_start: datetime.date) -> str:
    """Format a Monday–Sunday week range like 'Nov 30 – Dec 6, 2026'."""
    end = week_start + datetime.timedelta(days=6)
    if week_start.year != end.year:
        return f"{week_start.strftime('%b')} {week_start.day}, {week_start.year} – {end.strftime('%b')} {end.day}, {end.year}"
    if week_start.month != end.month:
        return f"{week_start.strftime('%b')} {week_start.day} – {end.strftime('%b')} {end.day}, {end.year}"
    return f"{week_start.strftime('%b')} {week_start.day}–{end.day}, {end.year}"


def parse_wol_issue(publication_title: str) -> str | None:
    """Parse 'Life and Ministry Meeting Workbook—2026 | November' -> '202611'."""
    if not publication_title:
        return None
    m_year = re.search(r"(20\d{2})", publication_title)
    if not m_year:
        return None
    year = int(m_year.group(1))
    low = publication_title.lower()
    # Find the month name appearing after '|' if present, else anywhere
    tail = low.split("|", 1)[1] if "|" in low else low
    for name, num in _MONTH_NUM.items():
        if name in tail:
            return f"{year:04d}{num:02d}"
    return None


def fallback_mwb_issue(week_start: datetime.date) -> str:
    """Meeting Workbook issues are published bi-monthly on odd months (01, 03, 05, 07, 09, 11)."""
    odd_month = ((week_start.month - 1) // 2) * 2 + 1
    return f"{week_start.year:04d}{odd_month:02d}"


def fallback_watchtower_issues(week_start: datetime.date) -> list[str]:
    """Watchtower Study articles are typically studied ~2 months after cover issue."""
    out: list[str] = []
    for delta in (2, 3, 1):
        y = week_start.year
        m = week_start.month - delta
        while m <= 0:
            m += 12
            y -= 1
        out.append(f"{y:04d}{m:02d}")
    return out


def cached_song_titles(language: str = "E") -> dict[int, str]:
    """Load and cache songbook titles (1..164) from jw.org."""
    with _SONG_TITLES_LOCK:
        cached = _SONG_TITLES_CACHE.get(language)
        if cached:
            return dict(cached)
    titles = JWSongs.load_titles(language=language)
    if titles:
        with _SONG_TITLES_LOCK:
            _SONG_TITLES_CACHE[language] = dict(titles)
    return titles


def format_song_label(song_num: int, song_titles: dict[int, str] | None = None) -> str:
    """Format 'Song 65 – Move Ahead!' or 'Song 65' when title is unavailable."""
    raw = (song_titles or {}).get(song_num, "").strip()
    if raw:
        m = re.match(r"^\s*\d+\.\s*(.+)$", raw)
        clean = m.group(1).strip() if m else raw
        return f"Song {song_num} \u2013 {clean}"
    return f"Song {song_num}"


def _extract_wol_video_titles(html: str) -> list[str]:
    """Extract '[ Play the VIDEO ... ]' titles from WOL HTML in order."""
    if not html:
        return []
    txt = re.sub(r"<[^>]+>", " ", html)
    txt = re.sub(r"\s+", " ", txt)
    found = re.findall(r"Play the VIDEO\s+([^.\]\n]+)", txt, flags=re.IGNORECASE)
    return [f.strip(" .") for f in found if f.strip()]


def _extract_wol_webpubvid_hints(html: str) -> tuple[dict[tuple[str, int], str], dict[tuple[str, int], int]]:
    """Extract ``{(pub, track): title}`` and ``{(pub, track): issue}`` from ``data-video="webpubvid://..."`` links."""
    titles: dict[tuple[str, int], str] = {}
    issues: dict[tuple[str, int], int] = {}
    if not html:
        return (titles, issues)
    for m in re.finditer(r'data-video=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html, re.I | re.S):
        raw_uri = m.group(1).replace("&amp;", "&")
        parsed = urllib.parse.urlparse(raw_uri)
        qs = urllib.parse.parse_qs(parsed.query)
        pub = (qs.get("pub") or [""])[0].strip().lower()
        tr_s = (qs.get("track") or [""])[0].strip()
        iss_s = (qs.get("issue") or [""])[0].strip()
        if not pub or not tr_s.isdigit():
            continue
        key = (pub, int(tr_s))
        if iss_s.isdigit() and int(iss_s) > 0:
            issues[key] = int(iss_s)
        txt = re.sub(r"<[^>]+>", "", m.group(2))
        txt = re.sub(r"\s+", " ", txt).strip()
        if txt and txt.lower() not in ("play the video", "play video", "video"):
            titles[key] = txt
    return (titles, issues)


def _parse_wol_hash_range(url: str) -> tuple[int | None, int | None]:
    """Parse WOL paragraph range fragment ``#h=20:0-30:0`` -> ``(20, 30)``."""
    m = re.search(r"#h=(\d+):\d+-(\d+):\d+", url or "")
    if not m:
        return (None, None)
    return (int(m.group(1)), int(m.group(2)))


def _extract_wol_treasures_end_pid(html: str) -> int:
    """Return the paragraph ordinal where the Treasures From God's Word section ends (before Apply Yourself)."""
    if not html:
        return 14
    m = re.search(r"APPLY YOURSELF TO THE FIELD MINISTRY", html, re.I)
    if m:
        before = html[: m.start()]
        pids = [int(x) for x in re.findall(r'data-pid=["\'](\d+)["\']', before)]
        if pids:
            return max(pids)
    return 14


def _extract_wol_cbs_links(html: str) -> list[str]:
    """Find all ``/wol/pc/...`` publication citation links inside the Congregation Bible Study section."""
    if not html:
        return []
    m_cbs = re.search(
        r"Congregation Bible Study(.*?)(?:Concluding Comments|</section>|$)",
        html,
        re.I | re.S,
    )
    if not m_cbs:
        return []
    cbs_html = m_cbs.group(1)
    links: list[str] = []
    seen: set[str] = set()
    for lm in re.finditer(r'href=["\'](/wol/pc/[^"\']+)["\']', cbs_html, re.I):
        href = lm.group(1)
        if href not in seen:
            seen.add(href)
            links.append(href)
    return links


def _resolve_wol_cbs_targets(cbs_links: list[str]) -> list[BibleStudyTarget]:
    """Resolve WOL ``/wol/pc/...`` links into exact ``BibleStudyTarget`` book chapters/paragraph spans."""
    targets: list[BibleStudyTarget] = []
    seen: set[tuple[str, int, int | None, int | None]] = set()
    for href in cbs_links:
        url = f"https://wol.jw.org{href}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                pc_data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
        for pi in pc_data.get("items") or []:
            if not isinstance(pi, dict):
                continue
            sym = str(pi.get("englishSymbol") or "").strip().lower()
            did_raw = pi.get("did")
            if not sym or did_raw is None:
                continue
            try:
                did = int(did_raw)
            except (TypeError, ValueError):
                continue
            item_url = str(pi.get("url") or "")
            p_start, p_end = _parse_wol_hash_range(item_url)
            dedupe = (sym, did, p_start, p_end)
            if dedupe in seen:
                continue
            seen.add(dedupe)
            content = str(pi.get("content") or "")
            v_titles, v_issues = _extract_wol_webpubvid_hints(content)
            targets.append(
                BibleStudyTarget(
                    pub_symbol=sym,
                    pub_title=str(pi.get("publicationTitle") or sym.upper()).strip(),
                    meps_doc_id=did,
                    title=str(pi.get("title") or "").strip(),
                    para_start=p_start,
                    para_end=p_end,
                    video_titles=v_titles,
                    video_issues=v_issues,
                )
            )
    return targets


def _extract_wol_wt_title(html: str) -> str:
    if not html:
        return ""
    txt = re.sub(r"<[^>]+>", " ", html)
    txt = re.sub(r"\s+", " ", txt).strip()
    # Format: "Study article for November 30, 2026–December 6, 2026 26 Guard Against ..."
    m = re.search(r"\d{4}\s+\d+\s+(.+)$", txt)
    if m:
        return m.group(1).strip()
    return txt


def _fetch_wol_week_info(week_start: datetime.date) -> dict[str, Any]:
    """Query wol.jw.org for the authoritative Midweek + Watchtower schedule for ``week_start``."""
    info: dict[str, Any] = {
        "week_label": format_week_label(week_start),
        "mwb_issue": None,
        "mwb_doc_id": None,
        "mwb_video_titles": [],
        "mwb_video_map": {},
        "mwb_video_issues": {},
        "mwb_treasures_end_pid": 14,
        "cbs_targets": [],
        "w_issue": None,
        "w_article_title": "",
    }
    url = WOL_DAILY_ENDPOINT.format(year=week_start.year, month=week_start.month, day=week_start.day)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return info

    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        cls = item.get("classification")
        pub_title = str(item.get("publicationTitle") or "")
        content = str(item.get("content") or "")
        if cls == 106:  # Life and Ministry Meeting Workbook
            info["mwb_issue"] = parse_wol_issue(pub_title)
            did = item.get("did")
            if did is not None:
                try:
                    info["mwb_doc_id"] = int(did)
                except (TypeError, ValueError):
                    pass
            title_raw = str(item.get("title") or "").strip()
            if title_raw:
                info["week_label"] = f"{title_raw}, {week_start.year}" if str(week_start.year) not in title_raw else title_raw
            info["mwb_video_titles"] = _extract_wol_video_titles(content)
            v_map, v_iss = _extract_wol_webpubvid_hints(content)
            info["mwb_video_map"] = v_map
            info["mwb_video_issues"] = v_iss
            info["mwb_treasures_end_pid"] = _extract_wol_treasures_end_pid(content)
            cbs_links = _extract_wol_cbs_links(content)
            if cbs_links:
                info["cbs_targets"] = _resolve_wol_cbs_targets(cbs_links)
        elif cls == 68:  # Watchtower Study Table of Contents entry for this week
            info["w_issue"] = parse_wol_issue(pub_title)
            info["w_article_title"] = _extract_wol_wt_title(content)
    return info


def _download_and_cache_jwpub(
    pub: str,
    issue: str | None,
    library: MediaLibrary,
    language: str = "E",
    force_refresh: bool = False,
) -> Path | None:
    """Download & extract ``{pub}_{lang}[_{issue}].jwpub`` into ``library.publications_folder`` (cached)."""
    folder_name = safe_name(f"{pub}_{language}_{issue}" if issue else f"{pub}_{language}")
    dest_dir = library.publications_folder / folder_name
    if not force_refresh and dest_dir.is_dir() and next(dest_dir.glob("*.db"), None) is not None:
        return dest_dir

    params: dict[str, str] = {
        "output": "json",
        "pub": pub,
        "fileformat": "JWPUB",
        "alllangs": "0",
        "langwritten": language,
    }
    if issue:
        params["issue"] = issue
    qs = urllib.parse.urlencode(params)
    meta_url = f"{PUB_MEDIA_ENDPOINT}?{qs}"
    req = urllib.request.Request(meta_url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    files = payload.get("files", {}).get(language, {}).get("JWPUB", [])
    if not files or not isinstance(files[0], dict):
        return None
    file_info = files[0].get("file") or {}
    dl_url = str(file_info.get("url") or "")
    expected_bytes = int(files[0].get("filesize") or 0)
    if not dl_url:
        return None

    LibraryUse.begin_writing()
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"signalwin-mtg-{pub}-"))
    staged = library.staging(library.publications_folder)
    try:
        jwpub_file = tmp_dir / f"{folder_name}.jwpub"
        dl_req = urllib.request.Request(dl_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(dl_req, timeout=45) as resp, jwpub_file.open("wb") as out:
            while True:
                chunk = resp.read(65_536)
                if not chunk:
                    break
                out.write(chunk)

        if not JWMediaClient.is_complete(jwpub_file.stat().st_size, expected_bytes):
            return None
        if not JWMediaClient.holds("jwpub", jwpub_file):
            return None

        outer = tmp_dir / "outer"
        safe_unzip(jwpub_file, outer)
        contents_zip = outer / "contents"
        if not contents_zip.is_file():
            return None
        safe_unzip(contents_zip, staged)
        if next(staged.glob("*.db"), None) is None:
            return None

        installed = library.install(staged, library.publications_folder, folder_name)
        return installed
    except Exception:
        shutil.rmtree(staged, ignore_errors=True)
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        LibraryUse.end_writing()


def _date_int(d: datetime.date) -> int:
    return d.year * 10000 + d.month * 100 + d.day


def _date_matches_label(label: str, week_start: datetime.date) -> bool:
    """Check whether a title/ContextTitle like 'NOVEMBER 30–DECEMBER 6, 2026' matches ``week_start``."""
    if not label:
        return False
    low = label.lower()
    mon_name = week_start.strftime("%B").lower()
    sun = week_start + datetime.timedelta(days=6)
    sun_name = sun.strftime("%B").lower()
    has_mon = mon_name in low and re.search(rf"\b{week_start.day}\b", low) is not None
    has_sun = sun_name in low and re.search(rf"\b{sun.day}\b", low) is not None
    return has_mon and has_sun


def _is_decorative_stripe(img_path: Path) -> bool:
    """Skip thin decorative divider stripes (e.g. 1200x85 chapter headers in books like ``wcg``)."""
    try:
        from PIL import Image

        with Image.open(img_path) as im:
            w, h = im.size
        if h < 140 and w >= 400:
            return True
        if h > 0 and (w / float(h)) > 5.0:
            return True
    except Exception:
        pass
    return False


def _multimedia_columns(rdr: SQLiteReader) -> set[str]:
    try:
        return {str(c.get("name") or "") for c in rdr.query("PRAGMA table_info(Multimedia)")}
    except Exception:
        return set()


def _extract_document_media(
    pub_folder: Path,
    *,
    meeting_kind: MeetingKind,
    week_start: datetime.date,
    target_meps_id: int | None = None,
    target_title_hint: str = "",
    video_title_hints: list[str] | None = None,
    video_title_map: dict[tuple[str, int], str] | None = None,
    video_issue_map: dict[tuple[str, int], int] | None = None,
    treasures_end_pid: int = 14,
    para_range: tuple[int | None, int | None] | None = None,
    section_override: str | None = None,
    song_titles: dict[int, str] | None = None,
    language: str = "E",
) -> tuple[str, list[MeetingMediaItem]]:
    """Open extracted JWPUB SQLite DB, locate the week's document, and return ``(doc_title, items)``."""
    db = next(pub_folder.glob("*.db"), None)
    if db is None:
        return ("", [])

    with SQLiteReader(db) as rdr:
        docs = rdr.query("SELECT DocumentId, MepsDocumentId, Title, ContextTitle FROM Document ORDER BY DocumentId")
        chosen: dict[str, Any] | None = None

        # 1. Exact MepsDocumentId match (from WOL)
        if target_meps_id is not None:
            for d in docs:
                if d.get("MepsDocumentId") is not None and int(d["MepsDocumentId"]) == target_meps_id:
                    chosen = d
                    break

        # 2. Match via ContextTitle / Title week date range (works offline & for Watchtower!)
        if chosen is None:
            for d in docs:
                ct = _clean_caption(d.get("ContextTitle"))
                tt = _clean_caption(d.get("Title"))
                if _date_matches_label(ct, week_start) or _date_matches_label(tt, week_start):
                    chosen = d
                    break

        # 3. Match via DatedText table if present (for Watchtower / MWB)
        if chosen is None:
            try:
                yyyymmdd = _date_int(week_start)
                drows = rdr.query(
                    "SELECT DocumentId FROM DatedText WHERE FirstDateOffset <= ? AND LastDateOffset >= ? LIMIT 1",
                    (yyyymmdd, yyyymmdd),
                )
                if drows:
                    did = int(drows[0]["DocumentId"])
                    for d in docs:
                        if int(d["DocumentId"]) == did:
                            chosen = d
                            break
            except Exception:
                pass

        # 4. Title hint match (from WOL Watchtower TOC)
        if chosen is None and target_title_hint:
            hint_low = target_title_hint.lower()
            for d in docs:
                tt = _clean_caption(d.get("Title")).lower()
                if tt and (tt in hint_low or hint_low in tt):
                    chosen = d
                    break

        if chosen is None:
            return ("", [])

        doc_id = int(chosen["DocumentId"])
        doc_title = _clean_caption(chosen.get("Title")) or ""

        mm_cols = _multimedia_columns(rdr)
        lbl_sql = "m.Label AS Label" if "Label" in mm_cols else "'' AS Label"
        cat_sql = "m.CategoryType AS CategoryType" if "CategoryType" in mm_cols else "8 AS CategoryType"

        rows = rdr.query(
            f"""
            SELECT dm.BeginParagraphOrdinal AS BeginPara,
                   m.MimeType AS Mime, m.FilePath AS FilePath, m.Caption AS Caption,
                   {lbl_sql}, {cat_sql},
                   m.KeySymbol AS KeySymbol, m.Track AS Track,
                   m.IssueTagNumber AS Issue, m.MepsDocumentId AS MepsDocumentId
            FROM DocumentMultimedia dm
            JOIN Multimedia m ON m.MultimediaId = dm.MultimediaId
            WHERE dm.DocumentId = ?
            ORDER BY COALESCE(dm.BeginParagraphOrdinal, -1), dm.DocumentMultimediaId
            """,
            (doc_id,),
        )

    p_start, p_end = para_range if para_range is not None else (None, None)
    # Only apply paragraph range filter when studying a *partial* chapter (i.e. rows exist outside range)
    filter_by_para = False
    if p_start is not None and p_end is not None:
        non_null_paras = [int(r["BeginPara"]) for r in rows if r.get("BeginPara") is not None]
        if non_null_paras and (min(non_null_paras) < p_start - 1 or max(non_null_paras) > p_end + 1):
            filter_by_para = True

    items: list[MeetingMediaItem] = []
    seen_files: set[str] = set()
    song_idx = 0
    vid_idx = 0
    pic_idx = 0
    hints = list(video_title_hints or [])
    v_map = video_title_map or {}
    v_iss = video_issue_map or {}

    for r in rows:
        mime = str(r.get("Mime") or "").lower()
        begin_para = int(r["BeginPara"]) if r.get("BeginPara") is not None else None
        if filter_by_para and begin_para is not None and p_start is not None and p_end is not None:
            if not (p_start - 1 <= begin_para <= p_end + 1):
                continue

        caption = _clean_caption(r.get("Caption"))
        label = _clean_caption(r.get("Label"))
        cat_type = int(r["CategoryType"]) if r.get("CategoryType") is not None else 8

        if mime.startswith("image/"):
            if "svg" in mime or cat_type in (6, 9, 15):
                continue
            fp = str(r.get("FilePath") or "")
            safe = MediaLibrary.safe_pack_file(fp, pub_folder)
            if safe is None or not safe.is_file():
                continue
            low_name = safe.name.lower()
            if low_name in seen_files:
                continue
            role = JWPubImporter.role_for_file(safe.name)
            # Always skip square/cover thumbnails; allow CategoryType=8 content/Treasures banners even if _lsr/_pnr
            if "_sqr" in low_name or "_cvr" in low_name or (role is not ImageRole.CONTENT and cat_type != 8):
                continue
            if _is_decorative_stripe(safe):
                continue
            seen_files.add(low_name)
            pic_idx += 1
            if section_override:
                section = section_override
            elif meeting_kind is MeetingKind.WEEKEND:
                section = "Watchtower Study"
            elif song_idx <= 1 and (begin_para is None or begin_para <= treasures_end_pid):
                section = "Treasures"
            elif song_idx <= 1:
                section = "Apply Yourself"
            else:
                section = "Living as Christians"
            best_text = caption or label
            fallback_name = f"{doc_title} – Picture {pic_idx}" if (section_override and doc_title) else f"{section} Picture {pic_idx}"
            title = _shorten(best_text) if best_text else fallback_name
            items.append(
                MeetingMediaItem(
                    title=title,
                    section=section,
                    kind="image",
                    image_path=safe,
                )
            )
        elif mime.startswith("video/"):
            ks = str(r.get("KeySymbol") or "").strip() or None
            tr = int(r["Track"]) if r.get("Track") else None
            iss = int(r["Issue"]) if r.get("Issue") else None
            meps = int(r["MepsDocumentId"]) if r.get("MepsDocumentId") else None
            if not ((ks and tr) or meps):
                continue

            if (not iss or iss <= 0) and ks and tr is not None:
                iss = v_iss.get((ks.lower(), tr))

            rv = RemoteVideo(
                pub=ks,
                track=tr,
                issue=iss if iss and iss > 0 else None,
                doc_id=None if ks else meps,
                language=language,
            )

            if ks == "sjjm" and tr is not None and not section_override:
                song_idx += 1
                if meeting_kind is MeetingKind.MIDWEEK:
                    section = {1: "Opening Song", 2: "Middle Song"}.get(song_idx, "Concluding Song")
                else:
                    section = "Middle Song" if song_idx == 1 else "Concluding Song"
                items.append(
                    MeetingMediaItem(
                        title=format_song_label(tr, song_titles),
                        section=section,
                        kind="song",
                        remote_video=rv,
                        song_number=tr,
                    )
                )
            else:
                mapped_title = v_map.get((ks.lower(), tr), "") if (ks and tr is not None) else ""
                hint_title = mapped_title or (hints[vid_idx] if vid_idx < len(hints) else "")
                vid_idx += 1
                if section_override:
                    section = section_override
                elif meeting_kind is MeetingKind.WEEKEND:
                    section = "Watchtower Study"
                elif song_idx <= 1 and (begin_para is None or begin_para <= treasures_end_pid):
                    section = "Treasures"
                elif song_idx <= 1:
                    section = "Apply Yourself"
                else:
                    section = "Living as Christians"
                best_vid_title = caption or label or hint_title
                title = _shorten(best_vid_title) if best_vid_title else rv.short_name
                items.append(
                    MeetingMediaItem(
                        title=title,
                        section=section,
                        kind="video",
                        remote_video=rv,
                    )
                )

    return (doc_title, items)


def _insert_before_concluding_song(items: list[MeetingMediaItem], extra: list[MeetingMediaItem]) -> None:
    """Insert ``extra`` items right before the Concluding Song (e.g. Congregation Bible Study media)."""
    if not extra:
        return
    insert_idx = len(items)
    for idx in range(len(items) - 1, -1, -1):
        it = items[idx]
        if it.kind == "song" and "concluding" in it.section.lower():
            insert_idx = idx
            break
    else:
        song_indices = [i for i, it in enumerate(items) if it.kind == "song"]
        if len(song_indices) >= 2:
            insert_idx = song_indices[-1]
    for offset, item in enumerate(extra):
        items.insert(insert_idx + offset, item)


def _extract_bible_study_media(
    targets: list[BibleStudyTarget],
    library: MediaLibrary,
    week_start: datetime.date,
    *,
    language: str = "E",
    force_refresh: bool = False,
) -> tuple[str, list[MeetingMediaItem]]:
    """Download/cache the Congregation Bible Study book JWPUB and extract that week's study portion media."""
    all_items: list[MeetingMediaItem] = []
    by_pub: dict[str, list[str]] = {}
    pub_dirs: dict[str, Path | None] = {}

    for target in targets:
        sym = target.pub_symbol.lower()
        if sym not in pub_dirs:
            pub_dirs[sym] = _download_and_cache_jwpub(
                sym,
                None,
                library,
                language=language,
                force_refresh=force_refresh,
            )
        book_dir = pub_dirs[sym]
        if book_dir is None:
            continue
        sec_label = f"Bible Study · {sym.upper()}"
        doc_title, doc_items = _extract_document_media(
            book_dir,
            meeting_kind=MeetingKind.MIDWEEK,
            week_start=week_start,
            target_meps_id=target.meps_doc_id,
            target_title_hint=target.title,
            video_title_map=target.video_titles,
            video_issue_map=target.video_issues,
            para_range=(target.para_start, target.para_end),
            section_override=sec_label,
            language=language,
        )
        all_items.extend(doc_items)
        chap = doc_title or target.title
        grp = by_pub.setdefault(target.pub_title, [])
        if chap and chap not in grp:
            grp.append(chap)

    labels = [f"{pub} — {', '.join(chaps)}" if chaps else pub for pub, chaps in by_pub.items()]
    return (" · ".join(labels), all_items)


class JWMeetingsFetcher:
    """Fetches & caches weekly Our Christian Life and Ministry + Weekend Meeting media from jw.org."""

    @classmethod
    def fetch_week(
        cls,
        target_date: datetime.date | None,
        library: MediaLibrary,
        *,
        language: str = "E",
        force_refresh: bool = False,
    ) -> WeeklyMeetingsBundle:
        week_start = monday_of_week(target_date)
        wol = _fetch_wol_week_info(week_start)
        week_label = str(wol.get("week_label") or format_week_label(week_start))
        song_titles = cached_song_titles(language=language)

        # --- 1. Midweek Meeting (Our Christian Life and Ministry) ---
        mwb_issue = wol.get("mwb_issue") or fallback_mwb_issue(week_start)
        midweek = MidweekMeeting(week_start=week_start, week_label=week_label, issue=str(mwb_issue))
        mwb_dir = _download_and_cache_jwpub("mwb", str(mwb_issue), library, language=language, force_refresh=force_refresh)
        if mwb_dir is not None:
            doc_title, items = _extract_document_media(
                mwb_dir,
                meeting_kind=MeetingKind.MIDWEEK,
                week_start=week_start,
                target_meps_id=wol.get("mwb_doc_id"),
                video_title_hints=wol.get("mwb_video_titles"),
                video_title_map=wol.get("mwb_video_map"),
                video_issue_map=wol.get("mwb_video_issues"),
                treasures_end_pid=int(wol.get("mwb_treasures_end_pid") or 14),
                song_titles=song_titles,
                language=language,
            )
            # Also pull Congregation Bible Study book media for this week's assigned study portion
            cbs_targets: list[BibleStudyTarget] = list(wol.get("cbs_targets") or [])
            if cbs_targets:
                cbs_label, cbs_items = _extract_bible_study_media(
                    cbs_targets,
                    library,
                    week_start,
                    language=language,
                    force_refresh=force_refresh,
                )
                midweek.bible_study_label = cbs_label
                _insert_before_concluding_song(items, cbs_items)

            if doc_title:
                midweek.title = f"Our Christian Life & Ministry — {doc_title}"
            midweek.items = items
            if not items:
                midweek.error = "No media items found for this week in the Meeting Workbook."
        else:
            midweek.error = f"Could not download Meeting Workbook ({mwb_issue}) from jw.org."

        # --- 2. Weekend Meeting (Watchtower Study section) ---
        weekend = WeekendMeeting(
            week_start=week_start,
            week_label=week_label,
            article_title=str(wol.get("w_article_title") or ""),
        )
        w_candidates: list[str] = []
        if wol.get("w_issue"):
            w_candidates.append(str(wol["w_issue"]))
        for cand in fallback_watchtower_issues(week_start):
            if cand not in w_candidates:
                w_candidates.append(cand)

        found_wt = False
        for w_issue in w_candidates:
            w_dir = _download_and_cache_jwpub("w", w_issue, library, language=language, force_refresh=force_refresh)
            if w_dir is None:
                continue
            doc_title, items = _extract_document_media(
                w_dir,
                meeting_kind=MeetingKind.WEEKEND,
                week_start=week_start,
                target_title_hint=weekend.article_title,
                song_titles=song_titles,
                language=language,
            )
            if items or doc_title:
                weekend.issue = w_issue
                if doc_title:
                    weekend.article_title = doc_title
                weekend.watchtower_items = items
                found_wt = True
                break

        if not found_wt:
            weekend.error = "Could not find this week’s Watchtower Study edition on jw.org."

        return WeeklyMeetingsBundle(
            week_start=week_start,
            week_label=week_label,
            midweek=midweek,
            weekend=weekend,
            song_titles=song_titles,
        )


def media_type_for_path(path: Path) -> MediaType:
    ext = path.suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return MediaType.IMAGE
    return MediaType.VIDEO


def _cue_from_meeting_item(
    item: MeetingMediaItem,
    videos_folder: Path,
    source_label: str,
    *,
    songs_folder: Path | None = None,
) -> MediaItem | None:
    if not item.included:
        return None
    if item.kind == "song" and item.song_number is not None and songs_folder is not None:
        lang = item.remote_video.language if item.remote_video else "E"
        cached = JWSongs.find_local_song(item.song_number, songs_folder, lang)
        if cached is not None and cached.is_file():
            return MediaItem(
                name=item.title,
                path=cached,
                type=MediaType.VIDEO,
                remote=None,
                is_missing=False,
                source=source_label,
            )
    if item.kind in ("song", "video") and item.remote_video is not None:
        r = item.remote_video
        if item.kind == "video":
            cached_vid = find_local_video_for_remote(r, videos_folder)
            if cached_vid is not None and cached_vid.is_file():
                return MediaItem(
                    name=item.title,
                    path=cached_vid,
                    type=MediaType.VIDEO,
                    remote=None,
                    is_missing=False,
                    source=source_label,
                )
        dest_dir = songs_folder if (item.kind == "song" and songs_folder is not None) else videos_folder
        tag = f"pending-{r.pub or 'doc'}-{r.track or r.doc_id or 0}.mp4"
        return MediaItem(
            name=item.title,
            path=dest_dir / tag,
            type=MediaType.VIDEO,
            remote=r,
            is_missing=True,
            source=source_label,
        )
    if item.kind == "image" and item.image_path is not None and item.image_path.is_file():
        return MediaItem(
            name=item.title,
            path=item.image_path,
            type=MediaType.IMAGE,
            source=source_label,
        )
    if item.kind == "local" and item.local_path is not None and item.local_path.is_file():
        return MediaItem(
            name=item.title or item.local_path.stem,
            path=item.local_path,
            type=media_type_for_path(item.local_path),
            source=source_label,
        )
    return None


def build_midweek_cues(
    meeting: MidweekMeeting,
    videos_folder: Path,
    *,
    songs_folder: Path | None = None,
) -> list[MediaItem]:
    """Convert selected Midweek Meeting media items into ordered SignalWin MediaItem cues."""
    out: list[MediaItem] = []
    for item in meeting.items:
        cue = _cue_from_meeting_item(item, videos_folder, f"Midweek · {item.section}", songs_folder=songs_folder)
        if cue is not None:
            out.append(cue)
    return out


def build_weekend_cues(
    meeting: WeekendMeeting,
    videos_folder: Path,
    *,
    songs_folder: Path | None = None,
    opening_song: int | None = None,
    speaker_media: list[Path | SpeakerMediaEntry] | None = None,
    song_titles: dict[int, str] | None = None,
    language: str = "E",
) -> list[MediaItem]:
    """Build complete Weekend Meeting cue list in exact chronological order:

    1. Speaker's selected Opening Song (if chosen)
    2. Imported Public Talk Speaker Media — local files and/or .jwlplaylist items (in exact user order)
    3. Watchtower Study Middle Song, pictures/videos, and Concluding Song
    """
    out: list[MediaItem] = []

    if opening_song is not None and JWSongs.MIN_SONG <= opening_song <= JWSongs.MAX_SONG:
        cached = JWSongs.find_local_song(opening_song, songs_folder, language) if songs_folder is not None else None
        if cached is not None and cached.is_file():
            out.append(
                MediaItem(
                    name=format_song_label(opening_song, song_titles),
                    path=cached,
                    type=MediaType.VIDEO,
                    remote=None,
                    is_missing=False,
                    source="Public Talk · Opening Song",
                )
            )
        else:
            rv = RemoteVideo(pub="sjjm", track=opening_song, language=language)
            dest_dir = songs_folder or videos_folder
            out.append(
                MediaItem(
                    name=format_song_label(opening_song, song_titles),
                    path=dest_dir / f"pending-sjjm-{opening_song}.mp4",
                    type=MediaType.VIDEO,
                    remote=rv,
                    is_missing=True,
                    source="Public Talk · Opening Song",
                )
            )

    for entry in speaker_media or []:
        if isinstance(entry, Path):
            if entry.is_file():
                out.append(
                    MediaItem(
                        name=entry.stem,
                        path=entry,
                        type=media_type_for_path(entry),
                        source="Public Talk · Speaker Media",
                    )
                )
            continue

        src_label = (
            f"Public Talk · {entry.playlist_name}" if entry.playlist_name else "Public Talk · Speaker Media"
        )
        if entry.remote_video is not None:
            r = entry.remote_video
            is_song = r.pub == "sjjm" and r.track is not None
            cached_path: Path | None = None
            if is_song and r.track is not None and songs_folder is not None:
                cached_path = JWSongs.find_local_song(r.track, songs_folder, r.language)
            elif not is_song:
                cached_path = find_local_video_for_remote(r, videos_folder)

            if cached_path is not None and cached_path.is_file():
                out.append(
                    MediaItem(
                        name=entry.title,
                        path=cached_path,
                        type=MediaType.VIDEO,
                        remote=None,
                        is_missing=False,
                        source=src_label,
                        start_seconds=entry.start_seconds,
                    )
                )
            else:
                dest_dir = (songs_folder or videos_folder) if is_song else videos_folder
                tag = f"pending-{r.pub or 'doc'}-{r.track or r.doc_id or 0}.mp4"
                out.append(
                    MediaItem(
                        name=entry.title,
                        path=dest_dir / tag,
                        type=MediaType.VIDEO,
                        remote=r,
                        is_missing=True,
                        source=src_label,
                        start_seconds=entry.start_seconds,
                    )
                )
        elif entry.path.is_file():
            disp_name = entry.title if entry.playlist_name else entry.path.stem
            out.append(
                MediaItem(
                    name=disp_name,
                    path=entry.path,
                    type=media_type_for_path(entry.path),
                    source=src_label,
                    start_seconds=entry.start_seconds,
                )
            )

    for item in meeting.watchtower_items:
        cue = _cue_from_meeting_item(item, videos_folder, f"Watchtower · {item.section}", songs_folder=songs_folder)
        if cue is not None:
            out.append(cue)

    return out
