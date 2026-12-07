"""JW Mode modal dialogs built with ModernTtk (SongPicker, VideoPicker, StudyBible, BibleVerse, BibleAudio, Imports)."""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import colorchooser, filedialog

import modernttk as mtk
from PIL import ImageTk

from ..core.media_manager import MediaManager
from ..core.settings_store import reveal_in_explorer
from ..jw.bible_audio import BIBLE_BOOKS, JWBibleAudio, VerseMarker
from ..jw.bible_text import BibleText, BibleTextStore
from ..jw.importers import JWPubImporter, PlaylistImportResult
from ..jw.models import JWImportOptions, JWPublication
from ..jw.songs_and_videos import JWSongs, JWVideoEntry, JWVideos, SongbookDownloadManager
from ..jw.study_bible import StudyBible, StudyBibleStore, StudyMediaItem
from ..jw.verse_image import (
    BackgroundKind,
    VerseImage,
    VerseStyle,
    VerseTheme,
    VerseTypeface,
    built_in_backgrounds,
    format_reference,
)
from ..jw.verse_slides import ReadingPick, SlideLayout, SlideReadability, build_reading_cues
from ..models.media_item import MediaItem, MediaType
from .theme import apply_windows_titlebar, palette
from .widgets import DownloadingIndicator, safe_after


def _prep_dialog(win: tk.Toplevel, parent: tk.Misc, title: str, geom: str) -> None:
    win.title(title)
    win.geometry(geom)
    win.transient(parent)
    win.grab_set()
    win.configure(bg=palette().bg)
    apply_windows_titlebar(win)
    win.bind("<Escape>", lambda _e: win.destroy())


class SongPickerDialog(tk.Toplevel):
    """Songbook 1..164 picker with Songs folder cache status (green pills) and Download All Songs."""

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        songbook_downloads: SongbookDownloadManager | None = None,
    ) -> None:
        super().__init__(parent)
        self.media = media
        self.songbook_downloads = songbook_downloads or SongbookDownloadManager(media)
        _prep_dialog(self, parent, "Choose songs — SignalWin", "650x590")

        self.selected: set[int] = set()
        self.titles: dict[int, str] = {}
        self.downloaded_songs: set[int] = JWSongs.downloaded_song_numbers(self.media.library.songs_folder)
        self._query = ""
        self._grid_buttons: dict[int, mtk.Button] = {}
        self._dl_cb = lambda: safe_after(self, self._on_songbook_dl_change)
        self.songbook_downloads.on_change.append(self._dl_cb)
        self.bind("<Destroy>", self._on_destroy, add="+")

        root = mtk.Frame(self, surface_role="bg")
        root.pack(fill="both", expand=True, padx=16, pady=14)

        # Header + Download All Songs controls
        hdr = mtk.Frame(root, surface_role="bg")
        hdr.pack(fill="x")
        mtk.Label(hdr, text="Choose songs (1–164)", bold=True, font_size_delta=3, surface_role="bg").pack(side="left")

        self.dl_all_btn = mtk.Button(
            hdr,
            text="Download All Songs",
            icon="cloud_download",
            bootstyle="primary-outline",
            height=30,
            padx=10,
            command=self._toggle_download_all,
        )
        self.dl_all_btn.pack(side="right")

        mtk.Button(
            hdr,
            text="Songs Folder",
            icon="list_music",
            bootstyle="primary-ghost",
            height=30,
            padx=8,
            command=lambda: reveal_in_explorer(self.media.library.songs_folder),
        ).pack(side="right", padx=(0, 6))

        # Legend + saved counter row
        leg = mtk.Frame(root, surface_role="bg")
        leg.pack(fill="x", pady=(6, 4))
        self.saved_badge = mtk.Badge(leg, text="", bootstyle="success-subtle")
        self.saved_badge.pack(side="left", padx=(0, 8))
        mtk.Label(
            leg,
            text="Green pill = saved in Songs folder · Grey pill = needs downloading",
            muted=True,
            font_size_delta=-1,
            surface_role="bg",
        ).pack(side="left")

        # Live bulk download progress banner (shown only while Download All Songs is active)
        self.dl_banner = mtk.Frame(root, surface_role="surface")
        self.dl_indicator = DownloadingIndicator(
            self.dl_banner,
            text="Downloading",
            surface_role="surface",
            icon_size=18,
            animate=False,
        )
        self.dl_indicator.pack(anchor="w", padx=10, pady=(8, 4))
        self.dl_pb = mtk.ProgressBar(self.dl_banner, value=0.0, bootstyle="primary", show_percent=True, width=560)
        self.dl_pb.pack(fill="x", padx=10, pady=(0, 4))
        self.dl_status_lbl = mtk.Label(self.dl_banner, text="", muted=True, font_size_delta=-1, surface_role="surface")
        self.dl_status_lbl.pack(anchor="w", padx=10, pady=(0, 8))

        self.search = mtk.SearchBar(root, placeholder="Search by title or number…", width=560, on_search=self._on_search)
        self.search.pack(fill="x", pady=(6, 10))

        self.scroll = mtk.ScrollableFrame(root, surface_role="surface", padding=10)
        self.scroll.pack(fill="both", expand=True)

        foot = mtk.Frame(root, surface_role="bg")
        foot.pack(fill="x", pady=(10, 0))
        self.status_lbl = mtk.Label(foot, text="Loading titles from jw.org…", muted=True, surface_role="bg")
        self.status_lbl.pack(side="left")
        self.add_btn = mtk.Button(foot, text="Add", icon="plus", bootstyle="primary-pill", height=32, state="disabled", command=self._commit)
        self.add_btn.pack(side="right")
        mtk.Button(foot, text="Cancel", icon="close", bootstyle="danger-outline", height=32, command=self.destroy).pack(side="right", padx=(0, 8))

        self._sync_dl_ui()
        self._render()
        threading.Thread(target=self._load_titles, daemon=True).start()

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        try:
            self.dl_indicator.stop()
        except Exception:
            pass
        if self._dl_cb in self.songbook_downloads.on_change:
            self.songbook_downloads.on_change.remove(self._dl_cb)

    def _toggle_download_all(self) -> None:
        if self.songbook_downloads.is_running:
            self.songbook_downloads.cancel()
            return
        self.songbook_downloads.start()
        self._sync_dl_ui()

    def _on_songbook_dl_change(self) -> None:
        if not self.winfo_exists():
            return
        prev = self.downloaded_songs
        self.downloaded_songs = JWSongs.downloaded_song_numbers(self.media.library.songs_folder)
        self._sync_dl_ui()
        if self.downloaded_songs != prev:
            if not self._query and self._grid_buttons:
                # Update newly downloaded song pills to green smoothly in place
                for num in self.downloaded_songs - prev:
                    btn = self._grid_buttons.get(num)
                    if btn is not None and btn.winfo_exists() and num not in self.selected:
                        btn.configure_button(bootstyle="success-subtle")
            else:
                self._render()

    def _sync_dl_ui(self) -> None:
        if not self.winfo_exists():
            return
        saved_n = len(self.downloaded_songs)
        self.saved_badge.set_text(
            f"{saved_n} / {JWSongs.MAX_SONG} in Songs folder",
            bootstyle="success-subtle" if saved_n > 0 else "secondary-subtle",
        )
        dl = self.songbook_downloads
        if dl.is_running:
            self.dl_all_btn.configure_button(text="Stop Download", icon="circle_stop", bootstyle="danger-outline")
            if not self.dl_banner.winfo_ismapped():
                self.dl_banner.pack(fill="x", pady=(4, 4), before=self.search)
            self.dl_indicator.set_detail(f"{dl.done_count} / {dl.total_count}")
            self.dl_indicator.start()
            try:
                self.dl_pb.set(dl.overall * 100.0)
            except Exception:
                pass
            self.dl_status_lbl.configure(text=dl.status)
        else:
            all_saved = saved_n >= JWSongs.MAX_SONG
            self.dl_all_btn.configure_button(
                text="All Songs Saved" if all_saved else "Download All Songs",
                icon="circle_check" if all_saved else "cloud_download",
                bootstyle="success-outline" if all_saved else "primary-outline",
            )
            self.dl_indicator.stop()
            if self.dl_banner.winfo_ismapped():
                self.dl_banner.pack_forget()
            if dl.status:
                self.status_lbl.configure(text=dl.status)

    def _on_search(self, q: str) -> None:
        self._query = q.strip().lower()
        self._render()

    def _load_titles(self) -> None:
        self.titles = JWSongs.load_titles()
        safe_after(self, lambda: (self.status_lbl.configure(text=f"{len(self.titles)} titles loaded"), self._render()))

    def _toggle(self, num: int) -> None:
        if num in self.selected:
            self.selected.discard(num)
        else:
            self.selected.add(num)
        if not self._query and num in self._grid_buttons:
            btn = self._grid_buttons[num]
            if btn.winfo_exists():
                style = "primary" if num in self.selected else (
                    "success-subtle" if num in self.downloaded_songs else "secondary-subtle"
                )
                btn.configure_button(bootstyle=style)
            n = len(self.selected)
            self.add_btn.configure_button(text=f"Add ({n})" if n else "Add", state="normal" if n else "disabled")
        else:
            safe_after(self, self._render)

    def _add_all(self) -> None:
        dlg = mtk.Dialog(self, title="Add all 164 songs?", message="Add all 164 songs from the songbook to your cue list?", confirm_text="Add All 164", bootstyle="primary")
        self.wait_window(dlg)
        if dlg.result:
            self.selected = set(range(1, 165))
            self._commit()

    def _render(self) -> None:
        for c in self.scroll.body.winfo_children():
            c.destroy()
        self._grid_buttons.clear()
        n = len(self.selected)
        self.add_btn.configure_button(text=f"Add ({n})" if n else "Add", state="normal" if n else "disabled")

        if not self._query:
            cols = 9
            for col in range(cols):
                self.scroll.body.columnconfigure(col, weight=1)
            mtk.Button(self.scroll.body, text="All", icon="check_all", bootstyle="primary-subtle", height=30, width=60, padx=6, command=self._add_all).grid(row=0, column=0, padx=2, pady=2)
            for num in range(1, 165):
                r, c = divmod(num, cols)
                sel = num in self.selected
                saved = num in self.downloaded_songs
                bstyle = "primary" if sel else ("success-subtle" if saved else "secondary-subtle")
                btn = mtk.Button(
                    self.scroll.body,
                    text=str(num),
                    bootstyle=bstyle,
                    pill=True,
                    height=30,
                    width=52,
                    padx=4,
                    command=lambda s=num: self._toggle(s),
                )
                btn.grid(row=r, column=c, padx=2, pady=2)
                self._grid_buttons[num] = btn
        else:
            for num in range(1, 165):
                title = self.titles.get(num, f"Song {num}")
                if self._query in str(num) or self._query in title.lower():
                    row = mtk.Frame(self.scroll.body, surface_role="surface")
                    row.pack(fill="x", pady=2)
                    saved = num in self.downloaded_songs
                    cb = mtk.Checkbox(row, text=f"{num}.  {title}", bootstyle="primary", command=lambda s=num: self._toggle(s))
                    cb.set(num in self.selected)
                    cb.pack(side="left", anchor="w")
                    mtk.Badge(
                        row,
                        text="Saved" if saved else "Needs download",
                        bootstyle="success-subtle" if saved else "secondary-subtle",
                    ).pack(side="right", padx=(6, 2))

    def _commit(self) -> None:
        if not self.selected:
            return
        self.media.add_cues(
            JWSongs.cues(
                sorted(self.selected),
                self.media.library.videos_folder,
                songs_folder=self.media.library.songs_folder,
                song_titles=self.titles,
            )
        )
        self.destroy()


class VideoPickerDialog(tk.Toplevel):
    """Latest & searchable jw.org video picker built with ModernTtk."""

    def __init__(self, parent: tk.Misc, media: MediaManager) -> None:
        super().__init__(parent)
        self.media = media
        _prep_dialog(self, parent, "Add a video from jw.org", "760x560")

        self.videos: list[JWVideoEntry] = []
        self.selected: set[str] = set()
        self._query = ""
        self._after_id: str | None = None

        root = mtk.Frame(self, surface_role="bg")
        root.pack(fill="both", expand=True, padx=16, pady=14)

        mtk.Label(root, text="Add a video from jw.org", bold=True, font_size_delta=3, surface_role="bg").pack(anchor="w")
        self.search = mtk.SearchBar(root, placeholder="Search jw.org videos…", width=560, on_search=self._schedule)
        self.search.pack(fill="x", pady=(8, 6))

        self.sw_ad = mtk.Switch(root, text="Include videos with audio descriptions", bootstyle="primary", command=lambda: safe_after(self, self._render))
        self.sw_ad.pack(anchor="w", pady=(0, 8))

        self.scroll = mtk.ScrollableFrame(root, surface_role="surface", padding=10)
        self.scroll.pack(fill="both", expand=True)

        foot = mtk.Frame(root, surface_role="bg")
        foot.pack(fill="x", pady=(10, 0))
        self.status_lbl = mtk.Label(foot, text="Loading latest videos…", muted=True, surface_role="bg")
        self.status_lbl.pack(side="left")
        self.add_btn = mtk.Button(foot, text="Add", icon="plus", bootstyle="primary-pill", height=32, state="disabled", command=self._commit)
        self.add_btn.pack(side="right")
        mtk.Button(foot, text="Cancel", icon="close", bootstyle="danger-outline", height=32, command=self.destroy).pack(side="right", padx=(0, 8))

        self.bind("<Destroy>", self._on_destroy, add="+")
        self._trigger()

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _schedule(self, q: str) -> None:
        self._query = q.strip()
        if self._after_id:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
        self._after_id = self.after(400, self._trigger)

    def _trigger(self) -> None:
        self._after_id = None
        if not self.winfo_exists():
            return
        q = self._query
        self.status_lbl.configure(text="Searching jw.org…" if q else "Loading latest videos…")

        def _w() -> None:
            try:
                vids = JWVideos.search(q) if q else JWVideos.latest()
                safe_after(self, lambda v=vids: self._on_loaded(v, None))
            except Exception as exc:
                err_msg = str(exc)
                safe_after(self, lambda m=err_msg: self._on_loaded([], m))

        threading.Thread(target=_w, daemon=True).start()

    def _on_loaded(self, vids: list[JWVideoEntry], err: str | None) -> None:
        if not self.winfo_exists():
            return
        self.videos = vids
        self.status_lbl.configure(text=f"Error: {err}" if err else f"{len(vids)} video(s)")
        self._render()

    def _render(self) -> None:
        for c in self.scroll.body.winfo_children():
            c.destroy()
        inc_ad = bool(self.sw_ad.get())
        for v in self.videos:
            if v.remote is None or (not inc_ad and v.has_audio_description):
                continue
            label = f"{v.title}  ({v.duration})" if v.duration else v.title
            cb = mtk.Checkbox(self.scroll.body, text=label, bootstyle="primary", command=lambda vid=v.id: self._toggle(vid))
            cb.set(v.id in self.selected)
            cb.pack(anchor="w", pady=4)
        n = len(self.selected)
        self.add_btn.configure_button(text=f"Add ({n})" if n else "Add", state="normal" if n else "disabled")

    def _toggle(self, vid: str) -> None:
        if vid in self.selected:
            self.selected.discard(vid)
        else:
            self.selected.add(vid)
        n = len(self.selected)
        self.add_btn.configure_button(text=f"Add ({n})" if n else "Add", state="normal" if n else "disabled")

    def _commit(self) -> None:
        cues = [c for v in self.videos if v.id in self.selected and (c := JWVideos.cue(v, self.media.library.videos_folder))]
        if cues:
            self.media.add_cues(cues)
        self.destroy()


class StudyBibleDialog(tk.Toplevel):
    """Study Bible (nwtsty) media browser built with ModernTtk."""

    def __init__(self, parent: tk.Misc, media: MediaManager) -> None:
        super().__init__(parent)
        self.media = media
        self.store = StudyBibleStore(media.library)
        self.study: StudyBible | None = None
        self.selected: dict[str, StudyMediaItem] = {}
        _prep_dialog(self, parent, "Add media from the Study Bible", "780x560")

        self.body = mtk.Frame(self, surface_role="bg")
        self.body.pack(fill="both", expand=True, padx=16, pady=14)

        installed = self.store.installed()
        if installed is not None:
            self.study = installed
            self._build_browser()
        else:
            self._build_download()

    def _build_download(self) -> None:
        for c in self.body.winfo_children():
            c.destroy()
        card = mtk.Card(self.body, title="Study Bible Media (nwtsty)", subtitle="Downloads ~120 MB once from jw.org into SignalWin’s library.", padding=18)
        card.pack(fill="x", pady=20)
        lbl = mtk.Label(card.body, text="Ready to download.", muted=True, surface_role="surface")
        lbl.pack(anchor="w", pady=(0, 8))
        pb = mtk.ProgressBar(card.body, value=0.0, show_percent=True, width=520)
        pb.pack(fill="x", pady=(0, 12))

        def _start() -> None:
            btn.configure_button(state="disabled")

            def _w() -> None:
                try:
                    sb = self.store.download_and_install(
                        progress=lambda m, f: safe_after(
                            self, lambda mm=m, ff=f: (lbl.configure(text=mm), pb.set(ff * 100.0)) if lbl.winfo_exists() else None
                        )
                    )
                    self.study = sb
                    safe_after(self, self._build_browser)
                except Exception as exc:
                    err_msg = str(exc)
                    safe_after(
                        self,
                        lambda m=err_msg: (lbl.configure(text=f"Error: {m}"), btn.configure_button(state="normal")) if lbl.winfo_exists() else None,
                    )

            threading.Thread(target=_w, daemon=True).start()

        btn = mtk.Button(card.body, text="Download Study Bible", icon="cloud_download", bootstyle="primary-pill", height=34, command=_start)
        btn.pack(anchor="w")

    def _build_browser(self) -> None:
        for c in self.body.winfo_children():
            c.destroy()
        assert self.study is not None
        mtk.Label(self.body, text="Study Bible Media", bold=True, font_size_delta=3, surface_role="bg").pack(anchor="w", pady=(0, 8))

        top = mtk.Frame(self.body, surface_role="bg")
        top.pack(fill="x", pady=(0, 10))
        books_with = self.study.books_with_media()
        book_list = [b for b in BIBLE_BOOKS if b.id in books_with]
        book_names = [b.name for b in book_list]

        mtk.Label(top, text="Book:", surface_role="bg").pack(side="left", padx=(0, 6))
        self.bcombo = mtk.Combobox(top, values=book_names, default=book_names[0] if book_names else "", width=220)
        self.bcombo.pack(side="left", padx=(0, 14))
        mtk.Label(top, text="Chapter:", surface_role="bg").pack(side="left", padx=(0, 6))
        self.ccombo = mtk.Combobox(top, values=["Intro"], default="Intro", width=110)
        self.ccombo.pack(side="left")

        self.scroll = mtk.ScrollableFrame(self.body, surface_role="surface", padding=10)
        self.scroll.pack(fill="both", expand=True)

        foot = mtk.Frame(self.body, surface_role="bg")
        foot.pack(fill="x", pady=(10, 0))
        self.add_btn = mtk.Button(foot, text="Add", icon="plus", bootstyle="primary-pill", height=32, command=self._commit)
        self.add_btn.pack(side="right")
        mtk.Button(foot, text="Cancel", icon="close", bootstyle="danger-outline", height=32, command=self.destroy).pack(side="right", padx=(0, 8))

        def _on_book(bname: str) -> None:
            if bname not in book_names:
                return
            book = book_list[book_names.index(bname)]
            chs = sorted(self.study.chapters_with_media(book.id))
            ch_strs = ["Intro" if c == 0 else str(c) for c in chs]
            self.ccombo.set_values(ch_strs)
            self.ccombo.set(ch_strs[0] if ch_strs else "")
            if chs:
                _show_items(book.id, chs[0])

        def _on_chap(cstr: str) -> None:
            bname = self.bcombo.get()
            if bname not in book_names or not cstr:
                return
            book = book_list[book_names.index(bname)]
            ch = 0 if cstr == "Intro" else int(cstr)
            _show_items(book.id, ch)

        def _show_items(bid: int, ch: int) -> None:
            for child in self.scroll.body.winfo_children():
                child.destroy()
            for item in self.study.by_chapter.get((bid, ch), []):
                tag = "[Video] " if item.is_video else "[Image] "
                cb = mtk.Checkbox(self.scroll.body, text=f"{tag}{item.title}", bootstyle="primary", command=lambda it=item: self._toggle(it))
                cb.set(item.id in self.selected)
                cb.pack(anchor="w", pady=4)

        self.bcombo._command = _on_book
        self.ccombo._command = _on_chap
        if book_names:
            _on_book(book_names[0])

    def _toggle(self, item: StudyMediaItem) -> None:
        if item.id in self.selected:
            self.selected.pop(item.id, None)
        else:
            self.selected[item.id] = item
        n = len(self.selected)
        self.add_btn.configure_button(text=f"Add ({n})" if n else "Add")

    def _commit(self) -> None:
        cues = [c for it in self.selected.values() if (c := StudyBible.cue_for(it, self.media.library.videos_folder))]
        if cues:
            self.media.add_cues(cues)
        self.destroy()


class BibleVerseDialog(tk.Toplevel):
    """Make a 1920x1080 Bible verse picture with live preview (ModernTtk)."""

    def __init__(self, parent: tk.Misc, media: MediaManager) -> None:
        super().__init__(parent)
        self.media = media
        self.store = BibleTextStore(media.library)
        self.bible: BibleText | None = None
        self.style = VerseStyle()
        self.selected_verses: set[int] = set()
        self.current_verses: list[tuple[int, str]] = []
        self._preview_photo: ImageTk.PhotoImage | None = None
        _prep_dialog(self, parent, "Make a Bible Verse Picture", "1040x680")
        self.minsize(980, 640)

        self.body = mtk.Frame(self, surface_role="bg")
        self.body.pack(fill="both", expand=True, padx=16, pady=14)

        installed = self.store.installed()
        if installed is not None:
            self.bible = installed
            self._build_editor()
        else:
            self._build_download()

    def _build_download(self) -> None:
        for c in self.body.winfo_children():
            c.destroy()
        card = mtk.Card(self.body, title="New World Translation Bible Text", subtitle="Downloads ~15 MB EPUB once from jw.org.", padding=18)
        card.pack(fill="x", pady=20)
        lbl = mtk.Label(card.body, text="Ready.", muted=True, surface_role="surface")
        lbl.pack(anchor="w", pady=(0, 8))
        pb = mtk.ProgressBar(card.body, value=0.0, show_percent=True, width=520)
        pb.pack(fill="x", pady=(0, 12))

        def _start() -> None:
            btn.configure_button(state="disabled")

            def _w() -> None:
                try:
                    bt = self.store.download_and_install(
                        progress=lambda m, f: safe_after(
                            self, lambda mm=m, ff=f: (lbl.configure(text=mm), pb.set(ff * 100.0)) if lbl.winfo_exists() else None
                        )
                    )
                    self.bible = bt
                    safe_after(self, self._build_editor)
                except Exception as exc:
                    err_msg = str(exc)
                    safe_after(
                        self,
                        lambda m=err_msg: (lbl.configure(text=f"Error: {m}"), btn.configure_button(state="normal")) if lbl.winfo_exists() else None,
                    )

            threading.Thread(target=_w, daemon=True).start()

        btn = mtk.Button(card.body, text="Download Bible Text", icon="cloud_download", bootstyle="primary-pill", height=34, command=_start)
        btn.pack(anchor="w")

    def _build_editor(self) -> None:
        for c in self.body.winfo_children():
            c.destroy()
        assert self.bible is not None

        split = mtk.Frame(self.body, surface_role="bg")
        split.pack(fill="both", expand=True)
        left = mtk.Frame(split, surface_role="bg")
        left.pack(side="left", fill="both", expand=True, padx=(0, 14))
        right = mtk.Frame(split, surface_role="bg")
        right.pack(side="right", fill="y")

        top = mtk.Frame(left, surface_role="bg")
        top.pack(fill="x", pady=(0, 8))
        book_names = [b.name for b in BIBLE_BOOKS]
        self.book_cb = mtk.Combobox(top, values=book_names, default=book_names[0], width=200)
        self.book_cb.pack(side="left", padx=(0, 8))
        self.chap_cb = mtk.Combobox(top, values=["1"], default="1", width=85)
        self.chap_cb.pack(side="left", padx=(0, 12))
        mtk.Button(top, text="All", icon="check_all", bootstyle="primary-subtle", height=30, padx=10, command=self._sel_all).pack(side="right", padx=(4, 0))
        mtk.Button(top, text="None", icon="close", bootstyle="primary-ghost", height=30, padx=10, command=self._sel_none).pack(side="right")

        self.vscroll = mtk.ScrollableFrame(left, surface_role="surface", padding=6)
        self.vscroll.configure(height=180)
        self.vscroll.pack_propagate(False)
        self.vscroll.pack(fill="x", pady=(0, 10))

        # Design card
        dcard = mtk.Card(left, title="Design", padding=12)
        dcard.pack(fill="x", pady=(0, 8))

        mtk.SegmentedButton(
            dcard.body,
            values=tuple(t.value for t in VerseTheme),
            default=self.style.theme.value,
            pill=True,
            height=28,
            command=lambda v: (
                setattr(self.style, "background_kind", BackgroundKind.THEME),
                setattr(self.style, "theme", VerseTheme(v)),
                self._render_preview(),
            ),
        ).pack(anchor="w", pady=(0, 6))

        ph_r = mtk.Frame(dcard.body, surface_role="surface")
        ph_r.pack(fill="x", pady=(0, 6))
        mtk.Button(ph_r, text="Color…", icon="palette", bootstyle="primary-outline", height=28, padx=10, command=self._pick_color).pack(side="left", padx=(0, 6))
        for p in built_in_backgrounds():
            mtk.Button(
                ph_r,
                text=p.stem,
                icon="image",
                bootstyle="primary-subtle",
                height=28,
                padx=10,
                command=lambda path=p: (
                    setattr(self.style, "background_kind", BackgroundKind.PHOTO),
                    setattr(self.style, "photo_path", path),
                    self._render_preview(),
                ),
            ).pack(side="left", padx=(0, 6))
        mtk.Button(ph_r, text="Photo…", icon="image_plus", bootstyle="primary-outline", height=28, padx=10, command=self._pick_photo).pack(side="left")

        mtk.SegmentedButton(
            dcard.body,
            values=tuple(f.value for f in VerseTypeface),
            default=self.style.typeface.value,
            pill=True,
            height=28,
            command=lambda v: (setattr(self.style, "typeface", VerseTypeface(v)), self._render_preview()),
        ).pack(anchor="w", pady=(0, 6))

        mtk.Slider(
            dcard.body,
            from_=40,
            to=100,
            value=100,
            show_value=True,
            height=26,
            command=lambda v: (setattr(self.style, "text_size", v / 100.0), self._render_preview()),
        ).pack(fill="x", pady=(0, 4))

        tr = mtk.Frame(dcard.body, surface_role="surface")
        tr.pack(fill="x")
        sw_num = mtk.Switch(tr, text="Verse numbers", bootstyle="primary")
        sw_num.set(True)
        sw_num._command = lambda: (setattr(self.style, "show_verse_numbers", bool(sw_num.get())), self._render_preview())
        sw_num.pack(side="left", padx=(0, 14))
        sw_ref = mtk.Switch(tr, text="Reference", bootstyle="primary")
        sw_ref.set(True)
        sw_ref._command = lambda: (setattr(self.style, "show_reference", bool(sw_ref.get())), self._render_preview())
        sw_ref.pack(side="left")

        self.sw_sep = mtk.Switch(left, text="A separate picture for each verse", bootstyle="primary")
        self.sw_sep.pack(anchor="w", pady=(2, 0))

        # Right live preview
        pcard = mtk.Card(right, title="Live Preview (16:9)", padding=12)
        pcard.pack(fill="x")
        self.preview_lbl = tk.Label(pcard.body, bg="#000000", bd=0)
        self.preview_lbl.pack()

        foot = mtk.Frame(self.body, surface_role="bg")
        foot.pack(fill="x", pady=(10, 0))
        mtk.Button(foot, text="Add to Cue List", icon="plus", bootstyle="primary-pill", height=34, command=self._commit).pack(side="right")
        mtk.Button(foot, text="Cancel", icon="close", bootstyle="danger-outline", height=34, command=self.destroy).pack(side="right", padx=(0, 8))

        self.book_cb._command = lambda _: self._on_book()
        self.chap_cb._command = lambda _: self._on_chap()
        self._on_book()

    def _pick_color(self) -> None:
        res = colorchooser.askcolor(parent=self)
        if res and res[0]:
            self.style.background_kind = BackgroundKind.COLOR
            self.style.color_rgb = (int(res[0][0]), int(res[0][1]), int(res[0][2]))
            self._render_preview()

    def _pick_photo(self) -> None:
        f = filedialog.askopenfilename(parent=self, filetypes=[("Images", "*.jpg *.jpeg *.png *.webp")])
        if f:
            self.style.background_kind = BackgroundKind.PHOTO
            self.style.photo_path = Path(f)
            self._render_preview()

    def _cur_book(self):
        name = self.book_cb.get()
        return next((b for b in BIBLE_BOOKS if b.name == name), BIBLE_BOOKS[0])

    def _on_book(self) -> None:
        book = self._cur_book()
        self.chap_cb.set_values([str(i) for i in range(1, book.chapters + 1)])
        self.chap_cb.set("1")
        self._on_chap()

    def _on_chap(self) -> None:
        assert self.bible is not None
        book = self._cur_book()
        chap = int(self.chap_cb.get() or "1")
        self.current_verses = self.bible.verses(book.id, chap)
        self.selected_verses = {self.current_verses[0][0]} if self.current_verses else set()
        self._render_verses()
        self._render_preview()

    def _render_verses(self) -> None:
        for c in self.vscroll.body.winfo_children():
            c.destroy()
        cols = 9
        for col in range(cols):
            self.vscroll.body.columnconfigure(col, weight=1, uniform="vbtn")
        for idx, (vn, _t) in enumerate(self.current_verses):
            r, col = divmod(idx, cols)
            sel = vn in self.selected_verses
            mtk.Button(
                self.vscroll.body,
                text=str(vn),
                bootstyle="primary" if sel else "secondary-subtle",
                width=45,
                height=28,
                padx=2,
                command=lambda n=vn: self._toggle_v(n),
            ).grid(row=r, column=col, sticky="ew", padx=2, pady=2)

    def _toggle_v(self, vn: int) -> None:
        if vn in self.selected_verses:
            self.selected_verses.discard(vn)
        else:
            self.selected_verses.add(vn)
        safe_after(self, lambda: (self._render_verses(), self._render_preview()))

    def _sel_all(self) -> None:
        self.selected_verses = {v for v, _ in self.current_verses}
        self._render_verses()
        self._render_preview()

    def _sel_none(self) -> None:
        self.selected_verses.clear()
        self._render_verses()
        self._render_preview()

    def _chosen(self) -> tuple[str, int, list[tuple[int, str]]]:
        b = self._cur_book()
        ch = int(self.chap_cb.get() or "1")
        return (b.name, ch, [(v, t) for v, t in self.current_verses if v in self.selected_verses])

    def _render_preview(self) -> None:
        bname, ch, chosen = self._chosen()
        if not chosen:
            chosen = [(1, "Select verses on the left.")]
            ref = ""
        else:
            ref = format_reference(bname, ch, [v for v, _ in chosen])
        im = VerseImage.render(chosen, ref, self.style, size=(448, 252))
        self._preview_photo = ImageTk.PhotoImage(im)
        self.preview_lbl.configure(image=self._preview_photo)

    def _commit(self) -> None:
        bname, ch, chosen = self._chosen()
        if not chosen:
            return
        folder = self.media.library.media_folder
        written: list[Path] = []
        cues: list[MediaItem] = []
        try:
            groups = [[x] for x in chosen] if self.sw_sep.get() else [chosen]
            for grp in groups:
                ref = format_reference(bname, ch, [v for v, _ in grp])
                img = VerseImage.render(grp, ref, self.style, size=(1920, 1080))
                path = VerseImage.write(img, folder, ref)
                written.append(path)
                cues.append(MediaItem(name=ref, path=path, type=MediaType.IMAGE, source=MediaItem.VERSE_PICTURE_SOURCE))
            self.media.add_cues(cues)
            self.destroy()
        except Exception as exc:
            for p in written:
                p.unlink(missing_ok=True)
            mtk.Toast.show(self, "Error", str(exc), bootstyle="danger")


class BibleAudioDialog(tk.Toplevel):
    """Bible audio recording picker with optional synchronized verse slides (ModernTtk)."""

    def __init__(self, parent: tk.Misc, media: MediaManager) -> None:
        super().__init__(parent)
        self.media = media
        self.markers: list[VerseMarker] = []
        self.selected_verses: set[int] = set()
        self.style = VerseStyle()
        _prep_dialog(self, parent, "Add Bible Audio Recordings", "760x540")

        root = mtk.Frame(self, surface_role="bg")
        root.pack(fill="both", expand=True, padx=16, pady=14)
        mtk.Label(root, text="Bible audio recording", bold=True, font_size_delta=3, surface_role="bg").pack(anchor="w")

        top = mtk.Frame(root, surface_role="bg")
        top.pack(fill="x", pady=8)
        book_names = [b.name for b in BIBLE_BOOKS]
        self.book_cb = mtk.Combobox(top, values=book_names, default=book_names[0], width=210)
        self.book_cb.pack(side="left", padx=(0, 8))
        self.chap_cb = mtk.Combobox(top, values=["1"], default="1", width=85)
        self.chap_cb.pack(side="left", padx=(0, 12))
        self.status_lbl = mtk.Label(top, text="", muted=True, surface_role="bg")
        self.status_lbl.pack(side="left")
        mtk.Button(top, text="All", icon="check_all", bootstyle="primary-subtle", height=30, padx=10, command=self._sel_all).pack(side="right", padx=(4, 0))
        mtk.Button(top, text="None", icon="close", bootstyle="primary-ghost", height=30, padx=10, command=self._sel_none).pack(side="right")

        self.vscroll = mtk.ScrollableFrame(root, surface_role="surface", padding=8)
        self.vscroll.pack(fill="both", expand=True, pady=(0, 10))

        self.sw_text = mtk.Switch(root, text="Show verse text on screen (creates synchronized 1080p slides)", bootstyle="primary")
        self.sw_text.pack(anchor="w", pady=(0, 6))

        opt = mtk.Frame(root, surface_role="bg")
        opt.pack(fill="x", pady=(0, 8))
        self.layout_cb = mtk.Combobox(opt, values=[l.value for l in SlideLayout], default=SlideLayout.FIT.value, width=230)
        self.layout_cb.pack(side="left", padx=(0, 10))
        self.read_cb = mtk.Combobox(opt, values=[r.value for r in SlideReadability], default=SlideReadability.MEDIUM.value, width=130)
        self.read_cb.pack(side="left")

        foot = mtk.Frame(root, surface_role="bg")
        foot.pack(fill="x", pady=(6, 0))
        self.add_btn = mtk.Button(foot, text="Add", icon="plus", bootstyle="primary-pill", height=34, state="disabled", command=self._commit)
        self.add_btn.pack(side="right")
        mtk.Button(foot, text="Cancel", icon="close", bootstyle="danger-outline", height=34, command=self.destroy).pack(side="right", padx=(0, 8))

        self.book_cb._command = lambda _: self._on_book()
        self.chap_cb._command = lambda _: self._on_chap()
        self._on_book()

    def _cur_book(self):
        name = self.book_cb.get()
        return next((b for b in BIBLE_BOOKS if b.name == name), BIBLE_BOOKS[0])

    def _on_book(self) -> None:
        b = self._cur_book()
        self.chap_cb.set_values([str(i) for i in range(1, b.chapters + 1)])
        self.chap_cb.set("1")
        self._on_chap()

    def _on_chap(self) -> None:
        b = self._cur_book()
        ch = int(self.chap_cb.get() or "1")
        self.status_lbl.configure(text="Loading verse markers…")
        self.markers = []
        self.selected_verses.clear()
        self._render_v()

        def _w() -> None:
            try:
                ms = JWBibleAudio.fetch_markers(b.id, ch)
                safe_after(self, lambda m=ms: self._on_markers(m, None))
            except Exception as exc:
                err_msg = str(exc)
                safe_after(self, lambda m=err_msg: self._on_markers([], m))

        threading.Thread(target=_w, daemon=True).start()

    def _on_markers(self, ms: list[VerseMarker], err: str | None) -> None:
        if not self.winfo_exists():
            return
        self.markers = ms
        self.status_lbl.configure(text=f"Error: {err}" if err else f"{len(ms)} verses")
        self._render_v()

    def _render_v(self) -> None:
        for c in self.vscroll.body.winfo_children():
            c.destroy()
        cols = 10
        for idx, m in enumerate(self.markers):
            r, col = divmod(idx, cols)
            sel = m.verse in self.selected_verses
            mtk.Button(
                self.vscroll.body,
                text=str(m.verse),
                bootstyle="primary" if sel else "secondary-subtle",
                width=46,
                height=28,
                padx=2,
                command=lambda v=m.verse: self._toggle(v),
            ).grid(row=r, column=col, padx=2, pady=2)
        n = len(JWBibleAudio.runs(self.selected_verses))
        self.add_btn.configure_button(text=f"Add ({n})" if n else "Add", state="normal" if n else "disabled")

    def _toggle(self, v: int) -> None:
        if v in self.selected_verses:
            self.selected_verses.discard(v)
        else:
            self.selected_verses.add(v)
        safe_after(self, self._render_v)

    def _sel_all(self) -> None:
        self.selected_verses = {m.verse for m in self.markers}
        self._render_v()

    def _sel_none(self) -> None:
        self.selected_verses.clear()
        self._render_v()

    def _commit(self) -> None:
        if not self.selected_verses:
            return
        b = self._cur_book()
        ch = int(self.chap_cb.get() or "1")
        show_text = bool(self.sw_text.get())
        layout = SlideLayout(self.layout_cb.get())
        readability = SlideReadability(self.read_cb.get())
        self.add_btn.configure_button(state="disabled")
        self.status_lbl.configure(text="Building cues…")

        def _w() -> None:
            try:
                bt = BibleTextStore(self.media.library).download_and_install() if show_text else None
                pick = ReadingPick(
                    book=b.id,
                    chapter=ch,
                    verses=set(self.selected_verses),
                    markers=self.markers,
                    show_text=show_text,
                    style=self.style,
                    layout=layout,
                    readability=readability,
                )
                cues = build_reading_cues(
                    [pick],
                    verse_lookup=(lambda bk, cp: dict(bt.verses(bk, cp))) if bt else (lambda _bk, _cp: {}),
                    out_folder=self.media.library.media_folder,
                    videos_folder=self.media.library.videos_folder,
                )
                safe_after(self, lambda c=cues: (self.media.add_cues(c, apply_defaults=False), self.destroy()))
            except Exception as exc:
                err_msg = str(exc)
                safe_after(
                    self,
                    lambda m=err_msg: (
                        mtk.Toast.show(self, "Error", m, bootstyle="danger"),
                        self.add_btn.configure_button(state="normal"),
                    ),
                )

        threading.Thread(target=_w, daemon=True).start()


class JWImportDialog(tk.Toplevel):
    """JWPUB publication article/media selector (ModernTtk)."""

    def __init__(self, parent: tk.Misc, media: MediaManager, pub: JWPublication) -> None:
        super().__init__(parent)
        self.media = media
        self.pub = pub
        _prep_dialog(self, parent, pub.title, "540x540")

        self.art_cbs: dict[int, mtk.Checkbox] = {}
        root = mtk.Frame(self, surface_role="bg")
        root.pack(fill="both", expand=True, padx=16, pady=14)
        mtk.Label(root, text=pub.title, bold=True, font_size_delta=3, surface_role="bg").pack(anchor="w")
        mtk.Label(root, text="Choose what to add to your cue list.", muted=True, surface_role="bg").pack(anchor="w", pady=(2, 8))

        bar = mtk.Frame(root, surface_role="bg")
        bar.pack(fill="x", pady=(0, 8))
        mtk.Button(bar, text="Select all", icon="check_all", bootstyle="primary-subtle", height=28, command=lambda: [cb.set(True) for cb in self.art_cbs.values()]).pack(side="left", padx=(0, 6))
        mtk.Button(bar, text="Select none", icon="close", bootstyle="primary-ghost", height=28, command=lambda: [cb.set(False) for cb in self.art_cbs.values()]).pack(side="left")

        scroll = mtk.ScrollableFrame(root, surface_role="surface", padding=10)
        scroll.pack(fill="both", expand=True)
        for art in pub.articles:
            cb = mtk.Checkbox(scroll.body, text=f"{art.title}  ({art.picture_count} pic, {art.video_count} vid)", bootstyle="primary")
            cb.set(True)
            cb.pack(anchor="w", pady=3)
            self.art_cbs[art.id] = cb

        self.sw_dec = mtk.Switch(root, text="Include covers and thumbnails", bootstyle="primary")
        self.sw_dec.pack(anchor="w", pady=(8, 3))
        self.sw_vid = mtk.Switch(root, text="Include videos (downloaded from jw.org)", bootstyle="primary")
        self.sw_vid.set(True)
        self.sw_vid.pack(anchor="w", pady=(0, 8))

        foot = mtk.Frame(root, surface_role="bg")
        foot.pack(fill="x")
        mtk.Button(foot, text="Import", icon="import_icon", bootstyle="primary-pill", height=34, command=self._commit).pack(side="right")
        mtk.Button(foot, text="Cancel", icon="close", bootstyle="danger-outline", height=34, command=self.destroy).pack(side="right", padx=(0, 8))

    def _commit(self) -> None:
        opts = JWImportOptions(
            article_ids={aid for aid, cb in self.art_cbs.items() if cb.get()},
            include_decorative_images=bool(self.sw_dec.get()),
            include_videos=bool(self.sw_vid.get()),
        )
        cues = JWPubImporter.cues(self.pub, opts, self.media.library.videos_folder)
        if cues:
            self.media.add_cues(cues)
        self.destroy()


class PlaylistImportDialog(tk.Toplevel):
    """JW Library playlist item selector (ModernTtk)."""

    def __init__(self, parent: tk.Misc, media: MediaManager, result: PlaylistImportResult) -> None:
        super().__init__(parent)
        self.media = media
        self.result = result
        _prep_dialog(self, parent, result.name, "520x480")

        self.items: list[tuple[MediaItem, mtk.Checkbox]] = []
        root = mtk.Frame(self, surface_role="bg")
        root.pack(fill="both", expand=True, padx=16, pady=14)
        mtk.Label(root, text=result.name, bold=True, font_size_delta=3, surface_role="bg").pack(anchor="w")
        mtk.Label(root, text="Choose what to add to your cue list.", muted=True, surface_role="bg").pack(anchor="w", pady=(2, 8))

        scroll = mtk.ScrollableFrame(root, surface_role="surface", padding=10)
        scroll.pack(fill="both", expand=True)
        for cue in result.cues:
            suffix = " · Downloads from jw.org" if cue.needs_download else ""
            cb = mtk.Checkbox(scroll.body, text=f"{cue.name}{suffix}", bootstyle="primary")
            cb.set(True)
            cb.pack(anchor="w", pady=3)
            self.items.append((cue, cb))

        foot = mtk.Frame(root, surface_role="bg")
        foot.pack(fill="x", pady=(10, 0))
        mtk.Button(foot, text="Add", icon="plus", bootstyle="primary-pill", height=34, command=self._commit).pack(side="right")
        mtk.Button(foot, text="Cancel", icon="close", bootstyle="danger-outline", height=34, command=self.destroy).pack(side="right", padx=(0, 8))

    def _commit(self) -> None:
        chosen = [c for c, cb in self.items if cb.get()]
        if chosen:
            self.media.add_cues(chosen)
        self.destroy()
