"""MediaLibrary and LibraryUse concurrency guard (port of MediaLibrary.swift)."""

from __future__ import annotations

import filecmp
import os
import shutil
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .settings_store import app_data_root

COMPLETE_MARKER = ".signalvue-complete"


class LibraryBusyError(RuntimeError):
    """Raised when attempting to write to the media library while clearing is in progress."""


class LibraryUse:
    """Ref-counted writers vs exclusive clearing lock."""

    _lock = threading.RLock()
    _writers: int = 0
    _is_clearing: bool = False

    @classmethod
    def begin_writing(cls) -> None:
        with cls._lock:
            if cls._is_clearing:
                raise LibraryBusyError(
                    "SignalWin is clearing saved media. Try again when that has finished."
                )
            cls._writers += 1

    @classmethod
    def end_writing(cls) -> None:
        with cls._lock:
            cls._writers = max(0, cls._writers - 1)

    @classmethod
    def begin_clearing(cls) -> bool:
        with cls._lock:
            if cls._is_clearing or cls._writers > 0:
                return False
            cls._is_clearing = True
            return True

    @classmethod
    def end_clearing(cls) -> None:
        with cls._lock:
            cls._is_clearing = False

    @classmethod
    def is_clearing(cls) -> bool:
        with cls._lock:
            return cls._is_clearing

    @classmethod
    def writer_count(cls) -> int:
        with cls._lock:
            return cls._writers


@dataclass(frozen=True)
class AreaInfo:
    name: str
    title: str
    jw_only: bool
    bytes_used: int


class MediaLibrary:
    """Manages SignalWin's local media areas with safe copy, install, replace, and clear."""

    AREAS: tuple[tuple[str, str, bool], ...] = (
        ("Songs", "Downloaded songs", True),
        ("Videos", "Downloaded videos", True),
        ("Publications", "Imported publications", True),
        ("Playlists", "JW Library playlists", True),
        ("Media", "Copies of files you added", False),
        ("Packs", "Opened cue packs", False),
    )

    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or app_data_root()).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    @property
    def songs_folder(self) -> Path:
        return self.area_folder("Songs")

    @property
    def videos_folder(self) -> Path:
        return self.area_folder("Videos")

    @property
    def publications_folder(self) -> Path:
        return self.area_folder("Publications")

    @property
    def playlists_folder(self) -> Path:
        return self.area_folder("Playlists")

    @property
    def media_folder(self) -> Path:
        return self.area_folder("Media")

    @property
    def packs_folder(self) -> Path:
        return self.area_folder("Packs")

    def area_folder(self, name: str) -> Path:
        p = self.root / name
        p.mkdir(parents=True, exist_ok=True)
        return p

    def contains(self, path: Path) -> bool:
        try:
            resolved = path.resolve()
            return resolved == self.root or self.root in resolved.parents
        except Exception:
            return False

    def staging(self, parent: Path) -> Path:
        parent.mkdir(parents=True, exist_ok=True)
        staged = parent / f".incoming-{uuid.uuid4().hex}"
        staged.mkdir(parents=True, exist_ok=True)
        return staged

    def mark_complete(self, folder: Path) -> None:
        (folder / COMPLETE_MARKER).write_text("", encoding="utf-8")

    def is_complete(self, folder: Path) -> bool:
        return (folder / COMPLETE_MARKER).is_file()

    def replace(self, target: Path, staged: Path) -> None:
        """Atomically replace target folder with staged folder after writing complete marker."""
        self.mark_complete(staged)
        backup = target.parent / f".old-{uuid.uuid4().hex}"
        try:
            if target.exists():
                os.replace(target, backup)
            os.replace(staged, target)
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
        except Exception:
            if not target.exists() and backup.exists():
                try:
                    os.replace(backup, target)
                except Exception:
                    pass
            raise

    def copy_in(self, source: Path, folder: Path | None = None) -> Path:
        """Copy a local file into the Media folder (or given folder), numbering collisions."""
        dest_dir = folder or self.media_folder
        dest_dir.mkdir(parents=True, exist_ok=True)
        if self.contains(source) and source.is_file():
            return source

        stem = source.stem
        suffix = source.suffix
        cand = dest_dir / f"{stem}{suffix}"
        n = 2
        while cand.exists():
            try:
                if cand.stat().st_size == source.stat().st_size and filecmp.cmp(
                    cand, source, shallow=False
                ):
                    return cand
            except Exception:
                pass
            cand = dest_dir / f"{stem} {n}{suffix}"
            n += 1

        tmp = dest_dir / f".incoming-{uuid.uuid4().hex}{suffix}"
        try:
            shutil.copy2(source, tmp)
            os.replace(tmp, cand)
            return cand
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def install(self, staged: Path, parent: Path, name: str) -> Path:
        """Non-clobbering directory install: reuses identical folder or appends ' 2', ' 3'."""
        parent.mkdir(parents=True, exist_ok=True)
        self.mark_complete(staged)
        cand = parent / name
        n = 2
        while cand.exists():
            if self._dirs_equal(cand, staged):
                shutil.rmtree(staged, ignore_errors=True)
                return cand
            cand = parent / f"{name} {n}"
            n += 1
        os.replace(staged, cand)
        return cand

    @staticmethod
    def _dirs_equal(a: Path, b: Path) -> bool:
        try:
            a_files = sorted(
                p.relative_to(a) for p in a.rglob("*") if p.is_file() and p.name != COMPLETE_MARKER
            )
            b_files = sorted(
                p.relative_to(b) for p in b.rglob("*") if p.is_file() and p.name != COMPLETE_MARKER
            )
            if a_files != b_files:
                return False
            for rel in a_files:
                if not filecmp.cmp(a / rel, b / rel, shallow=False):
                    return False
            return True
        except Exception:
            return False

    @staticmethod
    def _file_identity(path: Path) -> tuple[int, int] | None:
        try:
            st = os.stat(path)
            return (st.st_dev, st.st_ino)
        except OSError:
            return None

    def usage(self) -> list[AreaInfo]:
        out: list[AreaInfo] = []
        for name, title, jw_only in self.AREAS:
            folder = self.root / name
            total = 0
            if folder.is_dir():
                for p in folder.rglob("*"):
                    if p.is_file():
                        try:
                            total += p.stat().st_size
                        except OSError:
                            pass
            out.append(AreaInfo(name=name, title=title, jw_only=jw_only, bytes_used=total))
        return out

    def clear(self, keep_paths: Iterable[Path] = ()) -> int:
        """Delete all files in the 5 library areas except those matching keep_paths.

        Returns number of files removed.
        """
        if not LibraryUse.begin_clearing():
            raise LibraryBusyError(
                "An import or download is currently running. Wait for it to finish before clearing."
            )
        removed = 0
        try:
            keep_ids: set[tuple[int, int]] = set()
            for kp in keep_paths:
                ident = self._file_identity(kp)
                if ident is not None:
                    keep_ids.add(ident)

            # 1. Remove .signalvue-complete markers first so partial dirs never look complete
            for name, _, _ in self.AREAS:
                area = self.root / name
                if not area.is_dir():
                    continue
                for marker in list(area.rglob(COMPLETE_MARKER)):
                    try:
                        marker.unlink(missing_ok=True)
                    except OSError:
                        pass

            # 2. Remove unkept files
            for name, _, _ in self.AREAS:
                area = self.root / name
                if not area.is_dir():
                    continue
                for p in list(area.rglob("*")):
                    if not p.is_file():
                        continue
                    ident = self._file_identity(p)
                    if ident is not None and ident in keep_ids:
                        continue
                    try:
                        p.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass

            # 3. Prune empty subdirectories deepest-first
            for name, _, _ in self.AREAS:
                area = self.root / name
                if not area.is_dir():
                    continue
                dirs = sorted(
                    (d for d in area.rglob("*") if d.is_dir()),
                    key=lambda d: len(d.parts),
                    reverse=True,
                )
                for d in dirs:
                    try:
                        d.rmdir()
                    except OSError:
                        pass
        finally:
            LibraryUse.end_clearing()
        return removed

    @staticmethod
    def safe_pack_file(rel: str, folder: Path) -> Path | None:
        """Validate a relative path stays strictly inside folder (no traversal / escapes)."""
        if not rel or rel.startswith("/") or rel.startswith("\\"):
            return None
        if ":" in rel.split("/")[0].split("\\")[0]:
            return None
        try:
            base = folder.resolve()
            cand = (base / rel).resolve()
            if base not in cand.parents:
                return None
            return cand
        except Exception:
            return None
