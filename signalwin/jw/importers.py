"""JWPubImporter & JWPlaylistImporter (ports JWPubImporter.swift & JWPlaylistImporter.swift)."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..core.media_library import LibraryUse, MediaLibrary
from ..models.media_item import MediaItem, MediaType, RemoteVideo
from .models import (
    ImageRole,
    JWArticle,
    JWImportError,
    JWImportOptions,
    JWItem,
    JWPublication,
    SQLiteReader,
    safe_name,
    safe_unzip,
)

TICKS_PER_SECOND = 10_000_000.0


def _clean_caption(raw: str | None) -> str:
    if not raw:
        return ""
    s = re.sub(r"<[^>]+>", "", raw)
    return re.sub(r"\s+", " ", s).strip()


def _shorten(text: str, limit: int = 70) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


class JWPubImporter:
    @staticmethod
    def language_code(file_name: str) -> str:
        stem = file_name[:-6] if file_name.lower().endswith(".jwpub") else Path(file_name).stem
        parts = stem.split("_")
        if len(parts) >= 2 and parts[1].isalpha() and len(parts[1]) <= 4:
            return parts[1].upper()
        return "E"

    @staticmethod
    def role_for_file(file_name: str) -> ImageRole:
        low = file_name.lower()
        if "_cvr" in low:
            return ImageRole.COVER
        if "_sqr" in low or "_lsr" in low or "_pnr" in low:
            return ImageRole.THUMBNAIL
        return ImageRole.CONTENT

    @classmethod
    def open(cls, jwpub_path: Path, library: MediaLibrary) -> JWPublication:
        LibraryUse.begin_writing()
        tmp_dir = Path(tempfile.mkdtemp(prefix="signalwin-jwpub-"))
        staged = library.staging(library.publications_folder)
        try:
            safe_unzip(jwpub_path, tmp_dir)
            manifest_path = tmp_dir / "manifest.json"
            contents_zip = tmp_dir / "contents"
            if not contents_zip.is_file():
                raise JWImportError("That doesn’t look like a .jwpub file.")

            title = jwpub_path.stem
            symbol = safe_name(jwpub_path.stem)
            if manifest_path.is_file():
                try:
                    mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
                    pub = mdata.get("publication") or {}
                    title = str(pub.get("title") or title)
                    symbol = str(pub.get("symbol") or symbol)
                except Exception:
                    pass

            safe_unzip(contents_zip, staged)
            db = next(staged.glob("*.db"), None)
            if db is None:
                raise JWImportError("The publication has no content database.")

            folder_name = safe_name(jwpub_path.stem, fallback=safe_name(symbol))
            installed = library.install(staged, library.publications_folder, folder_name)
            db = next(installed.glob("*.db"), None)
            if db is None:
                raise JWImportError("The publication has no content database.")

            language = cls.language_code(jwpub_path.name)
            articles: list[JWArticle] = []
            skipped = 0

            with SQLiteReader(db) as rdr:
                docs = rdr.query("select DocumentId, Title from Document order by DocumentId")
                doc_map: dict[int, JWArticle] = {
                    int(d["DocumentId"]): JWArticle(
                        id=int(d["DocumentId"]),
                        title=_clean_caption(d.get("Title")) or f"Article {d['DocumentId']}",
                    )
                    for d in docs
                }
                rows = rdr.query(
                    """
                    select dm.DocumentId as DocumentId, dm.BeginParagraphOrdinal as Para,
                           m.MimeType as Mime, m.FilePath as FilePath, m.Caption as Caption,
                           m.KeySymbol as KeySymbol, m.Track as Track,
                           m.IssueTagNumber as Issue, m.MepsDocumentId as MepsDocumentId
                    from DocumentMultimedia dm
                    join Multimedia m on m.MultimediaId = dm.MultimediaId
                    order by dm.DocumentId, coalesce(dm.BeginParagraphOrdinal, -1), dm.DocumentMultimediaId
                    """
                )
                for r in rows:
                    doc_id = int(r["DocumentId"])
                    art = doc_map.get(doc_id)
                    if art is None:
                        continue
                    mime = str(r.get("Mime") or "")
                    caption = _clean_caption(r.get("Caption")) or None
                    if mime.startswith("image/"):
                        fp = str(r.get("FilePath") or "")
                        safe = MediaLibrary.safe_pack_file(fp, installed)
                        if safe and safe.is_file():
                            art.items.append(
                                JWItem(
                                    image_path=safe,
                                    image_role=cls.role_for_file(safe.name),
                                    caption=caption,
                                )
                            )
                        else:
                            skipped += 1
                    elif mime.startswith("video/"):
                        ks = str(r.get("KeySymbol") or "").strip() or None
                        tr = int(r["Track"]) if r.get("Track") else None
                        iss = int(r["Issue"]) if r.get("Issue") else None
                        meps = int(r["MepsDocumentId"]) if r.get("MepsDocumentId") else None
                        if (ks and tr) or meps:
                            rv = RemoteVideo(
                                pub=ks,
                                track=tr,
                                issue=iss if iss and iss > 0 else None,
                                doc_id=None if ks else meps,
                                language=language,
                            )
                            art.items.append(JWItem(remote_video=rv, caption=caption))
                        else:
                            skipped += 1
                    else:
                        skipped += 1

                articles = [a for a in doc_map.values() if a.items]

            return JWPublication(
                title=title,
                symbol=symbol,
                language=language,
                folder=installed,
                articles=articles,
                skipped_count=skipped,
            )
        except Exception:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            LibraryUse.end_writing()

    @staticmethod
    def cues(pub: JWPublication, options: JWImportOptions, videos_folder: Path) -> list[MediaItem]:
        out: list[MediaItem] = []
        for art in pub.articles:
            if options.article_ids and art.id not in options.article_ids:
                continue
            pic_num = 0
            for item in art.items:
                if item.id in options.excluded_item_ids:
                    continue
                if item.is_video and item.remote_video is not None:
                    if not options.include_videos:
                        continue
                    r = item.remote_video
                    name = _shorten(item.caption) if item.caption else r.short_name
                    out.append(
                        MediaItem(
                            name=name,
                            path=videos_folder / f"pending-{r.pub or 'doc'}-{r.track or r.doc_id or 0}.mp4",
                            type=MediaType.VIDEO,
                            remote=r,
                            is_missing=True,
                            source=MediaItem.imported_source(art.title),
                        )
                    )
                elif item.image_path is not None:
                    if item.is_decorative and not options.include_decorative_images:
                        continue
                    pic_num += 1
                    name = _shorten(item.caption) if item.caption else f"{art.title} \u2013 picture {pic_num}"
                    out.append(
                        MediaItem(
                            name=name,
                            path=item.image_path,
                            type=MediaType.IMAGE,
                            source=MediaItem.imported_source(art.title),
                        )
                    )
        return out


@dataclass
class PlaylistImportResult:
    name: str
    cues: list[MediaItem] = field(default_factory=list)
    skipped_count: int = 0


class JWPlaylistImporter:
    @staticmethod
    def language_code(meps: int | None) -> str:
        return {1: "S", 2: "X", 3: "F", 4: "I"}.get(meps or 0, "E")

    @classmethod
    def open(cls, playlist_path: Path, library: MediaLibrary) -> PlaylistImportResult:
        LibraryUse.begin_writing()
        scratch = Path(tempfile.mkdtemp(prefix="signalwin-jwlpl-"))
        staged = library.staging(library.playlists_folder)
        try:
            safe_unzip(playlist_path, scratch)
            db = scratch / "userData.db"
            if not db.is_file():
                raise JWImportError("That doesn’t look like a JW Library playlist.")

            with SQLiteReader(db) as rdr:
                items_rows = rdr.query(
                    "select PlaylistItemId, Label, StartTrimOffsetTicks from PlaylistItem"
                )
                pos_rows = rdr.query(
                    "select PlaylistItemId, Position from TagMap where PlaylistItemId is not null"
                )
                ind_rows = rdr.query(
                    """
                    select m.PlaylistItemId as PlaylistItemId, i.FilePath as FilePath, i.MimeType as MimeType
                    from PlaylistItemIndependentMediaMap m
                    join IndependentMedia i on i.IndependentMediaId = m.IndependentMediaId
                    """
                )
                loc_rows = rdr.query(
                    """
                    select m.PlaylistItemId as PlaylistItemId, l.KeySymbol as KeySymbol,
                           l.Track as Track, l.IssueTagNumber as Issue, l.DocumentId as DocumentId,
                           l.MepsLanguage as Lang, m.MajorMultimediaType as Major
                    from PlaylistItemLocationMap m
                    join Location l on l.LocationId = m.LocationId
                    """
                )

            pos_map = {int(r["PlaylistItemId"]): int(r["Position"]) for r in pos_rows}
            ind_map = {int(r["PlaylistItemId"]): r for r in ind_rows}
            loc_map = {int(r["PlaylistItemId"]): r for r in loc_rows}

            ordered = sorted(
                items_rows,
                key=lambda r: (
                    pos_map.get(int(r["PlaylistItemId"]), int(r["PlaylistItemId"])),
                    int(r["PlaylistItemId"]),
                ),
            )

            cues: list[MediaItem] = []
            embedded_files: list[tuple[int, str]] = []
            skipped = 0
            videos_folder = library.videos_folder
            playlist_name = playlist_path.stem

            for r in ordered:
                pid = int(r["PlaylistItemId"])
                label = str(r.get("Label") or f"Item {pid}").strip()
                ticks = int(r.get("StartTrimOffsetTicks") or 0)
                start_sec = ticks / TICKS_PER_SECOND if ticks > 0 else 0.0

                if pid in ind_map:
                    ir = ind_map[pid]
                    src = MediaLibrary.safe_pack_file(str(ir.get("FilePath") or ""), scratch)
                    if not src or not src.is_file():
                        skipped += 1
                        continue
                    kind = MediaItem.kind_of_path(src)
                    if kind is None:
                        mime = str(ir.get("MimeType") or "").lower()
                        if mime.startswith("image/"):
                            kind = MediaType.IMAGE
                        elif mime.startswith("video/"):
                            kind = MediaType.VIDEO
                    if kind is None:
                        skipped += 1
                        continue
                    dest_name = f"{len(cues) + 1}-{src.name}"
                    shutil.copy2(src, staged / dest_name)
                    cue = MediaItem(
                        name=label,
                        path=staged / dest_name,
                        type=kind,
                        source=MediaItem.imported_source(playlist_name),
                        start_seconds=start_sec if (kind is MediaType.VIDEO and start_sec > 0.05) else 0.0,
                    )
                    embedded_files.append((len(cues), dest_name))
                    cues.append(cue)
                elif pid in loc_map:
                    lr = loc_map[pid]
                    if int(lr.get("Major") or 0) == 2:
                        skipped += 1
                        continue
                    ks = str(lr.get("KeySymbol") or "").strip() or None
                    tr = int(lr["Track"]) if lr.get("Track") and int(lr["Track"]) > 0 else None
                    iss = int(lr["Issue"]) if lr.get("Issue") and int(lr["Issue"]) > 0 else None
                    doc_id = int(lr["DocumentId"]) if lr.get("DocumentId") and int(lr["DocumentId"]) > 0 else None
                    if not ((ks and tr) or doc_id):
                        skipped += 1
                        continue
                    rv = RemoteVideo(
                        pub=ks,
                        track=tr,
                        issue=iss,
                        doc_id=None if ks else doc_id,
                        language=cls.language_code(lr.get("Lang")),
                    )
                    cues.append(
                        MediaItem(
                            name=label,
                            path=videos_folder / f"pending-{rv.pub or 'doc'}-{rv.track or rv.doc_id or 0}.mp4",
                            type=MediaType.VIDEO,
                            remote=rv,
                            is_missing=True,
                            source=MediaItem.imported_source(playlist_name),
                            start_seconds=start_sec if start_sec > 0.05 else 0.0,
                        )
                    )
                else:
                    skipped += 1

            if embedded_files:
                installed = library.install(staged, library.playlists_folder, safe_name(playlist_name, "playlist"))
                for cue_idx, fname in embedded_files:
                    cues[cue_idx].path = installed / fname
            else:
                shutil.rmtree(staged, ignore_errors=True)

            return PlaylistImportResult(name=playlist_name, cues=cues, skipped_count=skipped)
        except Exception:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
            LibraryUse.end_writing()
