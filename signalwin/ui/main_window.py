"""MainWindow — Professional studio broadcast switcher window built 100% with P:\\ModernTtk."""

from __future__ import annotations

import sys
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog

import modernttk as mtk

from ..core.display_manager import DisplayManager, ScreenRouter
from ..core.media_manager import MediaManager, SwitchTransition
from ..core.recording_manager import RecordingManager
from ..core.settings_store import SettingsStore, shared_settings
from ..core.updater import CheckResult, CheckStatus, check_for_updates
from ..core.virtual_camera import VirtualCameraManager, VirtualCameraSource
from ..jw.importers import JWPlaylistImporter, JWPubImporter
from ..jw.meetings import JWMeetingsFetcher, WeeklyMeetingsBundle
from ..jw.models import JWNotice
from ..jw.songs_and_videos import SongbookDownloadManager, VideoDownloadManager
from ..models.appearance import AppearanceMode
from ..models.countdown import CountdownSpec
from ..models.large_view import LargeView, LargeViewKind
from ..models.media_item import MediaItem, MediaType
from ..models.screen_target import ScreenTarget
from .app_icon import apply_app_icon, load_app_icon_photo
from .bottom_tabs import BottomTabs
from .control_bar import ControlBar
from .countdown_dialog import CountdownDialog
from .cue_list_panel import CueListPanel
from .jw_dialogs import (
    BibleAudioDialog,
    BibleVerseDialog,
    JWImportDialog,
    PlaylistImportDialog,
    SongPickerDialog,
    StudyBibleDialog,
    VideoPickerDialog,
)
from .meetings_tab import MeetingsDialog
from .monitor_canvas import MonitorCanvas, MultiviewPanel
from .output_windows import OutputWindowManager, ViewerWindowManager
from .screen_picker import ScreenPickerDialog
from .settings_window import SettingsWindow
from .theme import (
    COLOR_GREEN,
    COLOR_RED,
    apply_modernttk_theme,
    apply_windows_titlebar,
    install_smooth_resize,
    monitor_stage_bg,
    palette,
)
from .update_dialog import UpdateDialog
from .widgets import Divider, DownloadingIndicator, LevelMeter, SeekBar, drain_ui_queue, safe_after


class MainWindow:
    """SignalWin broadcast studio window powered by ModernTtk."""

    def __init__(
        self,
        root: tk.Tk,
        settings: SettingsStore | None = None,
        enable_audio_streams: bool = True,
        auto_discover_cameras: bool = True,
        restore_autosave: bool = False,
        on_prepare_relaunch: object | None = None,
    ) -> None:
        self.root = root
        self.settings = settings or shared_settings()
        self._on_prepare_relaunch = on_prepare_relaunch
        self._update_win: UpdateDialog | None = None
        self._update_check_job: str | None = None
        self._checking_updates = False

        # Apply ModernTtk theme (fluent_dark / fluent_light)
        app_mode = AppearanceMode.from_stored(self.settings.get("appearance.mode"))
        apply_modernttk_theme(self.root, app_mode)

        # Core engines
        self.media = MediaManager(
            settings=self.settings,
            enable_audio_streams=enable_audio_streams,
            auto_discover_cameras=False,
        )
        self.displays = DisplayManager()
        self.screens = ScreenRouter(self.displays, self.settings)
        self.vcam = VirtualCameraManager(self.media, self.settings)
        self.recorder = RecordingManager(self.media, self.screens, self.vcam, self.settings)
        self.downloads = VideoDownloadManager(self.media)
        self.songbook_downloads = SongbookDownloadManager(self.media)

        self.outputs = OutputWindowManager(self.root, self.media, self.screens)
        self.viewers = ViewerWindowManager(self.root, self.media, on_change=self._on_viewer_changed)
        self._settings_win: SettingsWindow | None = None
        self._meetings_win: MeetingsDialog | None = None
        self._meetings_bundle: WeeklyMeetingsBundle | None = None
        self._meetings_prefetching: bool = False
        self._alive = True
        self._left_width = 445
        self._bottom_base_height = 248
        self._cam_slide_delta = 126
        self._bottom_height = (
            self._bottom_base_height
            if self.media.multiview.show_cameras
            else self._bottom_base_height + self._cam_slide_delta
        )
        self._slide_job: str | None = None
        self._stage_resize_job: str | None = None
        self._render_job: str | None = None
        self._resizing_until: float = 0.0
        self._logged_render_err = False

        self._configure_window()
        self._build_topbar()
        self._build_statusbar()
        self._build_workspace()
        install_smooth_resize(self.root)
        self._build_command_palette()
        self._bind_shortcuts()

        # Reactive hooks
        self._unsub_theme = mtk.ThemeManager.instance().subscribe(self._on_theme_change)
        self.media.on_change.append(lambda: self._schedule_ui(self._refresh_all))
        self.media.on_audio_change.append(lambda: self._schedule_ui(self._refresh_audio_controls))
        self.media.camera_box.on_change.append(lambda: self._schedule_ui(self.control_bar.refresh))
        self.media.camera_box.layout.on_change.append(lambda: self._schedule_ui(self.control_bar.refresh))
        self.recorder.on_change.append(lambda: self._schedule_ui(self.control_bar.refresh))
        self.downloads.on_change.append(lambda: self._schedule_ui(self._on_download_changed))
        self.songbook_downloads.on_change.append(lambda: self._schedule_ui(self._sync_header_download_indicator))
        self.vcam.on_change.append(lambda: self._schedule_ui(self.bottom_tabs.refresh_video_call))
        self.media.hub.on_change.append(lambda: self._schedule_ui(self._refresh_all))

        if restore_autosave:
            self.media.restore_autosave()
        self.outputs.reconcile()
        if auto_discover_cameras:
            self.media.hub.refresh_devices_async()
            if self.media.settings.get_bool("jw.mode", False):
                self.prefetch_weekly_meetings()
        if enable_audio_streams and self.vcam.source is not VirtualCameraSource.OFF:
            self.vcam.start()

        self._refresh_all()
        self._start_render_loop()
        if enable_audio_streams and self.settings.get_bool("updates.autoCheck", True):
            self._update_check_job = self.root.after(2500, self._run_startup_update_check)

    def _configure_window(self) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w = int(max(min(1460, sw * 0.88), 1080))
        h = int(max(min(920, sh * 0.88), 700))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.minsize(960, 640)
        self.root.title("SignalWin")
        self.root.configure(bg=palette().bg)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_request)

        if apply_app_icon(self.root, is_root=True):
            setattr(self.root, "_signalwin_icon_set", True)
        self._brand_icon = load_app_icon_photo(24, master=self.root)

    # --- Top ModernTtk Studio Header (Replaces ugly white Win32 tk.Menu bar) ---

    def _build_topbar(self) -> None:
        self.topbar = mtk.Frame(self.root, surface_role="surface")
        self.topbar.pack(side="top", fill="x")

        bar = mtk.Frame(self.topbar, surface_role="surface")
        bar.pack(fill="x", padx=12, pady=7)

        if self._brand_icon is not None:
            self._brand_lbl = tk.Label(bar, image=self._brand_icon, bg=palette().surface, bd=0)
            self._brand_lbl.pack(side="left", padx=(0, 8))
        else:
            self._brand_lbl = None

        self.title_lbl = mtk.Label(bar, text="SignalWin", bold=True, font_size_delta=2, surface_role="surface")
        self.title_lbl.pack(side="left", padx=(0, 8))

        self.list_badge = mtk.Badge(bar, text="Cue List", bootstyle="primary-subtle")
        self.list_badge.pack(side="left", padx=(0, 12))

        Divider(bar, orient="vertical").pack(side="left", fill="y", padx=(0, 8), pady=3)

        # Themed dropdown menus (File, Edit, Switcher, Help)
        self.btn_file = mtk.Button(bar, text="File", icon="folder_open", bootstyle="primary-ghost", width=62, height=28, padx=8, command=self._show_file_menu)
        self.btn_file.pack(side="left", padx=1)
        self.btn_edit = mtk.Button(bar, text="Edit", icon="pencil", bootstyle="primary-ghost", width=62, height=28, padx=8, command=self._show_edit_menu)
        self.btn_edit.pack(side="left", padx=1)
        self.btn_switcher = mtk.Button(bar, text="Switcher", icon="sliders_vertical", bootstyle="primary-ghost", width=88, height=28, padx=8, command=self._show_switcher_menu)
        self.btn_switcher.pack(side="left", padx=1)
        self.btn_help = mtk.Button(bar, text="Help", icon="help_circle", bootstyle="primary-ghost", width=64, height=28, padx=8, command=self._show_help_menu)
        self.btn_help.pack(side="left", padx=1)

        # Right side controls
        self.btn_settings = mtk.Button(
            bar,
            text="Settings",
            icon="settings",
            bootstyle="primary-outline",
            pill=True,
            height=30,
            padx=12,
            command=lambda: self.open_settings(),
        )
        self.btn_settings.pack(side="right")

        self.btn_theme = mtk.Button(
            bar,
            text="",
            icon="sun" if palette().mode == "dark" else "moon",
            bootstyle="primary-ghost",
            pill=True,
            width=32,
            height=30,
            padx=0,
            command=self._toggle_light_dark,
        )
        self.btn_theme.pack(side="right", padx=(0, 6))
        mtk.Tooltip(self.btn_theme, "Switch Light / Dark mode")

        self.btn_cmd = mtk.Button(
            bar,
            text="Commands  Ctrl+K",
            icon="command",
            bootstyle="primary-subtle",
            pill=True,
            height=30,
            padx=12,
            command=lambda: self.palette_modal.show(),
        )
        self.btn_cmd.pack(side="right", padx=(0, 8))

        self._header_dl_indicator = DownloadingIndicator(
            bar,
            text="Downloading",
            surface_role="surface",
            icon_size=18,
            pill=True,
            animate=False,
        )
        self._header_dl_visible = False

        Divider(self.topbar).pack(fill="x")

    def _on_download_changed(self) -> None:
        self.cue_panel.on_download_change()
        self._sync_header_download_indicator()

    def _sync_header_download_indicator(self) -> None:
        if not self._alive or not self._header_dl_indicator.winfo_exists():
            return
        dl_active = bool(self.downloads.is_running)
        sb_active = bool(self.songbook_downloads.is_running)
        mtg_dialog_loading = bool(
            self._meetings_win is not None
            and self._meetings_win.winfo_exists()
            and self._meetings_win.panel.is_loading
        )
        active = dl_active or sb_active or self._meetings_prefetching or mtg_dialog_loading
        if active:
            if dl_active:
                pct = int(round(self.downloads.overall * 100.0))
                self._header_dl_indicator.set_detail(f"{pct}%" if pct > 0 else "")
            elif sb_active:
                self._header_dl_indicator.set_detail(
                    f"{self.songbook_downloads.done_count}/{self.songbook_downloads.total_count} songs"
                )
            elif mtg_dialog_loading and self._meetings_win is not None:
                self._header_dl_indicator.set_detail(self._meetings_win.panel.loading_detail)
            else:
                self._header_dl_indicator.set_detail("Meetings")
            if not self._header_dl_visible:
                self._header_dl_indicator.pack(side="right", padx=(0, 8))
                self._header_dl_visible = True
            self._header_dl_indicator.start()
        else:
            if self._header_dl_visible:
                self._header_dl_indicator.stop()
                self._header_dl_indicator.pack_forget()
                self._header_dl_visible = False

    def prefetch_weekly_meetings(self) -> None:
        """Automatically pull the current week's jw.org meeting media in the background."""
        if self._meetings_prefetching or self._meetings_bundle is not None:
            return
        self._meetings_prefetching = True
        self._sync_header_download_indicator()

        def _worker() -> None:
            try:
                bundle = JWMeetingsFetcher.fetch_week(None, self.media.library, language="E")
                self._meetings_bundle = bundle
            except Exception:
                pass
            finally:
                self._meetings_prefetching = False
                self._schedule_ui(self._sync_header_download_indicator)

        threading.Thread(target=_worker, name="signalwin-jw-meetings-prefetch", daemon=True).start()

    def open_meetings(self, *, auto_fetch: bool = True) -> MeetingsDialog:
        if self._meetings_win is not None and self._meetings_win.winfo_exists():
            self._meetings_win.lift()
            return self._meetings_win

        def _on_bundle(b: WeeklyMeetingsBundle) -> None:
            self._meetings_bundle = b

        self._meetings_win = MeetingsDialog(
            self.root,
            media=self.media,
            downloads=self.downloads,
            songbook_downloads=self.songbook_downloads,
            initial_bundle=self._meetings_bundle,
            on_bundle_loaded=_on_bundle,
            on_cues_created=self._refresh_all,
            on_loading_changed=lambda _busy: self._schedule_ui(self._sync_header_download_indicator),
            auto_fetch=auto_fetch,
        )
        return self._meetings_win

    def _show_file_menu(self) -> None:
        m = mtk.ContextMenu(self.root, width=250)
        m.add_command("New Cue List", command=self._cmd_new, icon="file_plus", accelerator="Ctrl+N")
        m.add_command("Open Cue List…", command=self._cmd_open, icon="folder_open", accelerator="Ctrl+O")
        if self.settings.get_bool("jw.mode", False):
            m.add_separator()
            m.add_command("Import JWPUB…", command=lambda: self._cmd_import_jwpub(None), icon="book_marked", accelerator="Ctrl+Shift+I")
            m.add_command("Open JW Library Playlist…", command=lambda: self._cmd_import_playlist(None), icon="list_music")
        m.add_separator()
        m.add_command("Save Cue List", command=self._cmd_save, icon="save", accelerator="Ctrl+S")
        m.add_command("Save Cue List As…", command=self._cmd_save_as, icon="save_all", accelerator="Ctrl+Shift+S")
        m.add_separator()
        m.add_command("Export Cue Pack (with media)…", command=self._cmd_export_pack, icon="package")
        m.add_command("Open Cue Pack…", command=self._cmd_open_pack, icon="package_open")
        m.add_separator()
        m.add_command("Exit SignalWin", command=self._on_close_request, icon="log_out", bootstyle="danger")
        m.show_under(self.btn_file)

    def _show_edit_menu(self) -> None:
        m = mtk.ContextMenu(self.root, width=220)
        m.add_command("Select All Cues", command=self.cue_panel.select_all_toggle, icon="check_all", accelerator="Ctrl+A")
        m.add_command("Remove Selected Cues", command=self.cue_panel.remove_selected, icon="trash_2", accelerator="Del", bootstyle="danger")
        m.add_separator()
        m.add_command("Settings…", command=lambda: self.open_settings(), icon="settings", accelerator="Ctrl+,")
        m.show_under(self.btn_edit)

    def _show_switcher_menu(self) -> None:
        m = mtk.ContextMenu(self.root, width=255)
        m.add_command("Cut to Program", command=lambda: self.media.take(SwitchTransition.CUT), icon="zap", accelerator="Enter", bootstyle="danger")
        m.add_command("Fade to Program", command=lambda: self.media.take(SwitchTransition.FADE), icon="blend", accelerator="Shift+Enter", bootstyle="primary")
        m.add_command("Fade Out to Idle Screen", command=self.media.fade_out, icon="moon", accelerator="Ctrl+.")
        m.add_command("Go to Idle Screen Now", command=self.media.idle_screen_command, icon="monitor_off", accelerator="Esc")
        m.add_separator()
        m.add_command("Stage Next Cue", command=self.media.stage_next, icon="chevron_down", accelerator="Ctrl+Down")
        m.add_command("Stage Previous Cue", command=self.media.stage_previous, icon="chevron_up", accelerator="Ctrl+Up")
        m.add_command("Go Live with Next Cue", command=self.media.next_cue, icon="skip_forward", accelerator="Ctrl+Right")
        m.add_command("Go Live with Previous Cue", command=self.media.previous_cue, icon="skip_back", accelerator="Ctrl+Left")
        m.add_separator()
        m.add_command("Play / Pause Program", command=self.media.play_pause, icon="circle_play", accelerator="Space")
        m.add_command("Play / Pause Preview", command=self.media.check_preview, icon="play", accelerator="Alt+Space")
        m.add_separator()
        m.add_command("Camera Box On / Off", command=self.media.camera_box.toggle, icon="picture_in_picture", accelerator="Ctrl+B")
        m.show_under(self.btn_switcher)

    def _show_help_menu(self) -> None:
        m = mtk.ContextMenu(self.root, width=220)
        m.add_command("SignalWin Manual", command=lambda: self.open_settings("Manual"), icon="book_text", accelerator="F1")
        m.add_command("Check for Updates…", command=lambda: self.check_for_updates_async(interactive=True), icon="cloud_download")
        m.add_separator()
        m.add_command("About SignalWin", command=lambda: self.open_settings("About"), icon="info")
        m.show_under(self.btn_help)

    def _run_startup_update_check(self) -> None:
        self._update_check_job = None
        if self._alive:
            self.check_for_updates_async(interactive=False)

    def check_for_updates_async(self, *, interactive: bool = False) -> None:
        """Check GitHub Releases (asteng88/SignalWin) in a background thread."""
        if self._checking_updates or not self._alive:
            return
        self._checking_updates = True
        if interactive:
            mtk.Toast.show(self.root, "Checking for Updates", "Contacting GitHub Releases…", bootstyle="info")

        def _worker() -> None:
            res = check_for_updates()
            safe_after(self.root, lambda r=res, inter=interactive: self._on_update_check_done(r, interactive=inter))

        threading.Thread(target=_worker, name="signalwin-update-check", daemon=True).start()

    def _prepare_update_relaunch(self) -> None:
        self.shutdown()
        if callable(self._on_prepare_relaunch):
            try:
                self._on_prepare_relaunch()
            except Exception:
                pass

    def _on_update_check_done(self, res: CheckResult, *, interactive: bool) -> None:
        self._checking_updates = False
        if not self._alive or not self.root.winfo_exists():
            return
        if res.status is CheckStatus.UPDATE_AVAILABLE and res.release is not None:
            skipped = self.settings.get_str("updates.skippedVersion", "")
            if not interactive and skipped == res.release.version:
                return
            if self._update_win is not None and self._update_win.winfo_exists():
                self._update_win.lift()
                return
            self._update_win = UpdateDialog(
                self.root,
                res.release,
                self.settings,
                on_prepare_relaunch=self._prepare_update_relaunch,
            )
            return
        if not interactive:
            return
        if res.status is CheckStatus.UP_TO_DATE:
            mtk.Toast.show(
                self.root,
                "Up to Date",
                f"SignalWin v{res.current_version} is the latest release.",
                bootstyle="success",
            )
        elif res.status is CheckStatus.NO_RELEASES:
            mtk.Toast.show(
                self.root,
                "No Releases Found",
                f"SignalWin v{res.current_version} — no GitHub releases published yet.",
                bootstyle="info",
            )
        else:
            mtk.Toast.show(
                self.root,
                "Update Check Failed",
                res.error or "Could not check GitHub Releases.",
                bootstyle="warning",
            )

    # --- Main Studio Workspace (Clean non-clipping 3-tier right pane + sleek custom splitters) ---

    def _build_workspace(self) -> None:
        self.workspace = mtk.Frame(self.root, surface_role="bg")
        self.workspace.pack(side="top", fill="both", expand=True)

        # Left Cue List container (resizable via custom 4px splitter)
        self.left_host = mtk.Frame(self.workspace, surface_role="surface", width=self._left_width)
        self.left_host.pack(side="left", fill="y")
        self.left_host.pack_propagate(False)

        self.cue_panel = CueListPanel(
            self.left_host,
            media=self.media,
            downloads=self.downloads,
            callbacks={
                "open_screen_picker": self._cmd_open_screen_picker,
                "open_meetings": self.open_meetings,
                "open_song_picker": lambda: SongPickerDialog(self.root, self.media, self.songbook_downloads),
                "open_video_picker": lambda: VideoPickerDialog(self.root, self.media),
                "open_study_bible": lambda: StudyBibleDialog(self.root, self.media),
                "open_bible_audio": lambda: BibleAudioDialog(self.root, self.media),
                "open_bible_verse": lambda: BibleVerseDialog(self.root, self.media),
                "add_welcome_cue": self._cmd_add_welcome_cue,
                "open_countdown_dialog": self._cmd_add_countdown,
                "edit_countdown_cue": self._cmd_edit_countdown,
                "import_jwpub": self._cmd_import_jwpub,
                "import_playlist": self._cmd_import_playlist,
                "on_selection_change": self._on_cue_selection_changed,
                "focus_playback_tab": lambda: self.bottom_tabs.select_playback_tab(),
            },
        )
        self.cue_panel.pack(fill="both", expand=True)

        # Sleek dark/light vertical splitter handle
        self.v_sash = tk.Frame(self.workspace, width=4, bg=palette().divider, cursor="sb_h_double_arrow")
        self.v_sash.pack(side="left", fill="y")
        self.v_sash.bind("<B1-Motion>", self._drag_left_sash)

        # Right Studio Column: BottomTabs (fixed/resizable) + ControlBar (ALWAYS visible!) + Monitors (expand!)
        self.right_col = mtk.Frame(self.workspace, surface_role="bg")
        self.right_col.pack(side="left", fill="both", expand=True)

        # Pack bottom tiers FIRST so ControlBar and BottomTabs can NEVER be pushed off-screen!
        self.bottom_host = mtk.Frame(self.right_col, surface_role="bg", height=self._bottom_height)
        self.bottom_host.pack(side="bottom", fill="x")
        self.bottom_host.pack_propagate(False)

        self.bottom_tabs = BottomTabs(
            self.bottom_host,
            media=self.media,
            displays=self.displays,
            screens=self.screens,
            vcam=self.vcam,
            get_selected_cue=lambda: self.cue_panel.selected_single_item,
            open_settings=self.open_settings,
            toggle_viewer_window=self.viewers.toggle,
            is_viewer_open=self.viewers.is_open,
        )
        self.bottom_tabs.pack(fill="both", expand=True)

        # Sleek horizontal splitter handle above BottomTabs
        self.h_sash = tk.Frame(self.right_col, height=4, bg=palette().divider, cursor="sb_v_double_arrow")
        self.h_sash.pack(side="bottom", fill="x")
        self.h_sash.bind("<B1-Motion>", self._drag_bottom_sash)

        # Dedicated Broadcast Switcher Control Bar (packed right above BottomTabs — ALWAYS visible!)
        self.control_bar = ControlBar(
            self.right_col,
            self.media,
            self.recorder,
            get_selected_cue=lambda: self.cue_panel.selected_single_item,
            on_preview_changed=self._sync_selection_to_preview,
        )
        self.control_bar.pack(side="bottom", fill="x")

        # Studio Monitor Stage (fills all remaining space above ControlBar)
        sbg = monitor_stage_bg()
        self.stage = tk.Frame(self.right_col, bg=sbg, padx=14, pady=6)
        self.stage.pack(side="top", fill="both", expand=True)
        self._last_stage_layout: tuple[int, int, str, bool] | None = None

        # Multiview panel at bottom of stage (exact 16:9 camera tiles)
        self.multiview_panel = MultiviewPanel(
            self.stage,
            self.media,
            on_enlarge_camera=lambda cid: self._toggle_large(LargeView.camera(cid)),
            on_layout_change=self._on_cameras_visibility_changed,
        )
        self.multiview_panel.pack(side="bottom", fill="x")

        # Preview & Program monitors host — centers compact 16:9 monitors above cameras
        self.monitors_host = tk.Frame(self.stage, bg=sbg)
        self.monitors_host.pack(side="top", fill="both", expand=True)

        self.monitors_row = tk.Frame(self.monitors_host, bg=sbg)
        self.monitors_row.pack(expand=True)

        # PREVIEW column
        self.pvw_col = tk.Frame(self.monitors_row, bg=sbg)
        self.pvw_col.grid(row=0, column=0, sticky="n", padx=(0, 10))
        self.pvw_hdr_row = tk.Frame(self.pvw_col, bg=sbg)
        self.pvw_hdr_row.pack(fill="x", pady=(0, 4))
        self.pvw_hdr = tk.Label(self.pvw_hdr_row, text="●  PREVIEW", bg=sbg, fg=COLOR_GREEN, font=("Segoe UI", 9, "bold"))
        self.pvw_hdr.pack(side="left")
        self.pvw_cue_lbl = tk.Label(self.pvw_hdr_row, text="", bg=sbg, fg=palette().fg_muted, font=("Segoe UI", 8))
        self.pvw_cue_lbl.pack(side="right")

        self.pvw_audio_row = tk.Frame(self.pvw_col, bg=sbg)
        self.pvw_audio_row.pack(side="bottom", fill="x", pady=(2, 0))
        self.pvw_mute_btn = mtk.Button(
            self.pvw_audio_row,
            text="PVW",
            icon="volume_off",
            bootstyle="primary-subtle",
            pill=True,
            width=74,
            height=22,
            padx=8,
            command=lambda: self.media.set_preview_muted(not self.media.preview_muted),
        )
        self.pvw_mute_btn.pack(side="left", padx=(0, 6))
        self.pvw_vol_slider = mtk.Slider(
            self.pvw_audio_row,
            from_=0.0,
            to=100.0,
            value=self.media.preview_volume * 100.0,
            bootstyle="success",
            show_value=False,
            width=80,
            height=22,
            command=lambda pct: self.media.set_preview_volume(pct / 100.0),
        )
        self.pvw_vol_slider.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.pvw_meter = LevelMeter(self.pvw_audio_row, width=78, height=13, bg_override=sbg)
        self.pvw_meter.pack(side="right")

        self.pvw_seek = SeekBar(self.pvw_col, on_seek=lambda s: self.media.preview_deck.seek(s), bootstyle="success")
        self.pvw_seek.pack(side="bottom", fill="x", pady=(4, 0))

        self.pvw_canvas = MonitorCanvas(
            self.pvw_col,
            self.media,
            is_program=False,
            on_toggle_large=lambda: self._toggle_large(LargeView.preview()),
        )
        self.pvw_canvas.configure(width=384, height=216)
        self.pvw_canvas.pack(side="top")

        # PROGRAM column
        self.pgm_col = tk.Frame(self.monitors_row, bg=sbg)
        self.pgm_col.grid(row=0, column=1, sticky="n", padx=(10, 0))
        self.pgm_hdr_row = tk.Frame(self.pgm_col, bg=sbg)
        self.pgm_hdr_row.pack(fill="x", pady=(0, 4))
        self.pgm_hdr = tk.Label(self.pgm_hdr_row, text="●  PROGRAM", bg=sbg, fg=COLOR_RED, font=("Segoe UI", 9, "bold"))
        self.pgm_hdr.pack(side="left")
        self.pgm_cue_lbl = tk.Label(self.pgm_hdr_row, text="Idle Screen", bg=sbg, fg=palette().fg_muted, font=("Segoe UI", 8))
        self.pgm_cue_lbl.pack(side="right")

        self.pgm_audio_row = tk.Frame(self.pgm_col, bg=sbg)
        self.pgm_audio_row.pack(side="bottom", fill="x", pady=(2, 0))
        self.pgm_mute_btn = mtk.Button(
            self.pgm_audio_row,
            text="PGM",
            icon="volume",
            bootstyle="primary-subtle",
            pill=True,
            width=74,
            height=22,
            padx=8,
            command=lambda: self.media.set_muted(not self.media.is_muted),
        )
        self.pgm_mute_btn.pack(side="left", padx=(0, 6))
        self.pgm_vol_slider = mtk.Slider(
            self.pgm_audio_row,
            from_=0.0,
            to=100.0,
            value=self.media.volume * 100.0,
            bootstyle="danger",
            show_value=False,
            width=80,
            height=22,
            command=lambda pct: self.media.set_volume(pct / 100.0),
        )
        self.pgm_vol_slider.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.pgm_meter = LevelMeter(self.pgm_audio_row, width=78, height=13, bg_override=sbg)
        self.pgm_meter.pack(side="right")

        self.pgm_seek = SeekBar(self.pgm_col, on_seek=lambda s: self.media.program_deck.seek(s), bootstyle="danger")
        self.pgm_seek.pack(side="bottom", fill="x", pady=(4, 0))

        self.pgm_canvas = MonitorCanvas(
            self.pgm_col,
            self.media,
            is_program=True,
            on_toggle_large=lambda: self._toggle_large(LargeView.program()),
        )
        self.pgm_canvas.configure(width=384, height=216)
        self.pgm_canvas.pack(side="top")

        self.stage.bind("<Configure>", self._on_stage_configure)

    def _drag_left_sash(self, e: tk.Event) -> None:
        new_w = max(410, min(620, e.x_root - self.workspace.winfo_rootx()))
        self._left_width = new_w
        self.left_host.configure(width=new_w)

    def _drag_bottom_sash(self, e: tk.Event) -> None:
        self._cancel_bottom_slide()
        total_bottom = self.right_col.winfo_rooty() + self.right_col.winfo_height()
        max_h = max(360, self.right_col.winfo_height() - 260) if self.right_col.winfo_height() > 400 else 540
        new_h = max(140, min(max_h, total_bottom - e.y_root))
        self._bottom_height = new_h
        if self.media.multiview.show_cameras:
            self._bottom_base_height = new_h
        else:
            self._bottom_base_height = max(140, new_h - self._cam_slide_delta)
        self.bottom_host.configure(height=new_h)

    def _cancel_bottom_slide(self) -> None:
        if self._slide_job is not None:
            try:
                self.root.after_cancel(self._slide_job)
            except tk.TclError:
                pass
            self._slide_job = None

    def _on_cameras_visibility_changed(self, animate: bool = True) -> None:
        """Slide the ControlBar + BottomTabs up when cameras fold away, and back down when shown."""
        if not self._alive or not self.bottom_host.winfo_exists():
            return
        self._cancel_bottom_slide()

        # Estimate the exact height freed/needed by the 4-tile 16:9 camera row
        tile_h = self.multiview_panel._tile_size[1]
        if tile_h > 40:
            self._cam_slide_delta = tile_h + 4

        rc_h = self.right_col.winfo_height()
        max_h = max(360, rc_h - 270) if rc_h > 400 else 540

        if self.media.multiview.show_cameras:
            target_h = max(140, min(max_h, self._bottom_base_height))
        else:
            target_h = max(140, min(max_h, self._bottom_base_height + self._cam_slide_delta))

        if not animate or abs(target_h - self._bottom_height) < 3:
            self._bottom_height = target_h
            self.bottom_host.configure(height=target_h)
            self._last_stage_layout = None
            self._layout_stage()
            return

        start_h = self._bottom_height
        steps = 9

        def _step(idx: int) -> None:
            if not self._alive or not self.bottom_host.winfo_exists():
                self._slide_job = None
                return
            t = idx / steps
            eased = 1.0 - (1.0 - t) ** 3  # smooth ease-out cubic
            cur_h = int(round(start_h + (target_h - start_h) * eased))
            self._bottom_height = cur_h
            self.bottom_host.configure(height=cur_h)
            if idx < steps:
                self._slide_job = self.root.after(15, lambda: _step(idx + 1))
            else:
                self._slide_job = None
                self._last_stage_layout = None
                self._layout_stage()

        _step(1)

    def _build_statusbar(self) -> None:
        self.status_bar = mtk.StatusBar(
            self.root,
            status_text="Ready  ·  Press Enter to Cut, Shift+Enter to Fade, Esc for Idle, Ctrl+K for Commands",
            show_stats=False,
        )
        self.status_bar.pack(side="bottom", fill="x")

    def _build_command_palette(self) -> None:
        self.palette_modal = mtk.CommandPalette(self.root, placeholder="Search SignalWin actions…", bootstyle="primary")
        self.palette_modal.bind_shortcut("<Control-k>")
        self.palette_modal.register("Cut Preview to Program", lambda: self.media.take(SwitchTransition.CUT), category="Switcher", icon="zap", shortcut="Enter")
        self.palette_modal.register("Fade Preview to Program", lambda: self.media.take(SwitchTransition.FADE), category="Switcher", icon="blend", shortcut="Shift+Enter")
        self.palette_modal.register("Fade Out to Idle Screen", self.media.fade_out, category="Switcher", icon="moon", shortcut="Ctrl+.")
        self.palette_modal.register("Play / Pause Program", self.media.play_pause, category="Switcher", icon="circle_play", shortcut="Space")
        self.palette_modal.register("Toggle Camera Box", self.media.camera_box.toggle, category="Camera", icon="picture_in_picture", shortcut="Ctrl+B")
        self.palette_modal.register("Start / Stop Recording", self.recorder.toggle, category="Recording", icon="record_disc")
        self.palette_modal.register("Add Countdown Timer…", self._cmd_add_countdown, category="Cues", icon="timer")
        self.palette_modal.register("Add Screen Cue…", self._cmd_open_screen_picker, category="Cues", icon="screen_share")
        self.palette_modal.register("Save Cue List", self._cmd_save, category="File", icon="save", shortcut="Ctrl+S")
        self.palette_modal.register("Open Cue List…", self._cmd_open, category="File", icon="folder_open", shortcut="Ctrl+O")
        self.palette_modal.register("Open Settings", lambda: self.open_settings(), category="Settings", icon="settings", shortcut="Ctrl+,")
        self.palette_modal.register("Check for Updates", lambda: self.check_for_updates_async(interactive=True), category="Help", icon="cloud_download")
        self.palette_modal.register("Toggle Light / Dark Theme", self._toggle_light_dark, category="Theme", icon="sun")

    # --- Theme Sync ---

    def _toggle_light_dark(self) -> None:
        new_mode = AppearanceMode.LIGHT if palette().mode == "dark" else AppearanceMode.DARK
        self.settings.set("appearance.mode", new_mode.value)
        self._apply_appearance(new_mode)

    def _apply_appearance(self, mode: AppearanceMode) -> None:
        apply_modernttk_theme(self.root, mode)

    def _on_theme_change(self, p: mtk.ThemePalette) -> None:
        if not self._alive:
            return
        try:
            self.root.configure(bg=p.bg)
            apply_windows_titlebar(self.root, p.mode == "dark")
            if self._brand_lbl is not None:
                self._brand_lbl.configure(bg=p.surface)
            self.btn_theme.configure_button(icon="sun" if p.mode == "dark" else "moon")
            self.v_sash.configure(bg=p.divider)
            self.h_sash.configure(bg=p.divider)
            sbg = monitor_stage_bg()
            for fr in (self.stage, self.monitors_host, self.monitors_row, self.pvw_col, self.pvw_hdr_row, self.pvw_audio_row, self.pgm_col, self.pgm_hdr_row, self.pgm_audio_row):
                fr.configure(bg=sbg)
            self.pvw_hdr.configure(bg=sbg)
            self.pgm_hdr.configure(bg=sbg)
            self.pvw_cue_lbl.configure(bg=sbg, fg=p.fg_muted)
            self.pgm_cue_lbl.configure(bg=sbg, fg=p.fg_muted)
            self.pvw_meter.set_bg(sbg)
            self.pgm_meter.set_bg(sbg)
        except tk.TclError:
            pass

    # --- Responsive 16:9 Stage Layout & Large View ---

    def _on_stage_configure(self, _e: tk.Event) -> None:
        self._resizing_until = time.monotonic() + 0.16
        if self._stage_resize_job is not None:
            try:
                self.root.after_cancel(self._stage_resize_job)
            except tk.TclError:
                pass
        try:
            self._stage_resize_job = self.root.after(18, self._flush_stage_layout)
        except tk.TclError:
            self._stage_resize_job = None

    def _flush_stage_layout(self) -> None:
        self._stage_resize_job = None
        self._layout_stage()

    def _layout_stage(self) -> None:
        """Keep Preview/Program compact 16:9 and the 4 camera tiles underneath larger & exact 16:9."""
        if not self._alive or not self.stage.winfo_exists() or self._slide_job is not None:
            return
        sw_raw = self.stage.winfo_width()
        sh_raw = self.stage.winfo_height()
        if sw_raw < 100 or sh_raw < 100:
            return

        lv = self.media.large_view
        lv_key = "none" if lv is None else f"{lv.kind.value}:{lv.camera_id or ''}"
        show_cams = self.media.multiview.show_cameras
        sig = (sw_raw, sh_raw, lv_key, show_cams)
        if sig == self._last_stage_layout:
            return
        self._last_stage_layout = sig

        sw = max(460, sw_raw - 32)
        sh = max(240, sh_raw - 12)

        # 1. Size the 4 camera tiles to exact 16:9 (generous height, never squished)
        if show_cams:
            max_tile_w = max(112, (sw - 36) // 4)
            nat_tile_h = round(max_tile_w * 9 / 16)
            tile_h = min(nat_tile_h, max(84, int(sh * 0.35)), 180)
            tile_w = min(max_tile_w, round(tile_h * 16 / 9))
            tile_h = max(63, round(tile_w * 9 / 16))
            self.multiview_panel.set_tile_size(tile_w, tile_h)
            self._cam_slide_delta = tile_h + 4
            multiview_h = tile_h + 26
        else:
            multiview_h = 26

        # 2. Size Preview & Program monitors compactly at exact 16:9 above the camera bar
        chrome_h = 74  # header + seek bar + audio row + vertical gaps
        avail_mon_h = max(110, sh - multiview_h - chrome_h - 4)
        avail_pair_w = max(360, sw - 20)

        def _fit_16_9(max_w: int, max_h: int) -> tuple[int, int]:
            w = min(max_w, round(max_h * 16 / 9))
            h = max(90, round(w * 9 / 16))
            w = max(160, round(h * 16 / 9))
            return w, h

        if lv is None:
            # Compact studio proportion (~41% of stage width each, exact 16:9)
            cap_w = int(avail_pair_w * 0.42)
            pvw_w, pvw_h = _fit_16_9(cap_w, avail_mon_h)
            pgm_w, pgm_h = pvw_w, pvw_h
        elif lv.kind is LargeViewKind.PREVIEW:
            pvw_w, pvw_h = _fit_16_9(int(avail_pair_w * 0.68), avail_mon_h)
            pgm_w, pgm_h = _fit_16_9(int(avail_pair_w * 0.28), avail_mon_h)
        elif lv.kind is LargeViewKind.PROGRAM:
            pvw_w, pvw_h = _fit_16_9(int(avail_pair_w * 0.28), avail_mon_h)
            pgm_w, pgm_h = _fit_16_9(int(avail_pair_w * 0.68), avail_mon_h)
        else:
            pvw_w, pvw_h = _fit_16_9(int(avail_pair_w * 0.56), avail_mon_h)
            pgm_w, pgm_h = _fit_16_9(int(avail_pair_w * 0.36), avail_mon_h)

        self.pvw_canvas.configure(width=pvw_w, height=pvw_h)
        self.pgm_canvas.configure(width=pgm_w, height=pgm_h)

    def _toggle_large(self, target: LargeView) -> None:
        self.media.large_view = None if self.media.large_view == target else target
        self._apply_large_view_weights()

    def _apply_large_view_weights(self) -> None:
        self._last_stage_layout = None
        self._layout_stage()

    # --- Shortcuts ---

    def _is_typing_in_text(self) -> bool:
        w = self.root.focus_get()
        return isinstance(w, (tk.Entry, tk.Text))

    def _guard(self, fn) -> None:
        if not self._is_typing_in_text():
            fn()

    def _bind_shortcuts(self) -> None:
        r = self.root
        r.bind("<Return>", lambda _e: self._guard(lambda: self.media.take(SwitchTransition.CUT)))
        r.bind("<Shift-Return>", lambda _e: self._guard(lambda: self.media.take(SwitchTransition.FADE)))
        r.bind("<Escape>", lambda _e: self._guard(self._cmd_esc))
        r.bind("<space>", lambda _e: self._guard(self.media.play_pause))
        r.bind("<Alt-space>", lambda _e: self._guard(self.media.check_preview))
        r.bind("<Control-period>", lambda _e: self.media.fade_out())
        r.bind("<Control-Down>", lambda _e: self.media.stage_next())
        r.bind("<Control-Up>", lambda _e: self.media.stage_previous())
        r.bind("<Control-Right>", lambda _e: self.media.next_cue())
        r.bind("<Control-Left>", lambda _e: self.media.previous_cue())
        r.bind("<Control-b>", lambda _e: self._guard(self.media.camera_box.toggle))
        r.bind("<Control-B>", lambda _e: self._guard(self.media.camera_box.toggle))
        r.bind("<Control-n>", lambda _e: self._cmd_new())
        r.bind("<Control-o>", lambda _e: self._cmd_open())
        r.bind("<Control-s>", lambda _e: self._cmd_save())
        r.bind("<Control-S>", lambda _e: self._cmd_save_as())
        r.bind("<Control-a>", lambda _e: self._guard(self.cue_panel.select_all_toggle))
        r.bind("<Delete>", lambda _e: self._guard(self.cue_panel.remove_selected))
        r.bind("<Up>", lambda _e: self._guard(lambda: self.cue_panel.move_selection_step(-1)))
        r.bind("<Down>", lambda _e: self._guard(lambda: self.cue_panel.move_selection_step(1)))
        r.bind("<Control-comma>", lambda _e: self.open_settings())
        r.bind("<F1>", lambda _e: self.open_settings("Manual"))
        r.bind("<Control-Shift-I>", lambda _e: self._cmd_import_jwpub(None) if self.settings.get_bool("jw.mode", False) else None)

    def _cmd_esc(self) -> None:
        self.media.idle_screen_command()
        self._apply_large_view_weights()

    # --- File & Dialog Actions ---

    def _cmd_new(self) -> None:
        if self.media.has_unsaved_changes and self.media.media_items:
            dlg = mtk.Dialog(self.root, title="New Cue List?", message="Discard unsaved changes and start a new cue list?", confirm_text="Discard & New", bootstyle="warning")
            self.root.wait_window(dlg)
            if not dlg.result:
                return
        self.cue_panel.selection.clear()
        self.media.new_list()

    def _cmd_open(self) -> None:
        f = filedialog.askopenfilename(parent=self.root, title="Open Cue List", filetypes=[("SignalVue Cue Lists", "*.signalvue"), ("All files", "*.*")])
        if not f:
            return
        try:
            self.cue_panel.selection.clear()
            self.media.open_list(Path(f))
            mtk.Toast.show(self.root, "Cue List Opened", Path(f).name, bootstyle="success")
        except Exception as exc:
            mtk.Toast.show(self.root, "Open Failed", str(exc), bootstyle="danger")

    def _cmd_save(self) -> None:
        if self.media.list_url is None:
            self._cmd_save_as()
            return
        try:
            p = self.media.save_list()
            mtk.Toast.show(self.root, "Saved", p.name, bootstyle="success")
        except Exception as exc:
            mtk.Toast.show(self.root, "Save Failed", str(exc), bootstyle="danger")

    def _cmd_save_as(self) -> None:
        f = filedialog.asksaveasfilename(parent=self.root, title="Save Cue List As", defaultextension=".signalvue", filetypes=[("SignalVue Cue Lists", "*.signalvue")])
        if not f:
            return
        try:
            p = self.media.save_list(Path(f))
            mtk.Toast.show(self.root, "Saved", p.name, bootstyle="success")
        except Exception as exc:
            mtk.Toast.show(self.root, "Save Failed", str(exc), bootstyle="danger")

    def _cmd_export_pack(self) -> None:
        if not self.media.media_items:
            return
        f = filedialog.asksaveasfilename(parent=self.root, title="Export Cue Pack", defaultextension=".signalvuepack", filetypes=[("SignalVue Cue Pack", "*.signalvuepack")])
        if not f:
            return

        def _w() -> None:
            try:
                out, has_jw = self.media.export_cue_pack(Path(f))
                msg = f"Exported {out.name}" + (f" ({JWNotice.PACK_REMINDER})" if has_jw else "")
                safe_after(self.root, lambda m=msg: mtk.Toast.show(self.root, "Cue Pack Exported", m, bootstyle="success"))
            except Exception as exc:
                err_msg = str(exc)
                safe_after(self.root, lambda m=err_msg: mtk.Toast.show(self.root, "Export Failed", m, bootstyle="danger"))

        threading.Thread(target=_w, daemon=True).start()

    def _cmd_open_pack(self) -> None:
        f = filedialog.askopenfilename(parent=self.root, title="Open Cue Pack", filetypes=[("SignalVue Cue Pack", "*.signalvuepack"), ("ZIP", "*.zip")])
        if not f:
            return

        def _w() -> None:
            try:
                self.media.open_cue_pack(Path(f))
                fname = Path(f).name
                safe_after(self.root, lambda n=fname: (self.cue_panel.selection.clear(), mtk.Toast.show(self.root, "Cue Pack Opened", n, bootstyle="success")))
            except Exception as exc:
                err_msg = str(exc)
                safe_after(self.root, lambda m=err_msg: mtk.Toast.show(self.root, "Open Pack Failed", m, bootstyle="danger"))

        threading.Thread(target=_w, daemon=True).start()

    def _cmd_open_screen_picker(self) -> None:
        def _on_choose(target: ScreenTarget) -> None:
            self.media.add_cues([MediaItem(name=target.cue_name, path=Path("/"), type=MediaType.SCREEN, screen=target)], apply_defaults=False)

        ScreenPickerDialog(self.root, on_choose=_on_choose)

    def _cmd_add_countdown(self) -> None:
        def _on_save(spec: CountdownSpec, name: str | None) -> None:
            cue = self.media.add_countdown_cue(spec, name=name)
            self.cue_panel.selection = {cue.id}
            self.media.stage(cue)
            self.cue_panel.refresh()
            mtk.Toast.show(
                self.root,
                "Countdown Ready",
                f"“{cue.name}” staged on Preview ({spec.style.title}).",
                bootstyle="primary",
            )

        CountdownDialog(self.root, on_save=_on_save)

    def _cmd_edit_countdown(self, item: MediaItem) -> None:
        if item.countdown is None:
            return

        def _on_save(spec: CountdownSpec, name: str | None) -> None:
            updated = self.media.update_countdown_cue(item.id, spec, name=name)
            if updated is not None:
                self.cue_panel.refresh()
                mtk.Toast.show(
                    self.root,
                    "Countdown Updated",
                    f"“{updated.name}” ({spec.style.title}).",
                    bootstyle="primary",
                )

        CountdownDialog(
            self.root,
            on_save=_on_save,
            initial_spec=item.countdown,
            initial_name=item.name,
            editing=True,
        )

    def _cmd_add_welcome_cue(self) -> None:
        def _done(cue, err: str | None) -> None:
            def _ui() -> None:
                if not self._alive:
                    return
                if err:
                    mtk.Toast.show(self.root, "Welcome Tile", f"Could not create Welcome tile: {err}", bootstyle="danger")
                elif cue is not None:
                    self.cue_panel.selection = {cue.id}
                    self.media.choose(cue)
                    self.cue_panel.refresh()
                    mtk.Toast.show(self.root, "Welcome Tile Ready", f"“{cue.name}” is ready at the top of your cue list.", bootstyle="primary")

            self._schedule_ui(_ui)

        self.media.apply_welcome_config_async(insert_if_missing=True, on_done=_done)

    def _cmd_import_jwpub(self, path: Path | None) -> None:
        if path is None:
            f = filedialog.askopenfilename(parent=self.root, title="Import JWPUB", filetypes=[("JWPUB files", "*.jwpub")])
            if not f:
                return
            path = Path(f)

        def _w() -> None:
            try:
                pub = JWPubImporter.open(path, self.media.library)
                safe_after(self.root, lambda p=pub: JWImportDialog(self.root, self.media, p))
            except Exception as exc:
                err_msg = str(exc)
                safe_after(self.root, lambda m=err_msg: mtk.Toast.show(self.root, "JWPUB Import Failed", m, bootstyle="danger"))

        threading.Thread(target=_w, daemon=True).start()

    def _cmd_import_playlist(self, path: Path | None) -> None:
        if path is None:
            f = filedialog.askopenfilename(parent=self.root, title="Open JW Library Playlist", filetypes=[("JW Library Playlist", "*.jwlplaylist")])
            if not f:
                return
            path = Path(f)

        def _w() -> None:
            try:
                res = JWPlaylistImporter.open(path, self.media.library)
                safe_after(self.root, lambda r=res: PlaylistImportDialog(self.root, self.media, r))
            except Exception as exc:
                err_msg = str(exc)
                safe_after(self.root, lambda m=err_msg: mtk.Toast.show(self.root, "Playlist Import Failed", m, bootstyle="danger"))

        threading.Thread(target=_w, daemon=True).start()

    def open_settings(self, tab: str | None = None) -> None:
        if self._settings_win is not None and self._settings_win.winfo_exists():
            if tab:
                self._settings_win.select_tab(tab)
            self._settings_win.lift()
            return
        self._settings_win = SettingsWindow(
            self.root,
            media=self.media,
            recorder=self.recorder,
            vcam=self.vcam,
            on_appearance_changed=self._apply_appearance,
            on_jw_mode_changed=self._on_jw_mode_changed,
            on_drivers_changed=self.bottom_tabs.refresh_all,
            on_check_updates=lambda: self.check_for_updates_async(interactive=True),
            initial_tab=tab,
        )

    def _on_jw_mode_changed(self, enabled: bool) -> None:
        self.cue_panel.refresh()
        if enabled:
            self.prefetch_weekly_meetings()
        elif self._meetings_win is not None and self._meetings_win.winfo_exists():
            self._meetings_win.destroy()
            self._meetings_win = None

    def _on_viewer_changed(self) -> None:
        self.bottom_tabs.refresh_video_call()

    def _on_cue_selection_changed(self) -> None:
        self.bottom_tabs.refresh_playback()
        self.control_bar.refresh()

    def _sync_selection_to_preview(self, cue_id: str | None) -> None:
        if cue_id and self.media.item_by_id(cue_id) is not None:
            self.cue_panel.selection = {cue_id}
            self.cue_panel.refresh()
            self.bottom_tabs.refresh_playback()

    # --- Reactive Refresh & 30Hz Loop ---

    def _schedule_ui(self, fn) -> None:
        if self._alive:
            safe_after(self.root, fn)

    def _refresh_audio_controls(self) -> None:
        if not self._alive:
            return
        pvw_audible = self.media.routing.preview_device_uid is not None and not self.media.preview_muted and self.media.preview_volume > 0.001
        pgm_audible = not self.media.is_muted and self.media.volume > 0.001
        self.pvw_mute_btn.configure_button(
            text="Muted" if self.media.preview_muted else ("Silent" if self.media.routing.preview_device_uid is None else "PVW"),
            icon="volume" if pvw_audible else "volume_off",
            bootstyle="danger-subtle" if self.media.preview_muted else "primary-subtle",
        )
        self.pgm_mute_btn.configure_button(
            text="Muted" if self.media.is_muted else "PGM",
            icon="volume" if pgm_audible else "volume_off",
            bootstyle="danger-subtle" if not pgm_audible else "primary-subtle",
        )

    def _refresh_all(self) -> None:
        if not self._alive:
            return
        name = self.media.list_name or "Untitled"
        title = f"{name} — Edited · SignalWin" if (self.media.list_name and self.media.has_unsaved_changes) else (f"{name} · SignalWin" if self.media.list_name else "SignalWin")
        self.root.title(title)
        badge_txt = f"{name} • Edited" if self.media.has_unsaved_changes else (self.media.list_name or f"{len(self.media.media_items)} cues")
        self.list_badge.set_text(badge_txt, bootstyle="warning-subtle" if self.media.has_unsaved_changes else "primary-subtle")

        pvw_cue = self.media.preview_deck.cue
        pgm_cue = self.media.program_deck.cue
        self.pvw_hdr.configure(fg=COLOR_GREEN if pvw_cue else palette().fg_muted)
        self.pgm_hdr.configure(fg=COLOR_RED if pgm_cue else palette().fg_muted)
        self.pvw_cue_lbl.configure(text=pvw_cue.name if pvw_cue else "Empty")
        self.pgm_cue_lbl.configure(text=pgm_cue.name if pgm_cue else "Idle Screen")

        self._refresh_audio_controls()

        st_pvw = pvw_cue.name if pvw_cue else "None"
        st_pgm = pgm_cue.name if pgm_cue else "Idle"
        self.status_bar.set_status(f"PVW: {st_pvw}   |   PGM: {st_pgm}   |   {len(self.media.media_items)} cue(s)   ·   Ctrl+K Commands")

        self.cue_panel.refresh()
        self.control_bar.refresh()
        self.bottom_tabs.refresh_playback()

    def _start_render_loop(self) -> None:
        self._render_tick()

    def _render_tick(self) -> None:
        if not self._alive:
            return
        try:
            drain_ui_queue()
            self.media.poll_meters()
            self.pgm_meter.update_from(self.media.meter)
            self.pvw_meter.update_from(self.media.preview_meter)
            self.bottom_tabs.poll_meters()
            self.control_bar.poll_tick()

            pvw_d = self.media.preview_deck
            self.pvw_seek.update_clock(
                enabled=(pvw_d.cue is not None and pvw_d.cue.type is MediaType.VIDEO),
                current=pvw_d.clock.current_time,
                duration=pvw_d.clock.duration,
            )
            pgm_d = self.media.program_deck
            self.pgm_seek.update_clock(
                enabled=(pgm_d.cue is not None and pgm_d.cue.type is MediaType.VIDEO),
                current=pgm_d.clock.current_time,
                duration=pgm_d.clock.duration,
            )

            lv = self.media.large_view
            self.pvw_canvas.render_tick(is_enlarged=(lv is not None and lv.kind is LargeViewKind.PREVIEW))
            self.pgm_canvas.render_tick(is_enlarged=(lv is not None and lv.kind is LargeViewKind.PROGRAM))
            self.multiview_panel.render_tick()
            self.outputs.render_tick()
            self.viewers.render_tick()
        except KeyboardInterrupt:
            self.shutdown()
            try:
                self.root.quit()
            except Exception:
                pass
            return
        except tk.TclError:
            pass
        except Exception:
            if not self._logged_render_err:
                self._logged_render_err = True
                traceback.print_exc(file=sys.stderr)
        if self._alive:
            delay = 75 if time.monotonic() < self._resizing_until else 33
            self._render_job = self.root.after(delay, self._render_tick)

    # --- QuitGuard ---

    def _on_close_request(self) -> None:
        if self.recorder.needs_finishing:
            ok = self.recorder.shut_down(timeout=15.0)
            if not ok:
                dlg = mtk.Dialog(self.root, title="Recording Still Saving", message="SignalWin is still finalizing your recording. Quit anyway?", confirm_text="Quit Anyway", bootstyle="danger")
                self.root.wait_window(dlg)
                if not dlg.result:
                    return
        self.shutdown()
        self.root.destroy()

    def shutdown(self) -> None:
        self._alive = False
        if self._update_check_job is not None:
            try:
                self.root.after_cancel(self._update_check_job)
            except tk.TclError:
                pass
            self._update_check_job = None
        if self._render_job is not None:
            try:
                self.root.after_cancel(self._render_job)
            except tk.TclError:
                pass
            self._render_job = None
        self._cancel_bottom_slide()
        if self._stage_resize_job is not None:
            try:
                self.root.after_cancel(self._stage_resize_job)
            except tk.TclError:
                pass
            self._stage_resize_job = None
        if self._unsub_theme:
            self._unsub_theme()
            self._unsub_theme = None
        self.vcam.stop()
        self.outputs.close_all()
        self.viewers.close_all()
        self.media.shutdown()
        drain_ui_queue()
