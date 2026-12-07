"""Comprehensive tests for Screen Cues: Pointer Highlight (settings, tracker, compositor)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from signalwin.core.compositor import render_pointer_overlay
from signalwin.core.screen_capture import ClickRipple, PointerTracker
from signalwin.core.settings_store import SettingsStore
from signalwin.models.pointer_style import (
    CursorMode,
    IdleHide,
    PointerShape,
    PointerSize,
    PointerStyle,
    PointerTint,
)
from signalwin.models.scaling import ScalingMode


def _uniform_canvas(w: int = 320, h: int = 180, rgb: tuple[int, int, int] = (80, 90, 110)) -> np.ndarray:
    arr = np.empty((h, w, 3), dtype=np.uint8)
    arr[:, :] = rgb
    return arr


def test_settings_store_pointer_persistence_and_cache_invalidation(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = SettingsStore(path)

    # Defaults
    default = store.load_pointer_style()
    assert default == PointerStyle(
        shape=PointerShape.HALO,
        tint=PointerTint.YELLOW,
        size=PointerSize.MEDIUM,
        clicks=True,
        cursor=CursorMode.NORMAL,
        idle=IdleHide.NEVER,
    )

    # Mutating returned copy must not silently mutate cached store state
    default.shape = PointerShape.SPOTLIGHT
    assert store.load_pointer_style().shape is PointerShape.HALO

    # Save custom style and verify reload from disk
    custom = PointerStyle(
        shape=PointerShape.SPOTLIGHT,
        tint=PointerTint.BLUE,
        size=PointerSize.LARGE,
        clicks=False,
        cursor=CursorMode.LARGER,
        idle=IdleHide.FIVE,
    )
    store.save_pointer_style(custom)
    assert store.load_pointer_style() == custom

    reloaded = SettingsStore(path)
    assert reloaded.load_pointer_style() == custom

    # Direct key update via set() must immediately invalidate cache
    reloaded.set("screen.pointer.shape", PointerShape.RING.value)
    reloaded.set("screen.pointer.cursor", CursorMode.HIDDEN.value)
    reloaded.set("screen.pointer.idle", IdleHide.TEN.value)
    reloaded.set("screen.pointer.clicks", True)
    updated = reloaded.load_pointer_style()
    assert updated.shape is PointerShape.RING
    assert updated.cursor is CursorMode.HIDDEN
    assert updated.idle is IdleHide.TEN
    assert updated.clicks is True


def test_pointer_tracker_normalization_clicks_and_pruning() -> None:
    tracker = PointerTracker()
    region = (100, 50, 400, 200)

    # Outside region -> None
    tracker.poll(region, record_clicks=True, now=10.0, cursor_pos=(50, 50), left_down=True, right_down=False)
    pos, last_move, ripples = tracker.snapshot(now=10.0)
    assert pos is None
    assert ripples == ()

    # Inside region + left click rising edge
    tracker.poll(region, record_clicks=True, now=10.5, cursor_pos=(300, 150), left_down=True, right_down=False)
    pos, last_move, ripples = tracker.snapshot(now=10.5)
    assert pos == (0.5, 0.5)
    assert last_move == 10.5
    # Left was already down on previous poll outside region -> no false edge
    assert ripples == ()

    # Release and press left -> 1 left ripple
    tracker.poll(region, record_clicks=True, now=10.6, cursor_pos=(300, 150), left_down=False, right_down=False)
    tracker.poll(region, record_clicks=True, now=10.7, cursor_pos=(300, 150), left_down=True, right_down=False)
    # Hold left down -> must NOT fire duplicate ripple
    tracker.poll(region, record_clicks=True, now=10.8, cursor_pos=(300, 150), left_down=True, right_down=True)
    _, last_move, ripples = tracker.snapshot(now=10.8)
    assert len(ripples) == 2
    assert ripples[0].right is False and ripples[0].started_at == 10.7
    assert ripples[1].right is True and ripples[1].started_at == 10.8
    assert last_move == 10.8

    # Expired ripples are pruned automatically in snapshot()
    _, _, expired = tracker.snapshot(now=12.0)
    assert expired == ()

    # record_clicks=False still tracks position without adding ripples
    tracker.poll(region, record_clicks=False, now=12.1, cursor_pos=(200, 100), left_down=False, right_down=False)
    tracker.poll(region, record_clicks=False, now=12.2, cursor_pos=(200, 100), left_down=True, right_down=False)
    pos, _, ripples = tracker.snapshot(now=12.2)
    assert pos == (0.25, 0.25)
    assert ripples == ()


def test_compositor_shapes_halo_ring_spotlight_and_clipping() -> None:
    base = _uniform_canvas(320, 180, (120, 120, 120))
    orig_copy = base.copy()

    # 1. SPOTLIGHT with HIDDEN cursor: bright center cutout, dimmed outside (~55% darker)
    spot_style = PointerStyle(
        shape=PointerShape.SPOTLIGHT,
        tint=PointerTint.YELLOW,
        size=PointerSize.MEDIUM,
        clicks=False,
        cursor=CursorMode.HIDDEN,
        idle=IdleHide.NEVER,
    )
    spot = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=spot_style,
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=10.0,
    )
    # Input must never be mutated in place
    assert np.array_equal(base, orig_copy)
    # Center inside spotlight stays full brightness (120, 120, 120)
    assert tuple(int(c) for c in spot[90, 160]) == (120, 120, 120)
    # Far corner outside spotlight is dimmed to ~45% (~54)
    corner = spot[10, 10]
    assert 48 <= int(corner[0]) <= 60
    assert 48 <= int(corner[1]) <= 60

    # 2. HALO with HIDDEN cursor: center tinted yellow (R, G increased; B reduced relative to yellow tint)
    halo_style = PointerStyle(
        shape=PointerShape.HALO,
        tint=PointerTint.YELLOW,
        size=PointerSize.MEDIUM,
        clicks=False,
        cursor=CursorMode.HIDDEN,
    )
    halo = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=halo_style,
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=10.0,
    )
    hc = halo[90, 160]
    assert int(hc[0]) > 155 and int(hc[1]) > 145 and int(hc[2]) < 95
    # Corner untouched
    assert tuple(int(c) for c in halo[10, 10]) == (120, 120, 120)

    # 3. RING with HIDDEN cursor: interior stays clear (120, 120, 120), rim is tinted blue
    ring_style = PointerStyle(
        shape=PointerShape.RING,
        tint=PointerTint.BLUE,
        size=PointerSize.LARGE,
        clicks=False,
        cursor=CursorMode.HIDDEN,
    )
    ring = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=ring_style,
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=10.0,
    )
    assert tuple(int(c) for c in ring[90, 160]) == (120, 120, 120)
    r = max(8.0, 180.0 * PointerSize.LARGE.radius_fraction)
    # PIL strokes ellipse outline inward from radius r, so peak blue sits on [r-3 .. r]
    rim_band = ring[90, int(160 + r - 3) : int(160 + r + 1)]
    assert int(rim_band[:, 2].max()) > 220  # strong blue on ring perimeter

    # 4. Pillarboxed FIT clipping: black sidebars remain pure black even with Spotlight
    pillar = np.zeros((180, 320, 3), dtype=np.uint8)
    pillar[:, 40:280] = (120, 120, 120)  # 4:3 picture centered in 16:9
    clipped = render_pointer_overlay(
        pillar,
        aspect=4.0 / 3.0,
        scaling=ScalingMode.FIT,
        style=spot_style,
        pointer_on=True,
        position=(0.02, 0.5),
        last_move_at=10.0,
        now=10.0,
    )
    # Left black bar x=0..38 must stay pure black (not painted by spotlight ring)
    assert int(clipped[:, :38].max()) == 0


def test_compositor_cursor_modes_normal_larger_hidden_and_off() -> None:
    base = _uniform_canvas(360, 200, (40, 50, 65))

    def _white_arrow_pixels(img: np.ndarray) -> int:
        # Count bright white pixels belonging to the cursor arrow interior
        return int(np.sum((img[:, :, 0] > 235) & (img[:, :, 1] > 235) & (img[:, :, 2] > 235)))

    hidden = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=PointerStyle(PointerShape.RING, PointerTint.BLUE, PointerSize.MEDIUM, False, CursorMode.HIDDEN),
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=10.0,
    )
    normal = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=PointerStyle(PointerShape.RING, PointerTint.BLUE, PointerSize.MEDIUM, False, CursorMode.NORMAL),
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=10.0,
    )
    larger = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=PointerStyle(PointerShape.RING, PointerTint.BLUE, PointerSize.MEDIUM, False, CursorMode.LARGER),
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=10.0,
    )
    off = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=PointerStyle(PointerShape.HALO, PointerTint.YELLOW, PointerSize.LARGE, True, CursorMode.LARGER),
        pointer_on=False,
        position=(0.5, 0.5),
        last_move_at=10.0,
        ripples=[ClickRipple(0.5, 0.5, False, 9.8)],
        now=10.0,
    )

    n_hidden = _white_arrow_pixels(hidden)
    n_normal = _white_arrow_pixels(normal)
    n_larger = _white_arrow_pixels(larger)
    n_off = _white_arrow_pixels(off)

    assert n_hidden == 0
    assert n_normal > 25
    assert n_larger > n_normal * 2.5
    # Highlight OFF still renders Normal cursor arrow without any yellow halo/ripple
    assert n_off == n_normal
    # No yellow tint from halo when pointer_on=False
    assert not np.any((off[:, :, 0] > 200) & (off[:, :, 1] > 170) & (off[:, :, 2] < 60))


def test_compositor_idle_hide_and_click_ripples() -> None:
    base = _uniform_canvas(320, 180, (50, 60, 75))

    # Idle hide with HIDDEN cursor: visible at 1s, completely gone at 4s (> 3s + 0.5s fade)
    idle_style = PointerStyle(
        shape=PointerShape.HALO,
        tint=PointerTint.RED,
        size=PointerSize.MEDIUM,
        clicks=False,
        cursor=CursorMode.HIDDEN,
        idle=IdleHide.THREE,
    )
    active = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=idle_style,
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=11.0,
    )
    faded = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=idle_style,
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=14.0,
    )
    assert not np.array_equal(active, base)
    assert np.array_equal(faded, base)

    # Idle hide with NORMAL cursor: highlight fades away, normal cursor stays visible
    idle_normal = PointerStyle(
        shape=PointerShape.HALO,
        tint=PointerTint.RED,
        size=PointerSize.MEDIUM,
        clicks=False,
        cursor=CursorMode.NORMAL,
        idle=IdleHide.THREE,
    )
    faded_normal = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=idle_normal,
        pointer_on=True,
        position=(0.5, 0.5),
        last_move_at=10.0,
        now=14.0,
    )
    # Red halo gone, white normal cursor still present
    assert not np.any((faded_normal[:, :, 0] > 180) & (faded_normal[:, :, 1] < 80))
    assert np.any((faded_normal[:, :, 0] > 235) & (faded_normal[:, :, 1] > 235) & (faded_normal[:, :, 2] > 235))

    # Click ripples toggle: clicks=True draws left (colored) and right (white) ripples; clicks=False draws none
    rip_left = ClickRipple(0.3, 0.5, right=False, started_at=9.9)
    rip_right = ClickRipple(0.7, 0.5, right=True, started_at=9.9)

    with_ripples = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=PointerStyle(PointerShape.RING, PointerTint.GREEN, PointerSize.MEDIUM, True, CursorMode.HIDDEN),
        pointer_on=True,
        position=None,
        last_move_at=10.0,
        ripples=[rip_left, rip_right],
        now=10.0,
    )
    no_ripples = render_pointer_overlay(
        base,
        aspect=16.0 / 9.0,
        scaling=ScalingMode.FIT,
        style=PointerStyle(PointerShape.RING, PointerTint.GREEN, PointerSize.MEDIUM, False, CursorMode.HIDDEN),
        pointer_on=True,
        position=None,
        last_move_at=10.0,
        ripples=[rip_left, rip_right],
        now=10.0,
    )
    assert np.array_equal(no_ripples, base)
    # Left half has green ripple pixels
    left_half = with_ripples[:, :160]
    assert np.any((left_half[:, :, 1] > 140) & (left_half[:, :, 0] < 90))
    # Right half has white ripple pixels
    right_half = with_ripples[:, 160:]
    assert np.any((right_half[:, :, 0] > 150) & (right_half[:, :, 1] > 150) & (right_half[:, :, 2] > 150))
