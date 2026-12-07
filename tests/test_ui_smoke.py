"""Smoke test for SignalWin ModernTtk Tkinter UI initialization, theme switching, and settings."""

from __future__ import annotations

import tkinter as tk
import types
from pathlib import Path

from PIL import Image

from signalwin.core.camera_hub import enumerate_cameras
from signalwin.core.settings_store import SettingsStore
from signalwin.models.appearance import AppearanceMode
from signalwin.core.media_manager import SwitchTransition
from signalwin.ui.main_window import MainWindow


def test_modern_ttk_main_window_smoke(tmp_path: Path) -> None:
    root = tk.Tk()
    root.withdraw()
    settings = SettingsStore(tmp_path / "ui_settings.json")
    app = MainWindow(
        root,
        settings=settings,
        enable_audio_streams=False,
        auto_discover_cameras=False,
    )
    try:
        root.update_idletasks()
        assert app.media.media_items == []
        assert app._brand_icon is not None
        assert getattr(root, "_signalwin_icon_set", False) is True
        # Add an image cue, stage it, cut it to Program
        img_path = tmp_path / "welcome.png"
        Image.new("RGB", (320, 180), (15, 45, 95)).save(img_path)
        res = app.media.add_files([img_path])
        assert len(res.added) == 1
        assert app.media.stage(res.added[0])
        assert app.media.take(SwitchTransition.CUT)
        assert app.media.current_id == res.added[0].id

        # Verify responsive 16:9 stage layout (Preview, Program, and 4 Camera tiles)
        app._layout_stage()
        root.update_idletasks()
        tw, th = app.multiview_panel._tile_size
        assert abs((tw / th) - (16.0 / 9.0)) < 0.05
        assert th >= 96
        pw = int(app.pvw_canvas["width"])
        ph = int(app.pvw_canvas["height"])
        assert abs((pw / ph) - (16.0 / 9.0)) < 0.05

        # Verify folding cameras slides the bottom section up and unfolding slides it back down
        base_bottom_h = app._bottom_height
        app.multiview_panel._toggle_collapse()
        assert app.media.multiview.show_cameras is False
        app._on_cameras_visibility_changed(animate=False)
        root.update()
        assert app._bottom_height > base_bottom_h + 60
        app.multiview_panel._toggle_collapse()
        assert app.media.multiview.show_cameras is True
        app._on_cameras_visibility_changed(animate=False)
        root.update()
        assert app._bottom_height == base_bottom_h

        # Verify Output & Video Call ModernCards never vertically clip their children
        for tab_name, scroll in (
            ("Output", app.bottom_tabs.output_scroll),
            ("Video Call", app.bottom_tabs.call_scroll),
        ):
            app.bottom_tabs.nb.select(tab_name)
            root.update()
            for ch in scroll.body.winfo_children():
                if hasattr(ch, "_container"):
                    need_h = ch._container.winfo_reqheight() + getattr(ch, "_padding", 0) * 2
                    assert ch.winfo_reqheight() >= need_h - 2, f"{tab_name} card clipped: {ch.winfo_reqheight()} < {need_h}"

        # Toggle Light / Dark ModernTtk themes live
        app._apply_appearance(AppearanceMode.LIGHT)
        root.update_idletasks()
        app._apply_appearance(AppearanceMode.DARK)
        root.update_idletasks()

        # Exercise cue card + visual sequence transition connector box below it
        app.cue_panel.refresh()
        root.update_idletasks()
        children = app.cue_panel.scroll.body.winfo_children()
        assert len(children) == 2  # _CueDashboardCard + _CueTransitionConnector
        conn = children[1]
        assert conn._box_rect is not None
        item = res.added[0]
        EndAction = __import__("signalwin.models.media_item", fromlist=["EndAction"]).EndAction
        app.cue_panel._apply_transition(item, EndAction.STOP, False)
        assert item.on_end is EndAction.STOP
        assert item.hold_seconds == 5.0  # Auto-seeded wait time for static image transitions
        assert item.end_fade is False
        app.cue_panel.refresh()
        root.update_idletasks()
        conn = app.cue_panel.scroll.body.winfo_children()[1]
        assert conn._fade_rect is not None
        fx = (conn._fade_rect[0] + conn._fade_rect[2]) // 2
        fy = (conn._fade_rect[1] + conn._fade_rect[3]) // 2
        conn._on_click(types.SimpleNamespace(x=fx, y=fy, x_root=200, y_root=200))
        assert item.end_fade is True

        # Verify BottomTabs Playback updates in-place (zero widget destroy/rebuild flicker on cue click)
        MediaItem = __import__("signalwin.models.media_item", fromlist=["MediaItem"]).MediaItem
        MediaType = __import__("signalwin.models.media_item", fromlist=["MediaType"]).MediaType
        vid_cue = MediaItem(name="Test Video", path=tmp_path / "v.mp4", type=MediaType.VIDEO, on_end=EndAction.CAMERA, end_fade=True)
        app.media.media_items.append(vid_cue)
        app.cue_panel.selection = {item.id}
        app.bottom_tabs.refresh_playback()
        root.update_idletasks()
        first_title_lbl = app.bottom_tabs._pb_media_ui["title_lbl"]
        first_tiles = dict(app.bottom_tabs._pb_media_ui["tiles"])

        # Click second cue (video) -> same widgets reused in-place, title & selected tile updated
        app.cue_panel.selection = {vid_cue.id}
        app.bottom_tabs.refresh_playback()
        root.update_idletasks()
        assert app.bottom_tabs._pb_media_ui["title_lbl"] is first_title_lbl
        assert app.bottom_tabs._pb_media_ui["tiles"] == first_tiles
        assert "Test Video" in first_title_lbl.cget("text")
        assert first_tiles[EndAction.CAMERA]._selected is True
        assert first_tiles[EndAction.STOP]._selected is False
        app.media.media_items.pop()
        app.cue_panel.selection = {item.id}
        app.bottom_tabs.refresh_playback()

        # Exercise ControlBar Preview lineup controls (step Preview + Cue Picker menu)
        app.control_bar._stage_next()
        root.update_idletasks()
        assert app.media.preview_id == item.id
        assert "#1" in app.control_bar.btn_pvw_cue._text
        app.control_bar._show_preview_cue_menu()
        root.update_idletasks()

        # Exercise Multiview slot context menu & Cue row right-click context menu
        ev = types.SimpleNamespace(x_root=200, y_root=200)
        app.multiview_panel._open_slot_menu(0, ev)
        root.update_idletasks()
        app.cue_panel._show_row_context_menu(res.added[0], ev)
        root.update_idletasks()
        for w in list(root.winfo_children()):
            if isinstance(w, tk.Toplevel):
                w.destroy()

        # Open Settings window and visit Audio + Camera & Microphone tabs
        app.open_settings("Audio")
        assert app._settings_win is not None and app._settings_win.winfo_exists()
        root.update_idletasks()
        app._settings_win.select_tab("Camera & Microphone")
        root.update_idletasks()
        app._settings_win.select_tab("Manual")
        root.update_idletasks()
        from signalwin.ui.markdown_view import MarkdownView
        md_views = [c for c in app._settings_win.content_scroll.body.winfo_children() if isinstance(c, MarkdownView)]
        assert len(md_views) == 1
        assert len(md_views[0].headings) >= 10
        cur_hit, total_hits = md_views[0].find("Countdown")
        assert cur_hit == 1 and total_hits >= 1
        app._settings_win.select_tab("About")
        root.update_idletasks()
        assert app._settings_win._icon_photo is not None
        app._settings_win.destroy()
    finally:
        app.shutdown()
        root.destroy()


def test_camera_enumeration_silent() -> None:
    import os
    import subprocess
    import sys

    # Verify real OS-level C++ stderr stays completely clean even if caller had OPENCV_LOG_LEVEL=WARNING
    env = dict(os.environ)
    env["OPENCV_LOG_LEVEL"] = "WARNING"
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "from signalwin.core.camera_hub import enumerate_cameras, _open_capture_silent; "
            "cams = enumerate_cameras(); "
            "assert isinstance(cams, list); "
            "c = _open_capture_silent(7); c.release()",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert "VIDEOIO(DSHOW)" not in proc.stderr
    assert "VIDEOIO(DSHOW)" not in proc.stdout
    assert "cap.cpp" not in proc.stderr


def test_compositor_render_deck_handles_concurrent_cue_clear() -> None:
    import numpy as np
    from signalwin.core.compositor import _render_deck
    from signalwin.models.media_item import MediaItem, MediaType
    from signalwin.models.pointer_style import PointerStyle
    from signalwin.models.scaling import ScalingMode

    class _RacyDeck:
        def __init__(self) -> None:
            self.cue: MediaItem | None = MediaItem(name="Test", path=Path("/"), type=MediaType.IMAGE)
            self.screen_state = None
            self.screen_message = None
            self.screen_capture = None

        def current_frame(self) -> np.ndarray:
            # Simulate another thread clearing deck.cue mid-render (reproduces compositor.py:237 crash)
            self.cue = None
            return np.zeros((180, 320, 3), dtype=np.uint8)

    out = _render_deck(_RacyDeck(), 320, 180, ScalingMode.FIT, PointerStyle())  # type: ignore[arg-type]
    assert out is not None
    assert out.shape == (180, 320, 3)


def test_app_icon_ico_and_svg_assets() -> None:
    from signalwin.ui.app_icon import app_ico_path, load_app_icon_image

    ico = app_ico_path()
    assert ico is not None and ico.is_file()

    im24 = load_app_icon_image(24)
    im96 = load_app_icon_image(96)
    assert im24 is not None and im24.size == (24, 24) and im24.mode == "RGBA"
    assert im96 is not None and im96.size == (96, 96) and im96.mode == "RGBA"
    # Verify rendered icon has real non-transparent colored content
    assert im96.getbbox() is not None


def test_camera_enumeration_preserves_exact_dshow_indices(monkeypatch) -> None:
    from signalwin.core import camera_hub

    fake_dshow = [
        (0, "Insta360 Link 2", r"\\?\usb#vid_2e1a&pid_4c04#0000"),
        (1, "Integrated IR Webcam", r"\\?\usb#vid_0c45&pid_6a22#ir"),
        (2, "SignalVue", "unitycapture:device_0"),
        (3, "Integrated Webcam", r"\\?\usb#vid_0c45&pid_6a22#rgb"),
    ]
    monkeypatch.setattr(camera_hub, "_enumerate_dshow_devices", lambda: (True, fake_dshow))
    devs = camera_hub.enumerate_cameras()

    # IR and SignalVue virtual cam are excluded, but original DirectShow indices (0 and 3) MUST be preserved!
    assert [d.name for d in devs] == ["Integrated Webcam", "Insta360 Link 2"]
    by_name = {d.name: d for d in devs}
    assert by_name["Insta360 Link 2"].index == 0
    assert by_name["Integrated Webcam"].index == 3
    assert by_name["Insta360 Link 2"].unique_id.startswith("dshow:")
    assert by_name["Insta360 Link 2"].unique_id != by_name["Integrated Webcam"].unique_id
