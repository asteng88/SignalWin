"""MeetingsTab — JW Mode weekly Meetings tab (Our Christian Life & Ministry + Weekend Meeting)."""

from __future__ import annotations

import datetime
import threading
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog
from typing import Callable

import modernttk as mtk
from modernttk.utils import blend_colors, create_checkbox_image, create_rounded_rect_image

from ..core.media_library import LibraryBusyError, LibraryUse
from ..core.media_manager import MediaManager
from ..core.settings_store import reveal_in_explorer
from ..jw.importers import JWPlaylistImporter
from ..jw.media_client import JWMediaClient
from ..jw.meetings import (
    GoverningBodyUpdate,
    JWMeetingsFetcher,
    MeetingKind,
    MeetingMediaItem,
    SpeakerMediaEntry,
    WeeklyMeetingsBundle,
    build_midweek_cues,
    build_weekend_cues,
    fetch_governing_body_updates,
    find_local_video_for_remote,
    format_song_label,
    format_week_label,
    monday_of_week,
)
from ..jw.songs_and_videos import JWSongs, SongbookDownloadManager, VideoDownloadManager
from ..models.media_item import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from .meeting_sections import (
    SECTIONS,
    MeetingSectionStyle,
    get_section_badge_photo,
    section_for_midweek_label,
)
from .theme import apply_windows_titlebar, install_smooth_resize, palette
from .widgets import DownloadingIndicator, safe_after

_NO_SONG_LABEL = "None (no opening song)"


def _ellipsize_px(text: str, fnt: tkfont.Font, max_w: int) -> str:
    if max_w <= 20 or fnt.measure(text) <= max_w:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fnt.measure(text[:mid] + "…") <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + "…") if lo > 0 else "…"


class _MeetingSectionBanner(tk.Canvas):
    """Compact colored JW Meeting section header banner with official workbook graphic."""

    BANNER_H = 30

    def __init__(
        self,
        parent: tk.Misc,
        section: MeetingSectionStyle,
        *,
        surface_role: str = "surface",
    ) -> None:
        p = palette()
        bg = getattr(p, surface_role, p.surface)
        super().__init__(parent, height=self.BANNER_H, bd=0, highlightthickness=0, bg=bg)
        self.section = section
        self._surface_role = surface_role
        self._last_w = 0
        self._cfg_job: str | None = None
        self._img_refs: list[object] = []
        self._font = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        self.bind("<Configure>", self._on_configure)
        self._redraw()

    def _on_configure(self, event: tk.Event) -> None:
        if event.width != self._last_w and event.width > 40 and self._cfg_job is None:
            try:
                self._cfg_job = self.after_idle(self._flush_configure)
            except tk.TclError:
                self._cfg_job = None

    def _flush_configure(self) -> None:
        self._cfg_job = None
        if self.winfo_exists() and self.winfo_width() != self._last_w:
            self._redraw()

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        p = palette()
        dark = p.mode == "dark"
        parent_bg = getattr(p, self._surface_role, p.surface)
        self.configure(bg=parent_bg)
        self.delete("all")
        self._img_refs.clear()

        w = max(self.winfo_width(), 200)
        h = self.BANNER_H
        self._last_w = w
        sec = self.section
        fill = blend_colors(parent_bg, sec.badge_bg, 0.17 if dark else 0.10)
        bdr = blend_colors(p.border, sec.badge_bg, 0.50 if dark else 0.38)
        bg_img = create_rounded_rect_image(w, h, 7, fill_hex=fill, border_hex=bdr, border_width=1, bg_hex=parent_bg)
        self._img_refs.append(bg_img)
        self.create_image(0, 0, image=bg_img, anchor="nw")

        bar = create_rounded_rect_image(4, h - 8, 2, fill_hex=sec.badge_bg, bg_hex=fill)
        self._img_refs.append(bar)
        self.create_image(5, 4, image=bar, anchor="nw")

        ico = get_section_badge_photo(self, sec, size=20, bg_hex=fill)
        self._img_refs.append(ico)
        self.create_image(14, (h - 20) // 2, image=ico, anchor="nw")

        txt_col = sec.text_dark if dark else sec.text_light
        title_txt = _ellipsize_px(sec.title, self._font, max(40, w - 50))
        self.create_text(42, h // 2, text=title_txt, fill=txt_col, font=self._font, anchor="w")


class _MeetingItemsCanvas(tk.Canvas):
    """Single-HWND anti-aliased interactive list of grouped JW Meeting sections & media items.

    Replaces ~60-80 individual Win32 child HWNDs per meeting card with 1 Canvas so
    window drag-resizing stays smooth while rendering official colored workbook sections,
    graphics, checkboxes, green/blue saved pills, and GB Update remove buttons.
    """

    SEC_H = 30
    ROW_H = 30
    SEC_GAP = 8

    def __init__(
        self,
        parent: tk.Misc,
        items: list[MeetingMediaItem],
        *,
        songs_folder: Path,
        videos_folder: Path,
        grouped: bool = True,
        compact: bool = False,
        active_dl_doc_id: int | None = None,
        on_remove: Callable[[MeetingMediaItem], None] | None = None,
    ) -> None:
        p = palette()
        super().__init__(parent, bg=p.surface, bd=0, highlightthickness=0, cursor="hand2")
        self.items = items
        self.songs_folder = songs_folder
        self.videos_folder = videos_folder
        self.grouped = grouped
        self.compact = compact
        self.active_dl_doc_id = active_dl_doc_id
        self._on_remove = on_remove

        self._saved_songs: set[int] = JWSongs.downloaded_song_numbers(songs_folder)
        self._saved_video_ids: set[int] = set()
        self._refresh_saved_sets()

        self._hover_row: int | None = None
        self._row_hits: list[tuple[int, int, int, MeetingMediaItem, tuple[int, int, int, int] | None]] = []
        self._last_w: int = 0
        self._cfg_job: str | None = None
        self._img_refs: list[object] = []

        self._font_sec = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        self._font_pill = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        self._font_title = tkfont.Font(family="Segoe UI", size=9)
        self._font_sub = tkfont.Font(family="Segoe UI", size=8)

        self._layout: list[tuple[str, int, int, object]] = []
        self._compute_layout()

        self.bind("<Configure>", self._on_configure)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self._redraw()

    def _refresh_saved_sets(self) -> None:
        self._saved_songs = JWSongs.downloaded_song_numbers(self.songs_folder)
        saved_vids: set[int] = set()
        for it in self.items:
            if it.kind == "video" and it.remote_video is not None:
                if find_local_video_for_remote(it.remote_video, self.videos_folder) is not None:
                    saved_vids.add(id(it))
        self._saved_video_ids = saved_vids

    def update_saved_states(self) -> None:
        if not self.winfo_exists():
            return
        self._refresh_saved_sets()
        self._redraw()

    def _compute_layout(self) -> None:
        self._layout.clear()
        y = 0
        prev_sec_key: str | None = None
        for idx, item in enumerate(self.items, start=1):
            if self.grouped:
                sec = section_for_midweek_label(item.section)
                if sec.key != prev_sec_key:
                    if y > 0:
                        y += self.SEC_GAP
                    self._layout.append(("section", y, self.SEC_H, sec))
                    y += self.SEC_H + 4
                    prev_sec_key = sec.key
            self._layout.append(("row", y, self.ROW_H, (idx, item)))
            y += self.ROW_H + 2
        total_h = max(32, y)
        self.configure(height=total_h)

    def _on_configure(self, event: tk.Event) -> None:
        if event.width != self._last_w and event.width > 40 and self._cfg_job is None:
            try:
                self._cfg_job = self.after_idle(self._flush_configure)
            except tk.TclError:
                self._cfg_job = None

    def _flush_configure(self) -> None:
        self._cfg_job = None
        if self.winfo_exists() and self.winfo_width() != self._last_w:
            self._redraw()

    def _row_at(self, y: int) -> int | None:
        for i, (y0, y1, _idx, _item, _rm) in enumerate(self._row_hits):
            if y0 <= y <= y1:
                return i
        return None

    def _on_motion(self, event: tk.Event) -> None:
        r = self._row_at(event.y)
        if r != self._hover_row:
            self._hover_row = r
            self._redraw()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._hover_row is not None:
            self._hover_row = None
            self._redraw()

    def _on_click(self, event: tk.Event) -> None:
        r = self._row_at(event.y)
        if r is None:
            return
        _y0, _y1, _idx, item, rm_rect = self._row_hits[r]
        if rm_rect is not None and rm_rect[0] <= event.x <= rm_rect[2] and rm_rect[1] <= event.y <= rm_rect[3]:
            if self._on_remove is not None:
                self._on_remove(item)
            return
        item.included = not item.included
        self._redraw()

    def _pill_colors(self, role: str, dark: bool) -> tuple[str, str, str]:
        p = palette()
        accent = p.role_color(role)
        fill = blend_colors(p.surface, accent, 0.20 if dark else 0.12)
        bdr = blend_colors(p.surface, accent, 0.62 if dark else 0.45)
        txt = accent
        return (fill, bdr, txt)

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        p = palette()
        dark = p.mode == "dark"
        surf = p.surface
        self.configure(bg=surf)
        self.delete("all")
        self._img_refs.clear()
        self._row_hits.clear()

        w = max(self.winfo_width(), 320)
        self._last_w = w

        row_counter = 0
        for kind, y, h, payload in self._layout:
            if kind == "section":
                sec: MeetingSectionStyle = payload  # type: ignore[assignment]
                fill = blend_colors(surf, sec.badge_bg, 0.16 if dark else 0.09)
                bdr = blend_colors(p.border, sec.badge_bg, 0.48 if dark else 0.36)
                bg_img = create_rounded_rect_image(w, h, 7, fill_hex=fill, border_hex=bdr, border_width=1, bg_hex=surf)
                self._img_refs.append(bg_img)
                self.create_image(0, y, image=bg_img, anchor="nw")

                bar = create_rounded_rect_image(4, h - 8, 2, fill_hex=sec.badge_bg, bg_hex=fill)
                self._img_refs.append(bar)
                self.create_image(5, y + 4, image=bar, anchor="nw")

                ico = get_section_badge_photo(self, sec, size=20, bg_hex=fill)
                self._img_refs.append(ico)
                self.create_image(14, y + (h - 20) // 2, image=ico, anchor="nw")

                txt_col = sec.text_dark if dark else sec.text_light
                self.create_text(42, y + h // 2, text=sec.title, fill=txt_col, font=self._font_sec, anchor="w")
                continue

            idx, item = payload  # type: ignore[misc]
            is_hov = self._hover_row == row_counter
            row_bg = blend_colors(surf, p.fg if dark else p.primary, 0.05) if is_hov else surf
            if is_hov:
                h_img = create_rounded_rect_image(w, h, 6, fill_hex=row_bg, bg_hex=surf)
                self._img_refs.append(h_img)
                self.create_image(0, y, image=h_img, anchor="nw")

            cy = y + h // 2
            cx = 6

            # 1. Anti-aliased Checkbox
            chk_sz = 18
            if item.included:
                chk_img = create_checkbox_image(
                    chk_sz,
                    5,
                    p.primary,
                    p.primary,
                    border_width=1,
                    check_hex=p.role_text("primary"),
                    check_progress=1.0,
                    bg_hex=row_bg,
                )
            else:
                chk_img = create_checkbox_image(
                    chk_sz,
                    5,
                    p.input_bg,
                    p.border_strong,
                    border_width=1,
                    check_hex=None,
                    check_progress=0.0,
                    bg_hex=row_bg,
                )
            self._img_refs.append(chk_img)
            self.create_image(cx, cy - chk_sz // 2, image=chk_img, anchor="nw")
            cx += chk_sz + 8

            # 2. Pill badge (green if saved locally in Songs/Videos!)
            if item.kind == "song":
                is_saved = item.song_number is not None and item.song_number in self._saved_songs
                b_txt, b_role = ("Song", "success" if is_saved else "info")
            elif item.kind == "video" and item.remote_video is not None:
                if self.active_dl_doc_id is not None and item.remote_video.doc_id == self.active_dl_doc_id:
                    b_txt, b_role = ("Downloading", "warning")
                elif id(item) in self._saved_video_ids:
                    b_txt, b_role = ("Video", "success")
                else:
                    b_txt, b_role = ("Video", "primary")
            elif item.kind == "image":
                b_txt, b_role = ("Picture", "success")
            else:
                b_txt, b_role = ("Media", "primary")

            pw = max(48, self._font_pill.measure(b_txt) + 18)
            ph = 22
            p_fill, p_bdr, p_txt = self._pill_colors(b_role, dark)
            p_img = create_rounded_rect_image(pw, ph, ph // 2, fill_hex=p_fill, border_hex=p_bdr, border_width=1, bg_hex=row_bg)
            self._img_refs.append(p_img)
            self.create_image(cx, cy - ph // 2, image=p_img, anchor="nw")
            self.create_text(cx + pw // 2, cy, text=b_txt, fill=p_txt, font=self._font_pill, anchor="center")
            cx += pw + 10

            # 3. Right-side remove button for GB Update + subsection label
            right_x = w - 8
            rm_rect: tuple[int, int, int, int] | None = None
            if "GB Update" in item.section:
                rx1 = right_x
                rx0 = rx1 - 22
                ry0 = cy - 11
                ry1 = cy + 11
                rm_rect = (rx0, ry0, rx1, ry1)
                self.create_line(rx0 + 7, ry0 + 7, rx1 - 7, ry1 - 7, fill=p.danger, width=1.8, capstyle="round")
                self.create_line(rx1 - 7, ry0 + 7, rx0 + 7, ry1 - 7, fill=p.danger, width=1.8, capstyle="round")
                right_x = rx0 - 6

            show_sec = item.section if (not self.compact or item.kind == "song" or "GB Update" in item.section) else ""
            if show_sec:
                self.create_text(right_x, cy, text=show_sec, fill=p.fg_muted, font=self._font_sub, anchor="e")
                right_x -= self._font_sub.measure(show_sec) + 12

            # 4. Ellipsized numbered title
            avail_w = max(40, right_x - cx)
            title_txt = _ellipsize_px(f"{idx}. {item.title}", self._font_title, avail_w)
            t_col = p.fg if item.included else p.fg_muted
            self.create_text(cx, cy, text=title_txt, fill=t_col, font=self._font_title, anchor="w")

            self._row_hits.append((y, y + h, idx, item, rm_rect))
            row_counter += 1


class MeetingsTab(mtk.Frame):
    """Scrollable Meetings workspace shown inside BottomTabs whenever JW Mode is active."""

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        downloads: VideoDownloadManager | None = None,
        on_cues_created: Callable[[], None] | None = None,
        on_loading_changed: Callable[[bool], None] | None = None,
        initial_bundle: WeeklyMeetingsBundle | None = None,
        on_bundle_loaded: Callable[[WeeklyMeetingsBundle], None] | None = None,
    ) -> None:
        super().__init__(parent, surface_role="bg")
        self.media = media
        self.downloads = downloads
        self._on_cues_created = on_cues_created
        self._on_loading_changed = on_loading_changed
        self._on_bundle_loaded = on_bundle_loaded

        saved_kind = self.media.settings.get_str("meetings.kind", MeetingKind.MIDWEEK.value)
        try:
            self.active_kind: MeetingKind = MeetingKind(saved_kind)
        except ValueError:
            self.active_kind = MeetingKind.MIDWEEK

        self.week_start: datetime.date = initial_bundle.week_start if initial_bundle is not None else monday_of_week()
        self.bundle: WeeklyMeetingsBundle | None = initial_bundle
        self._loading: bool = False
        self._fetch_gen: int = 0
        self._fetch_result: tuple[int, WeeklyMeetingsBundle | None, str | None] | None = None
        self._poll_job: str | None = None
        self._status_msg: str = ""
        self._status_style: str = "info"
        self._replace_list: bool = False

        # Per-week Weekend Public Talk user selections (persisted to SettingsStore)
        self._opening_song: int | None = None
        self._speaker_media: list[SpeakerMediaEntry] = []
        self._load_week_state()

        # Governing Body Update dropdown & direct-to-Videos download state
        self._gb_updates: list[GoverningBodyUpdate] = []
        self._gb_updates_year: int | None = None
        self._gb_loading_list: bool = False
        self._gb_list_error: str | None = None
        self._gb_list_result: tuple[int, list[GoverningBodyUpdate] | None, str | None] | None = None
        self._gb_reopen_anchor: tuple[tk.Widget, MeetingKind] | None = None
        self._gb_dl_active: bool = False
        self._gb_dl_title: str = ""
        self._gb_dl_doc_id: int | None = None
        self._gb_dl_progress: float = 0.0
        self._gb_dl_cancel = threading.Event()
        self._gb_dl_finished: tuple[bool, str, str] | None = None
        self._gb_dl_indicator: DownloadingIndicator | None = None
        self._gb_last_pct_notified: int = -1

        self.scroll = mtk.ScrollableFrame(self, surface_role="bg", padding=8)
        self.scroll.pack(fill="both", expand=True)

        self.bind("<Destroy>", self._on_tab_destroy, add="+")
        self._items_canvases: list[_MeetingItemsCanvas] = []
        self._opening_song_badge: mtk.Badge | None = None
        self._pending_refresh = False
        self.refresh()

    # --- Per-week persistence for Weekend speaker song & media ---

    def _week_key(self) -> str:
        return self.week_start.isoformat()

    def _load_week_state(self) -> None:
        wk = self._week_key()
        raw_song = self.media.settings.get(f"meetings.weekend.{wk}.song")
        if isinstance(raw_song, int) and JWSongs.MIN_SONG <= raw_song <= JWSongs.MAX_SONG:
            self._opening_song = raw_song
        else:
            self._opening_song = None

        raw_entries = self.media.settings.get(f"meetings.weekend.{wk}.speaker_media")
        entries: list[SpeakerMediaEntry] = []
        if isinstance(raw_entries, list):
            for raw in raw_entries:
                parsed = SpeakerMediaEntry.from_saved(raw)
                if parsed is not None:
                    entries.append(parsed)
        self._speaker_media = entries

    def _save_week_state(self) -> None:
        wk = self._week_key()
        self.media.settings.set(f"meetings.weekend.{wk}.song", self._opening_song)
        self.media.settings.set(
            f"meetings.weekend.{wk}.speaker_media",
            [e.to_dict() for e in self._speaker_media],
        )

    # --- Fetching ---

    def ensure_loaded(self) -> None:
        """Auto-pull weekly meeting content from jw.org if not yet loaded for the selected week."""
        self._ensure_gb_updates_loaded()
        if self._loading:
            return
        if self.bundle is not None and self.bundle.week_start == self.week_start:
            return
        self.fetch_week(force_refresh=False)

    @property
    def is_loading(self) -> bool:
        return bool(self._loading or self._gb_dl_active)

    @property
    def loading_detail(self) -> str:
        if self._gb_dl_active:
            pct = int(round(self._gb_dl_progress * 100.0))
            return f"GB Update {pct}%" if pct > 0 else "GB Update"
        return "Meetings"

    def _notify_loading(self) -> None:
        if self._on_loading_changed is not None:
            try:
                self._on_loading_changed(self.is_loading)
            except Exception:
                pass

    def _on_tab_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        self._gb_dl_cancel.set()
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None

    def fetch_week(self, *, force_refresh: bool = False) -> None:
        self._fetch_gen += 1
        gen = self._fetch_gen
        target = self.week_start
        self._loading = True
        self._fetch_result = None
        self._status_msg = f"weekly meeting media for {format_week_label(target)} from jw.org"
        self._status_style = "info"
        self._notify_loading()
        self._defer_refresh()

        def _worker() -> None:
            try:
                bundle = JWMeetingsFetcher.fetch_week(
                    target,
                    self.media.library,
                    language="E",
                    force_refresh=force_refresh,
                )
                self._fetch_result = (gen, bundle, None)
            except Exception as exc:
                self._fetch_result = (gen, None, str(exc))

        threading.Thread(target=_worker, name="signalwin-jw-meetings", daemon=True).start()
        self._ensure_gb_updates_loaded(force_refresh=force_refresh)
        self._schedule_poll()

    def _ensure_gb_updates_loaded(
        self,
        *,
        force_refresh: bool = False,
        reopen_anchor: tuple[tk.Widget, MeetingKind] | None = None,
    ) -> None:
        target_year = self.week_start.year
        if reopen_anchor is not None:
            self._gb_reopen_anchor = reopen_anchor
        if self._gb_loading_list:
            self._schedule_poll()
            return
        if not force_refresh and self._gb_updates and self._gb_updates_year == target_year:
            return
        self._gb_loading_list = True
        self._gb_list_error = None
        self._gb_list_result = None

        def _worker() -> None:
            try:
                updates = fetch_governing_body_updates(
                    language="E",
                    target_year=target_year,
                    force_refresh=force_refresh,
                )
                self._gb_list_result = (target_year, updates, None)
            except Exception as exc:
                self._gb_list_result = (target_year, None, str(exc))

        threading.Thread(target=_worker, name="signalwin-jw-gb-updates", daemon=True).start()
        self._schedule_poll()

    def _schedule_poll(self) -> None:
        if self._poll_job is not None or not self.winfo_exists():
            return
        try:
            self._poll_job = self.after(60, self._poll_fetch)
        except tk.TclError:
            self._poll_job = None

    def _poll_fetch(self) -> None:
        self._poll_job = None
        if not self.winfo_exists():
            return

        # 1. Weekly meetings fetch completion
        res = self._fetch_result
        if res is not None:
            self._fetch_result = None
            gen, bundle, err = res
            if gen == self._fetch_gen:
                if err is not None:
                    self._on_fetch_failed(gen, err)
                elif bundle is not None:
                    self._on_fetch_done(gen, bundle)

        # 2. Governing Body Updates catalog fetch completion
        gb_res = self._gb_list_result
        if gb_res is not None:
            self._gb_list_result = None
            self._gb_loading_list = False
            yr, updates, err = gb_res
            if err is not None:
                self._gb_list_error = err
            elif updates is not None:
                self._gb_updates = updates
                self._gb_updates_year = yr
                self._gb_list_error = None
            reopen = self._gb_reopen_anchor
            self._gb_reopen_anchor = None
            if reopen is not None:
                anchor, target_kind = reopen
                if anchor.winfo_exists():
                    self._show_gb_update_menu(anchor, target_kind=target_kind)

        # 3. Governing Body Update video download progress / completion
        if self._gb_dl_active:
            pct = int(round(self._gb_dl_progress * 100.0))
            if self._gb_dl_indicator is not None and self._gb_dl_indicator.winfo_exists():
                detail = f"{self._gb_dl_title} ({pct}%)" if pct > 0 else f"{self._gb_dl_title}…"
                self._gb_dl_indicator.set_detail(detail)
            if pct != self._gb_last_pct_notified and (pct == 0 or pct >= 99 or abs(pct - self._gb_last_pct_notified) >= 2):
                self._gb_last_pct_notified = pct
                self._notify_loading()

        dl_fin = self._gb_dl_finished
        if dl_fin is not None:
            self._gb_dl_finished = None
            self._gb_dl_active = False
            self._gb_dl_doc_id = None
            self._gb_dl_title = ""
            self._gb_dl_progress = 0.0
            self._gb_last_pct_notified = -1
            _ok, msg, style = dl_fin
            self._status_msg = msg
            self._status_style = style
            self._notify_loading()
            self.refresh()

        if self._loading or self._gb_loading_list or self._gb_dl_active:
            self._schedule_poll()

    def _on_fetch_done(self, gen: int, bundle: WeeklyMeetingsBundle) -> None:
        if gen != self._fetch_gen or not self.winfo_exists():
            return
        self._loading = False
        self.bundle = bundle
        self._status_msg = ""
        if self._on_bundle_loaded is not None:
            try:
                self._on_bundle_loaded(bundle)
            except Exception:
                pass
        self._notify_loading()
        self.refresh()

    def _on_fetch_failed(self, gen: int, err: str) -> None:
        if gen != self._fetch_gen or not self.winfo_exists():
            return
        self._loading = False
        self._status_msg = f"Could not load meeting media from jw.org: {err}"
        self._status_style = "danger"
        self._notify_loading()
        self.refresh()

    # --- User Actions ---

    def set_meeting_kind(self, kind: MeetingKind) -> None:
        if self.active_kind is kind:
            return
        self.active_kind = kind
        self.media.settings.set("meetings.kind", kind.value)
        self._status_msg = ""
        self._defer_refresh()

    def step_week(self, delta_weeks: int) -> None:
        if delta_weeks == 0:
            new_start = monday_of_week()
        else:
            new_start = self.week_start + datetime.timedelta(days=7 * delta_weeks)
        if new_start == self.week_start and self.bundle is not None:
            return
        self.week_start = new_start
        self.bundle = None
        self._load_week_state()
        self.fetch_week(force_refresh=False)

    def set_opening_song(self, song_num: int | None) -> None:
        self._opening_song = song_num
        self._save_week_state()
        self._defer_refresh()

    def import_speaker_media(self, paths: list[Path] | None = None) -> None:
        if paths is None:
            all_exts = sorted(IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS)
            exts = " ".join(f"*{e}" for e in all_exts)
            chosen = filedialog.askopenfilenames(
                parent=self.winfo_toplevel(),
                title="Import Public Talk Speaker Media or JW Playlist",
                filetypes=[
                    ("Speaker Media & JW Playlists", f"{exts} *.jwlplaylist"),
                    ("JW Library Playlist", "*.jwlplaylist"),
                    ("Images", "*.png *.jpg *.jpeg *.webp *.bmp *.gif"),
                    ("Videos", "*.mp4 *.mov *.m4v *.mkv *.avi *.webm"),
                    ("Audio", "*.mp3 *.m4a *.wav *.aac *.flac *.ogg"),
                    ("All files", "*.*"),
                ],
            )
            if not chosen:
                return
            paths = [Path(p) for p in chosen]

        added = 0
        playlist_notes: list[str] = []
        errors: list[str] = []
        existing = {e.dedupe_key() for e in self._speaker_media}

        for p in paths:
            if not p.is_file():
                continue
            if p.suffix.lower() == ".jwlplaylist":
                try:
                    res = JWPlaylistImporter.open(p, self.media.library)
                except Exception as exc:
                    errors.append(f"{p.name}: {exc}")
                    continue
                pl_added = 0
                for cue in res.cues:
                    entry = SpeakerMediaEntry.from_playlist_cue(cue, res.name)
                    key = entry.dedupe_key()
                    if key not in existing:
                        self._speaker_media.append(entry)
                        existing.add(key)
                        added += 1
                        pl_added += 1
                skip_note = f" ({res.skipped_count} unsupported skipped)" if res.skipped_count else ""
                if pl_added:
                    noun = "item" if pl_added == 1 else "items"
                    playlist_notes.append(f"Imported {pl_added} {noun} from JW playlist “{res.name}”{skip_note}.")
                elif not res.cues:
                    errors.append(f"No playable media found in “{p.name}”.")
            else:
                entry = SpeakerMediaEntry.from_path(p)
                key = entry.dedupe_key()
                if key not in existing:
                    self._speaker_media.append(entry)
                    existing.add(key)
                    added += 1

        if errors:
            self._status_msg = " ".join(errors)
            self._status_style = "danger"
        elif playlist_notes:
            self._status_msg = " ".join(playlist_notes)
            self._status_style = "success"

        if added or errors or playlist_notes:
            if added:
                self._save_week_state()
            self._defer_refresh()

    def move_speaker_media(self, idx: int, delta: int) -> None:
        target = idx + delta
        if 0 <= idx < len(self._speaker_media) and 0 <= target < len(self._speaker_media):
            self._speaker_media[idx], self._speaker_media[target] = (
                self._speaker_media[target],
                self._speaker_media[idx],
            )
            self._save_week_state()
            self._defer_refresh()

    def remove_speaker_media(self, idx: int) -> None:
        if 0 <= idx < len(self._speaker_media):
            self._speaker_media.pop(idx)
            self._save_week_state()
            self._defer_refresh()

    def clear_speaker_media(self) -> None:
        if self._speaker_media:
            self._speaker_media.clear()
            self._save_week_state()
            self._defer_refresh()

    # --- Governing Body Update Insertion & Videos Folder Download ---

    def _show_gb_update_menu(self, anchor: tk.Widget, *, target_kind: MeetingKind | None = None) -> None:
        kind = target_kind or self.active_kind
        menu = mtk.ContextMenu(self.winfo_toplevel(), width=370)

        if self._gb_updates and self._gb_updates_year == self.week_start.year:
            videos_folder = self.media.library.videos_folder

            def _label_for(u: GoverningBodyUpdate, *, is_latest: bool) -> tuple[str, str, str | None]:
                saved = find_local_video_for_remote(u.remote, videos_folder) is not None
                prefix = "Latest · " if is_latest else ""
                dur = f" ({u.duration})" if u.duration else ""
                tail = " · Saved" if saved else ""
                icon = "circle_check" if saved else ("sparkles" if is_latest else "cloud_download")
                style: str | None = "success" if saved else ("primary" if is_latest else None)
                return (f"{prefix}{u.title}{dur}{tail}", icon, style)

            latest = self._gb_updates[0]
            lbl, ic, st = _label_for(latest, is_latest=True)
            menu.add_command(
                lbl,
                icon=ic,
                bootstyle=st,
                command=lambda u=latest, k=kind: self.insert_governing_body_update(u, target_kind=k),
            )

            rest = self._gb_updates[1:]
            if rest:
                menu.add_separator()
                for u in rest:
                    lbl_r, ic_r, st_r = _label_for(u, is_latest=False)
                    menu.add_command(
                        lbl_r,
                        icon=ic_r,
                        bootstyle=st_r,
                        command=lambda upd=u, k=kind: self.insert_governing_body_update(upd, target_kind=k),
                    )
        elif self._gb_loading_list:
            self._gb_reopen_anchor = (anchor, kind)
            menu.add_command(
                "Loading Governing Body Updates from jw.org…",
                icon="cloud_download",
                state="disabled",
            )
        elif self._gb_list_error:
            menu.add_command(
                "Could not load updates — Retry",
                icon="refresh_ccw",
                bootstyle="danger",
                command=lambda a=anchor, k=kind: self._ensure_gb_updates_loaded(
                    force_refresh=True,
                    reopen_anchor=(a, k),
                ),
            )
        else:
            self._ensure_gb_updates_loaded(force_refresh=False, reopen_anchor=(anchor, kind))
            menu.add_command(
                "Loading Governing Body Updates from jw.org…",
                icon="cloud_download",
                state="disabled",
            )

        menu.show_under(anchor)

    def insert_governing_body_update(
        self,
        update: GoverningBodyUpdate,
        *,
        target_kind: MeetingKind | None = None,
        auto_download: bool = True,
    ) -> MeetingMediaItem | None:
        """Insert a Governing Body Update video into the meeting and download it into the Videos folder."""
        kind = target_kind or self.active_kind
        if self.bundle is None:
            self._status_msg = "Wait for weekly meeting media to finish loading first."
            self._status_style = "warning"
            self._defer_refresh()
            return None

        target_list = (
            self.bundle.midweek.items if kind is MeetingKind.MIDWEEK else self.bundle.weekend.watchtower_items
        )
        section_lbl = "Living as Christians · GB Update" if kind is MeetingKind.MIDWEEK else "GB Update"

        existing: MeetingMediaItem | None = None
        for it in target_list:
            if it.kind == "video" and it.remote_video and it.remote_video.doc_id == update.doc_id:
                existing = it
                break

        if existing is not None:
            existing.included = True
            inserted = existing
        else:
            inserted = MeetingMediaItem(
                title=update.title,
                section=section_lbl,
                kind="video",
                remote_video=update.remote,
                included=True,
            )
            # Place right before the Concluding Song (matches Midweek / Weekend meeting flow)
            insert_idx = len(target_list)
            for idx in range(len(target_list) - 1, -1, -1):
                it = target_list[idx]
                if it.kind == "song" and "concluding" in it.section.lower():
                    insert_idx = idx
                    break
            else:
                song_indices = [i for i, it in enumerate(target_list) if it.kind == "song"]
                if len(song_indices) >= 2:
                    insert_idx = song_indices[-1]
            target_list.insert(insert_idx, inserted)

        cached = find_local_video_for_remote(update.remote, self.media.library.videos_folder)
        if cached is not None and cached.is_file():
            self._status_msg = f"Inserted {update.title} (already saved in Videos folder)."
            self._status_style = "success"
            self._defer_refresh()
            return inserted

        if auto_download:
            self._start_gb_download(update)
        else:
            self._status_msg = f"Inserted {update.title} (will download to Videos folder)."
            self._status_style = "info"
            self._defer_refresh()
        return inserted

    def remove_meeting_item(self, items: list[MeetingMediaItem], item: MeetingMediaItem) -> None:
        if item in items:
            items.remove(item)
            self._status_msg = f"Removed {item.title}."
            self._status_style = "info"
            self._defer_refresh()

    def _start_gb_download(self, update: GoverningBodyUpdate) -> None:
        if self._gb_dl_active:
            if self._gb_dl_doc_id == update.doc_id:
                return
            self._status_msg = f"Inserted {update.title}. Finish or stop the current download first."
            self._status_style = "warning"
            self._defer_refresh()
            return

        try:
            LibraryUse.begin_writing()
        except LibraryBusyError:
            self._status_msg = f"Inserted {update.title}. Another download is active — click Auto-Create Cues to queue it."
            self._status_style = "info"
            self._defer_refresh()
            return

        max_height = self.media.settings.get_int("video.maxHeight", 720)
        videos_folder = self.media.library.videos_folder
        self._gb_dl_active = True
        self._gb_dl_title = update.title
        self._gb_dl_doc_id = update.doc_id
        self._gb_dl_progress = 0.0
        self._gb_dl_finished = None
        self._gb_last_pct_notified = -1
        self._gb_dl_cancel.clear()
        self._status_msg = ""
        self._notify_loading()
        self._defer_refresh()

        def _worker() -> None:
            client = JWMediaClient()
            try:
                video = client.resolve(update.remote, max_height=max_height)

                def _prog(f: float) -> None:
                    self._gb_dl_progress = max(0.0, min(1.0, float(f)))

                saved_path = client.download(
                    video,
                    videos_folder,
                    progress=_prog,
                    cancel_event=self._gb_dl_cancel,
                )
                # If a cue for this update was already added to the cue list, mark it ready immediately
                changed = False
                for cue in list(self.media.media_items):
                    if cue.needs_download and cue.remote and cue.remote.doc_id == update.doc_id:
                        cue.path = saved_path
                        cue.is_missing = False
                        changed = True
                if changed:
                    self.media._mark_edited()
                    self.media._notify()
                self._gb_dl_finished = (True, f"Saved {update.title} to Videos folder.", "success")
            except InterruptedError:
                self._gb_dl_finished = (False, f"Stopped downloading {update.title}.", "warning")
            except Exception as exc:
                self._gb_dl_finished = (False, f"Could not download {update.title}: {exc}", "danger")
            finally:
                LibraryUse.end_writing()

        threading.Thread(target=_worker, name="signalwin-jw-gb-dl", daemon=True).start()
        self._schedule_poll()

    def cancel_gb_download(self) -> None:
        if self._gb_dl_active:
            self._gb_dl_cancel.set()

    def auto_create_cues(self) -> int:
        """Create ordered SignalWin cues for the currently selected meeting and start downloads."""
        videos_folder = self.media.library.videos_folder
        songs_folder = self.media.library.songs_folder
        if self.active_kind is MeetingKind.MIDWEEK:
            if self.bundle is None:
                self._status_msg = "Wait for weekly meeting media to finish loading first."
                self._status_style = "warning"
                self._defer_refresh()
                return 0
            cues = build_midweek_cues(self.bundle.midweek, videos_folder, songs_folder=songs_folder)
            meeting_name = "Our Christian Life & Ministry"
        else:
            weekend = self.bundle.weekend if self.bundle is not None else None
            song_titles = self.bundle.song_titles if self.bundle is not None else {}
            if weekend is None:
                # Even if Watchtower hasn't finished loading, still allow speaker song + media
                from ..jw.meetings import WeekendMeeting

                weekend = WeekendMeeting(week_start=self.week_start, week_label=format_week_label(self.week_start))
            cues = build_weekend_cues(
                weekend,
                videos_folder,
                songs_folder=songs_folder,
                opening_song=self._opening_song,
                speaker_media=self._speaker_media,
                song_titles=song_titles,
            )
            meeting_name = "Weekend Meeting"

        if not cues:
            self._status_msg = f"No media items selected to create cues for {meeting_name}."
            self._status_style = "warning"
            self._defer_refresh()
            return 0

        if self._replace_list and self.media.media_items:
            self.media.remove_cues({c.id for c in list(self.media.media_items)})

        self.media.add_cues(cues, apply_defaults=True)

        remote_count = sum(1 for c in cues if c.needs_download)
        if remote_count > 0 and self.downloads is not None:
            self.downloads.start()

        noun = "cue" if len(cues) == 1 else "cues"
        dl_note = f" · downloading {remote_count} from jw.org" if remote_count > 0 else ""
        self._status_msg = f"Created {len(cues)} {noun} for {meeting_name}{dl_note}."
        self._status_style = "success"
        if self._on_cues_created is not None:
            try:
                self._on_cues_created()
            except Exception:
                pass
        self._defer_refresh()
        return len(cues)

    # --- UI Rendering ---

    def _defer_refresh(self) -> None:
        if not self._pending_refresh:
            self._pending_refresh = True
            safe_after(self, self._run_deferred_refresh)

    def _run_deferred_refresh(self) -> None:
        self._items_canvases: list[_MeetingItemsCanvas] = []
        self._opening_song_badge: mtk.Badge | None = None
        self._pending_refresh = False
        self.refresh()

    def refresh(self) -> None:
        if not self.winfo_exists():
            return
        self._items_canvases.clear()
        self._opening_song_badge = None
        body = self.scroll.body
        for ch in body.winfo_children():
            ch.destroy()

        # --- Top Toolbar ---
        top = mtk.Frame(body, surface_role="bg")
        top.pack(fill="x", pady=(0, 8))

        # Pack primary right CTA first so Auto-Create Cues is NEVER clipped on narrower windows
        act_bar = mtk.Frame(top, surface_role="bg")
        act_bar.pack(side="right", padx=(8, 0))

        cb_rep = mtk.Checkbox(
            act_bar,
            text="Replace list",
            bootstyle="primary",
            command=lambda: setattr(self, "_replace_list", bool(cb_rep.get())),
        )
        cb_rep.set(self._replace_list)
        cb_rep.pack(side="left", padx=(0, 8))

        mtk.Button(
            act_bar,
            text="Auto-Create Cues",
            icon="sparkles",
            bootstyle="primary",
            height=30,
            padx=12,
            state="disabled" if self._loading else "normal",
            command=self.auto_create_cues,
        ).pack(side="left")

        seg_mid_lbl = "Life & Ministry"
        seg_wk_lbl = "Weekend Meeting"
        seg = mtk.SegmentedButton(
            top,
            values=(seg_mid_lbl, seg_wk_lbl),
            default=seg_mid_lbl if self.active_kind is MeetingKind.MIDWEEK else seg_wk_lbl,
            height=30,
            bootstyle="primary",
            command=lambda v: self.set_meeting_kind(
                MeetingKind.MIDWEEK if v == seg_mid_lbl else MeetingKind.WEEKEND
            ),
        )
        seg.pack(side="left", padx=(0, 8))

        # Compact week switcher
        wk_bar = mtk.Frame(top, surface_role="bg")
        wk_bar.pack(side="left")
        mtk.Button(
            wk_bar,
            text="",
            icon="chevron_left",
            bootstyle="primary-outline",
            width=28,
            height=28,
            padx=2,
            command=lambda: self.step_week(-1),
        ).pack(side="left", padx=(0, 3))

        mtk.Badge(wk_bar, text=format_week_label(self.week_start), bootstyle="primary-subtle").pack(side="left", padx=2)

        mtk.Button(
            wk_bar,
            text="",
            icon="chevron_right",
            bootstyle="primary-outline",
            width=28,
            height=28,
            padx=2,
            command=lambda: self.step_week(1),
        ).pack(side="left", padx=(3, 4))

        if self.week_start != monday_of_week():
            mtk.Button(
                wk_bar,
                text="Today",
                icon="calendar_check",
                bootstyle="primary-ghost",
                height=28,
                padx=6,
                command=lambda: self.step_week(0),
            ).pack(side="left", padx=(0, 2))

        mtk.Button(
            wk_bar,
            text="",
            icon="refresh_ccw",
            bootstyle="primary-ghost",
            width=28,
            height=28,
            padx=2,
            state="disabled" if self._loading else "normal",
            command=lambda: self.fetch_week(force_refresh=True),
        ).pack(side="left")

        # --- Optional Status Strip ---
        self._gb_dl_indicator = None
        if self._gb_dl_active:
            st_row = mtk.Frame(body, surface_role="bg")
            st_row.pack(fill="x", pady=(0, 8))
            pct = int(round(self._gb_dl_progress * 100.0))
            detail = f"{self._gb_dl_title} ({pct}%)" if pct > 0 else f"{self._gb_dl_title}…"
            self._gb_dl_indicator = DownloadingIndicator(
                st_row,
                text="Downloading",
                detail=detail,
                surface_role="bg",
                icon_size=18,
                pill=True,
            )
            self._gb_dl_indicator.pack(side="left")
            mtk.Button(
                st_row,
                text="Stop",
                icon="circle_stop",
                bootstyle="danger-outline",
                height=26,
                padx=8,
                command=self.cancel_gb_download,
            ).pack(side="left", padx=(8, 0))
        elif self._loading:
            st_row = mtk.Frame(body, surface_role="bg")
            st_row.pack(fill="x", pady=(0, 8))
            DownloadingIndicator(
                st_row,
                text="Downloading",
                detail=self._status_msg or "weekly meeting media from jw.org",
                surface_role="bg",
                icon_size=18,
                pill=True,
            ).pack(side="left")
        elif self._status_msg:
            st_row = mtk.Frame(body, surface_role="bg")
            st_row.pack(fill="x", pady=(0, 8))
            mtk.Badge(st_row, text=self._status_msg, bootstyle=f"{self._status_style}-subtle").pack(side="left")

        # --- Content Area ---
        if self.active_kind is MeetingKind.MIDWEEK:
            self._build_midweek_section(body)
        else:
            self._build_weekend_section(body)

    def _counts_text(self, items: list[MeetingMediaItem]) -> str:
        songs = sum(1 for i in items if i.kind == "song")
        vids = sum(1 for i in items if i.kind == "video")
        pics = sum(1 for i in items if i.kind == "image")
        parts: list[str] = []
        if songs:
            parts.append(f"{songs} {'song' if songs == 1 else 'songs'}")
        if vids:
            parts.append(f"{vids} {'video' if vids == 1 else 'videos'}")
        if pics:
            parts.append(f"{pics} {'picture' if pics == 1 else 'pictures'}")
        return " · ".join(parts) if parts else "No media"

    def _render_media_rows(
        self,
        parent: tk.Misc,
        items: list[MeetingMediaItem],
        *,
        compact: bool = False,
        grouped: bool = False,
    ) -> None:
        cv = _MeetingItemsCanvas(
            parent,
            items,
            songs_folder=self.media.library.songs_folder,
            videos_folder=self.media.library.videos_folder,
            grouped=grouped,
            compact=compact,
            active_dl_doc_id=self._gb_dl_doc_id if self._gb_dl_active else None,
            on_remove=lambda it, lst=items: self.remove_meeting_item(lst, it),
        )
        cv.pack(fill="x")
        self._items_canvases.append(cv)

    def _build_midweek_section(self, body: tk.Misc) -> None:
        mw = self.bundle.midweek if self.bundle else None
        title = mw.title if mw else "Our Christian Life & Ministry"
        if mw and mw.items:
            bs_note = f" · Bible Study: {mw.bible_study_label}" if mw.bible_study_label else ""
            subtitle = f"{self._counts_text(mw.items)} pulled from jw.org{bs_note}"
        else:
            subtitle = "Weekly Meeting Workbook media pulled automatically from jw.org"
        card = mtk.Card(body, title=title, subtitle=subtitle, padding=12)
        card.pack(fill="x", pady=(0, 6))

        if self._loading:
            DownloadingIndicator(
                card.body,
                text="Downloading",
                detail="Meeting Workbook media from jw.org",
                surface_role="surface",
                icon_size=20,
            ).pack(anchor="w", pady=8)
            return

        if mw is None or (mw.error and not mw.items):
            msg = mw.error if mw and mw.error else "No meeting media loaded yet."
            mtk.Label(card.body, text=msg, muted=True, surface_role="surface").pack(anchor="w", pady=(2, 6))
            mtk.Button(
                card.body,
                text="Pull from jw.org",
                icon="cloud_download",
                bootstyle="primary-outline",
                height=28,
                command=lambda: self.fetch_week(force_refresh=True),
            ).pack(anchor="w")
            return

        # Midweek action bar: Insert Governing Body Update dropdown
        gb_bar = mtk.Frame(card.body, surface_role="surface")
        gb_bar.pack(fill="x", pady=(0, 8))
        gb_btn = mtk.Button(
            gb_bar,
            text="Insert Governing Body Update ▾",
            icon="circle_plus",
            bootstyle="primary-outline",
            height=28,
            padx=10,
            command=lambda: None,
        )
        gb_btn.configure_button(command=lambda b=gb_btn: self._show_gb_update_menu(b, target_kind=MeetingKind.MIDWEEK))
        gb_btn.pack(side="left")
        mtk.Label(
            gb_bar,
            text="Downloads selected update to Videos folder",
            muted=True,
            font_size_delta=-1,
            surface_role="surface",
        ).pack(side="left", padx=(8, 0))

        self._render_media_rows(card.body, mw.items, grouped=True)

    def _build_weekend_section(self, body: tk.Misc) -> None:
        wk = self.bundle.weekend if self.bundle else None
        song_titles = self.bundle.song_titles if self.bundle else {}

        cols = mtk.Frame(body, surface_role="bg")
        cols.pack(fill="x", pady=(0, 6))
        cols.columnconfigure(0, weight=1, uniform="wknd")
        cols.columnconfigure(1, weight=1, uniform="wknd")

        # --- LEFT CARD: PUBLIC TALK (Opening Song + Speaker Media Import Slot) ---
        pt_card = mtk.Card(
            cols,
            padding=12,
        )
        pt_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        _MeetingSectionBanner(pt_card.body, SECTIONS["public_talk"]).pack(fill="x", pady=(0, 8))
        mtk.Label(
            pt_card.body,
            text="Choose the speaker’s opening song and import media or a JW Library Playlist.",
            muted=True,
            font_size_delta=-1,
            surface_role="surface",
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        # Speaker's Opening Song dropdown
        sr = mtk.Frame(pt_card.body, surface_role="surface")
        sr.pack(fill="x", pady=(0, 10))
        mtk.Label(sr, text="Opening song:", bold=True, surface_role="surface").pack(side="left", padx=(0, 8))

        song_opts = [_NO_SONG_LABEL] + [
            format_song_label(n, song_titles) for n in range(JWSongs.MIN_SONG, JWSongs.MAX_SONG + 1)
        ]
        cur_song_label = (
            format_song_label(self._opening_song, song_titles) if self._opening_song is not None else _NO_SONG_LABEL
        )

        def _on_song_pick(val: str) -> None:
            if val == _NO_SONG_LABEL:
                self.set_opening_song(None)
                return
            try:
                idx = song_opts.index(val)
                if idx >= 1:
                    self.set_opening_song(JWSongs.MIN_SONG + idx - 1)
            except ValueError:
                pass

        mtk.Combobox(
            sr,
            values=song_opts,
            default=cur_song_label,
            width=235,
            command=_on_song_pick,
        ).pack(side="left", fill="x", expand=True)

        if self._opening_song is not None:
            saved_songs = JWSongs.downloaded_song_numbers(self.media.library.songs_folder)
            is_saved = self._opening_song in saved_songs
            self._opening_song_badge = mtk.Badge(
                sr,
                text="Saved" if is_saved else "Needs DL",
                bootstyle="success-subtle" if is_saved else "info-subtle",
            )
            self._opening_song_badge.pack(side="right", padx=(6, 0))

        # Speaker Media Slot header
        mh = mtk.Frame(pt_card.body, surface_role="surface")
        mh.pack(fill="x", pady=(0, 6))
        count_lbl = f" ({len(self._speaker_media)})" if self._speaker_media else ""
        mtk.Label(mh, text=f"Speaker Media{count_lbl}", bold=True, surface_role="surface").pack(side="left")

        if self._speaker_media:
            mtk.Button(
                mh,
                text="Clear",
                icon="trash_2",
                bootstyle="danger-outline",
                height=26,
                padx=8,
                command=self.clear_speaker_media,
            ).pack(side="right", padx=(6, 0))

        mtk.Button(
            mh,
            text="Import Speaker Media…",
            icon="import_icon",
            bootstyle="primary-outline",
            height=26,
            padx=10,
            command=lambda: self.import_speaker_media(),
        ).pack(side="right")

        # Speaker media drop / list slot
        p = palette()
        slot_box = tk.Frame(
            pt_card.body,
            bg=p.bg,
            highlightthickness=1,
            highlightbackground=p.border,
            padx=8,
            pady=6,
        )
        slot_box.pack(fill="both", expand=True)

        if not self._speaker_media:
            mtk.Label(
                slot_box,
                text="No speaker media imported yet.\nClick “Import Speaker Media…” to add images, videos, audio, or a JW Library Playlist (.jwlplaylist) for the Public Talk.",
                muted=True,
                font_size_delta=-1,
                justify="left",
                wraplength=360,
                surface_role="bg",
            ).pack(anchor="w", pady=6)
        else:
            saved_songs = JWSongs.downloaded_song_numbers(self.media.library.songs_folder)
            videos_folder = self.media.library.videos_folder
            for i, entry in enumerate(self._speaker_media):
                item_row = mtk.Frame(slot_box, surface_role="bg")
                item_row.pack(fill="x", pady=2)
                if entry.remote_video is not None:
                    r = entry.remote_video
                    if r.pub == "sjjm" and r.track is not None:
                        bt = "Song"
                        bs = "success-subtle" if r.track in saved_songs else "info-subtle"
                    else:
                        is_saved_vid = find_local_video_for_remote(r, videos_folder) is not None
                        bt = "JW Video"
                        bs = "success-subtle" if is_saved_vid else "info-subtle"
                elif entry.kind == "audio":
                    bt, bs = ("Audio", "warning-subtle")
                elif entry.kind == "image":
                    bt, bs = ("Image", "success-subtle")
                else:
                    bt, bs = ("Video", "primary-subtle")
                mtk.Badge(item_row, text=bt, bootstyle=bs).pack(side="left", padx=(0, 6))
                disp = entry.title if len(entry.title) <= 34 else entry.title[:33].rstrip() + "…"
                mtk.Label(
                    item_row,
                    text=disp,
                    surface_role="bg",
                    anchor="w",
                ).pack(side="left", fill="x", expand=True)

                mtk.Button(
                    item_row,
                    text="",
                    icon="close",
                    bootstyle="danger-ghost",
                    width=24,
                    height=22,
                    padx=2,
                    command=lambda idx=i: self.remove_speaker_media(idx),
                ).pack(side="right", padx=(2, 0))
                if i < len(self._speaker_media) - 1:
                    mtk.Button(
                        item_row,
                        text="",
                        icon="chevron_down",
                        bootstyle="primary-ghost",
                        width=24,
                        height=22,
                        padx=2,
                        command=lambda idx=i: self.move_speaker_media(idx, 1),
                    ).pack(side="right")
                if i > 0:
                    mtk.Button(
                        item_row,
                        text="",
                        icon="chevron_up",
                        bootstyle="primary-ghost",
                        width=24,
                        height=22,
                        padx=2,
                        command=lambda idx=i: self.move_speaker_media(idx, -1),
                    ).pack(side="right")

        # --- RIGHT CARD: WATCHTOWER STUDY ---
        wt_sub = (
            f"“{wk.article_title}” · {self._counts_text(wk.watchtower_items)}"
            if (wk and wk.article_title)
            else "Watchtower Study media pulled automatically from jw.org"
        )
        wt_card = mtk.Card(cols, padding=12)
        wt_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        _MeetingSectionBanner(wt_card.body, SECTIONS["watchtower"]).pack(fill="x", pady=(0, 8))
        mtk.Label(
            wt_card.body,
            text=wt_sub,
            muted=True,
            font_size_delta=-1,
            surface_role="surface",
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        if self._loading:
            DownloadingIndicator(
                wt_card.body,
                text="Downloading",
                detail="Watchtower Study media from jw.org",
                surface_role="surface",
                icon_size=20,
            ).pack(anchor="w", pady=8)
        elif wk is None or (wk.error and not wk.watchtower_items):
            msg = wk.error if wk and wk.error else "No Watchtower Study media loaded yet."
            mtk.Label(wt_card.body, text=msg, muted=True, surface_role="surface").pack(anchor="w", pady=(2, 6))
            mtk.Button(
                wt_card.body,
                text="Pull from jw.org",
                icon="cloud_download",
                bootstyle="primary-outline",
                height=28,
                command=lambda: self.fetch_week(force_refresh=True),
            ).pack(anchor="w")
        else:
            wk_gb_bar = mtk.Frame(wt_card.body, surface_role="surface")
            wk_gb_bar.pack(fill="x", pady=(0, 6))
            wk_gb_btn = mtk.Button(
                wk_gb_bar,
                text="Insert Governing Body Update ▾",
                icon="circle_plus",
                bootstyle="primary-outline",
                height=26,
                padx=8,
                command=lambda: None,
            )
            wk_gb_btn.configure_button(
                command=lambda b=wk_gb_btn: self._show_gb_update_menu(b, target_kind=MeetingKind.WEEKEND)
            )
            wk_gb_btn.pack(side="left")
            self._render_media_rows(wt_card.body, wk.watchtower_items, compact=True)


    def update_saved_song_badges(self) -> None:
        """Update Song/Video pills to green in-place without rebuilding the widget tree."""
        if not self.winfo_exists():
            return
        for cv in list(self._items_canvases):
            if cv.winfo_exists():
                cv.update_saved_states()
        if self._opening_song is not None and self._opening_song_badge is not None:
            try:
                if self._opening_song_badge.winfo_exists():
                    saved = JWSongs.downloaded_song_numbers(self.media.library.songs_folder)
                    is_saved = self._opening_song in saved
                    self._opening_song_badge.set_text(
                        "Saved" if is_saved else "Needs DL",
                        bootstyle="success-subtle" if is_saved else "info-subtle",
                    )
            except tk.TclError:
                pass


class MeetingsDialog(tk.Toplevel):
    """Dedicated Weekly Meetings window opened from the top Cues bar (Meetings tab)."""

    def __init__(
        self,
        parent: tk.Misc,
        media: MediaManager,
        downloads: VideoDownloadManager | None = None,
        *,
        songbook_downloads: SongbookDownloadManager | None = None,
        initial_bundle: WeeklyMeetingsBundle | None = None,
        on_bundle_loaded: Callable[[WeeklyMeetingsBundle], None] | None = None,
        on_cues_created: Callable[[], None] | None = None,
        on_loading_changed: Callable[[bool], None] | None = None,
        auto_fetch: bool = True,
    ) -> None:
        super().__init__(parent)
        self.media = media
        self.songbook_downloads = songbook_downloads or SongbookDownloadManager(media)
        self._last_songbook_done: int = -1
        self._last_songbook_running: bool = False
        self._dl_cb = lambda: safe_after(self, self._on_songbook_dl_change)
        self.songbook_downloads.on_change.append(self._dl_cb)

        self.title("Meetings — SignalWin")
        self.geometry("940x560")
        self.minsize(800, 460)
        self.transient(parent)
        self.configure(bg=palette().bg)
        apply_windows_titlebar(self)

        outer = mtk.Frame(self, surface_role="bg")
        outer.pack(fill="both", expand=True, padx=14, pady=(12, 10))

        hdr = mtk.Frame(outer, surface_role="bg")
        hdr.pack(fill="x", pady=(0, 8))
        mtk.Label(
            hdr,
            text="Weekly Meetings",
            bold=True,
            font_size_delta=4,
            surface_role="bg",
        ).pack(side="left")
        mtk.Label(
            hdr,
            text="Our Christian Life and Ministry · Weekend Meeting",
            muted=True,
            surface_role="bg",
        ).pack(side="left", padx=(10, 0), pady=(3, 0))

        self.panel = MeetingsTab(
            outer,
            media=media,
            downloads=downloads,
            on_cues_created=on_cues_created,
            on_loading_changed=on_loading_changed,
            initial_bundle=initial_bundle,
            on_bundle_loaded=on_bundle_loaded,
        )
        self.panel.pack(fill="both", expand=True)

        foot = mtk.Frame(outer, surface_role="bg")
        foot.pack(fill="x", pady=(8, 0))

        self.dl_all_btn = mtk.Button(
            foot,
            text="Download All Songs",
            icon="cloud_download",
            bootstyle="primary-outline",
            height=30,
            padx=10,
            command=self._toggle_download_all_songs,
        )
        self.dl_all_btn.pack(side="left")

        mtk.Button(
            foot,
            text="Songs Folder",
            icon="list_music",
            bootstyle="primary-ghost",
            height=30,
            padx=8,
            command=lambda: reveal_in_explorer(self.media.library.songs_folder),
        ).pack(side="left", padx=(6, 2))

        mtk.Button(
            foot,
            text="Videos Folder",
            icon="file_video",
            bootstyle="primary-ghost",
            height=30,
            padx=8,
            command=lambda: reveal_in_explorer(self.media.library.videos_folder),
        ).pack(side="left", padx=(2, 8))

        self.song_dl_indicator = DownloadingIndicator(
            foot,
            text="Downloading",
            surface_role="bg",
            icon_size=18,
            animate=False,
        )
        self.song_hint_lbl = mtk.Label(
            foot,
            text="Green pill = saved locally",
            muted=True,
            font_size_delta=-1,
            surface_role="bg",
        )
        self.song_hint_lbl.pack(side="left", padx=(4, 0))

        mtk.Button(
            foot,
            text="Close",
            icon="close",
            bootstyle="primary-outline",
            height=30,
            padx=12,
            command=self.destroy,
        ).pack(side="right")

        self._unsub = mtk.ThemeManager.instance().subscribe(self._on_theme_change)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.bind("<Escape>", lambda _e: self.destroy())
        self._sync_songbook_ui()
        install_smooth_resize(self)

        if auto_fetch:
            self.panel.ensure_loaded()

    def _toggle_download_all_songs(self) -> None:
        if self.songbook_downloads.is_running:
            self.songbook_downloads.cancel()
            return
        self.songbook_downloads.start()
        self._sync_songbook_ui()

    def _on_songbook_dl_change(self) -> None:
        if not self.winfo_exists():
            return
        dl = self.songbook_downloads
        self._sync_songbook_ui()
        # Only update song pills (in-place, zero widget rebuild!) when a song actually finishes or state toggles
        if dl.done_count != self._last_songbook_done or dl.is_running != self._last_songbook_running:
            self._last_songbook_done = dl.done_count
            self._last_songbook_running = dl.is_running
            if self.panel.winfo_exists():
                self.panel.update_saved_song_badges()

    def _sync_songbook_ui(self) -> None:
        if not self.winfo_exists():
            return
        dl = self.songbook_downloads
        if dl.is_running:
            if self.dl_all_btn._text != "Stop Songs DL":
                self.dl_all_btn.configure_button(text="Stop Songs DL", icon="circle_stop", bootstyle="danger-outline")
            if self.song_hint_lbl.winfo_ismapped():
                self.song_hint_lbl.pack_forget()
            self.song_dl_indicator.set_detail(f"{dl.done_count}/{dl.total_count} songs")
            if not self.song_dl_indicator.winfo_ismapped():
                self.song_dl_indicator.pack(side="left", padx=(4, 0))
            self.song_dl_indicator.start()
        else:
            saved_n = len(JWSongs.downloaded_song_numbers(self.media.library.songs_folder))
            all_saved = saved_n >= JWSongs.MAX_SONG
            want_txt = f"All {saved_n} Songs Saved" if all_saved else f"Download All Songs ({saved_n}/{JWSongs.MAX_SONG})"
            if self.dl_all_btn._text != want_txt:
                self.dl_all_btn.configure_button(
                    text=want_txt,
                    icon="circle_check" if all_saved else "cloud_download",
                    bootstyle="success-outline" if all_saved else "primary-outline",
                )
            self.song_dl_indicator.stop()
            if self.song_dl_indicator.winfo_ismapped():
                self.song_dl_indicator.pack_forget()
            if not self.song_hint_lbl.winfo_ismapped():
                self.song_hint_lbl.pack(side="left", padx=(4, 0))

    def _on_theme_change(self, p: mtk.ThemePalette) -> None:
        try:
            self.configure(bg=p.bg)
            apply_windows_titlebar(self, p.mode == "dark")
            if self.panel.winfo_exists():
                self.panel.refresh()
        except tk.TclError:
            pass

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is not self:
            return
        try:
            self.song_dl_indicator.stop()
        except Exception:
            pass
        if self._dl_cb in self.songbook_downloads.on_change:
            self.songbook_downloads.on_change.remove(self._dl_cb)
        if self._unsub:
            self._unsub()
            self._unsub = None
