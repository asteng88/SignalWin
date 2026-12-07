"""FrameCompositor — unified RGB compositor for Monitors, Outputs, Virtual Camera, and Recording.

Handles: Idle Screen, Dual-Deck Crossfade, ScalingMode (Fit/Fill/Stretch),
Camera Box (framed PiP or RGBA background cutout), Screen Pointer Overlay & Click Ripples,
and Screen Status Cards.
"""

from __future__ import annotations

import math
import os
import time

os.environ["OPENCV_LOG_LEVEL"] = "SILENT"

import cv2
import numpy as np

try:
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
except Exception:
    pass
from collections.abc import Sequence
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..models.camera_box import CameraBox, CameraBoxPlacement
from ..models.media_item import MediaType
from ..models.pointer_style import CursorMode, PointerGeometry, PointerShape, PointerStyle
from ..models.scaling import ScalingMode
from .deck import Deck
from .media_manager import MediaManager
from .screen_capture import ClickRipple, ScreenCaptureState


def scale_frame(rgb: np.ndarray, target_w: int, target_h: int, mode: ScalingMode) -> np.ndarray:
    """Scale an RGB numpy array into exact (target_h, target_w, 3) according to ScalingMode."""
    if target_w <= 0 or target_h <= 0:
        return np.zeros((1, 1, 3), dtype=np.uint8)
    sh, sw = rgb.shape[:2]
    if sw == target_w and sh == target_h:
        return rgb
    if mode is ScalingMode.STRETCH:
        return cv2.resize(rgb, (target_w, target_h), interpolation=cv2.INTER_LINEAR)

    src_aspect = sw / max(1.0, float(sh))
    dst_aspect = target_w / max(1.0, float(target_h))

    if mode is ScalingMode.FIT:
        canvas = np.zeros((target_h, target_w, 3), dtype=np.uint8)
        if src_aspect > dst_aspect:
            nw = target_w
            nh = max(1, int(round(target_w / src_aspect)))
        else:
            nh = target_h
            nw = max(1, int(round(target_h * src_aspect)))
        resized = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
        ox = (target_w - nw) // 2
        oy = (target_h - nh) // 2
        canvas[oy : oy + nh, ox : ox + nw] = resized
        return canvas

    # FILL (aspect fill, center crop)
    if src_aspect > dst_aspect:
        nh = target_h
        nw = max(target_w, int(round(target_h * src_aspect)))
    else:
        nw = target_w
        nh = max(target_h, int(round(target_w / src_aspect)))
    resized = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
    ox = max(0, (nw - target_w) // 2)
    oy = max(0, (nh - target_h) // 2)
    return np.ascontiguousarray(resized[oy : oy + target_h, ox : ox + target_w])


def _draw_status_card(target_w: int, target_h: int, message: str) -> np.ndarray:
    im = Image.new("RGB", (target_w, target_h), (12, 14, 18))
    draw = ImageDraw.Draw(im)
    fsize = max(14, int(target_h * 0.045))
    try:
        font = ImageFont.truetype("segoeui.ttf", fsize)
    except Exception:
        font = ImageFont.load_default()
    draw.text((target_w // 2, target_h // 2), message, fill=(220, 224, 232), font=font, anchor="mm")
    return np.asarray(im, dtype=np.uint8)


def _blend_rgba_tile(
    canvas: np.ndarray,
    tile: Image.Image,
    dest_x: int,
    dest_y: int,
    clip: tuple[int, int, int, int],
) -> None:
    """Alpha-blend an RGBA PIL tile onto an RGB numpy canvas, clipped to clip=(x0, y0, x1, y1)."""
    cx0, cy0, cx1, cy1 = clip
    tw, th = tile.size
    x0 = max(dest_x, cx0)
    y0 = max(dest_y, cy0)
    x1 = min(dest_x + tw, cx1)
    y1 = min(dest_y + th, cy1)
    if x1 <= x0 or y1 <= y0:
        return
    sx0, sy0 = x0 - dest_x, y0 - dest_y
    sx1, sy1 = sx0 + (x1 - x0), sy0 + (y1 - y0)
    rgba = np.asarray(tile, dtype=np.float32)[sy0:sy1, sx0:sx1]
    a = rgba[:, :, 3:4] * (1.0 / 255.0)
    bg = canvas[y0:y1, x0:x1].astype(np.float32)
    blended = rgba[:, :, :3] * a + bg * (1.0 - a)
    canvas[y0:y1, x0:x1] = np.clip(blended, 0.0, 255.0).astype(np.uint8)


def _draw_aa_circle(
    canvas: np.ndarray,
    cx: float,
    cy: float,
    radius: float,
    *,
    fill: tuple[int, int, int, int] | None,
    outline: tuple[int, int, int, int] | None,
    stroke_width: float,
    clip: tuple[int, int, int, int],
) -> None:
    """Draw a 4x supersampled anti-aliased filled/stroked circle onto canvas."""
    if radius <= 0.5:
        return
    pad = max(4.0, stroke_width + 3.0)
    x0 = int(math.floor(cx - radius - pad))
    y0 = int(math.floor(cy - radius - pad))
    x1 = int(math.ceil(cx + radius + pad))
    y1 = int(math.ceil(cy + radius + pad))
    # Early reject if completely outside clip
    if x1 <= clip[0] or x0 >= clip[2] or y1 <= clip[1] or y0 >= clip[3]:
        return
    tw = max(1, x1 - x0)
    th = max(1, y1 - y0)
    ss = 4
    hi = Image.new("RGBA", (tw * ss, th * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(hi)
    lcx = (cx - x0) * ss
    lcy = (cy - y0) * ss
    lr = radius * ss
    bbox = [lcx - lr, lcy - lr, lcx + lr, lcy + lr]
    if fill is not None and fill[3] > 0:
        d.ellipse(bbox, fill=fill)
    if outline is not None and outline[3] > 0 and stroke_width > 0:
        d.ellipse(bbox, outline=outline, width=max(1, int(round(stroke_width * ss))))
    tile = hi.resize((tw, th), Image.Resampling.LANCZOS)
    _blend_rgba_tile(canvas, tile, x0, y0, clip)


def _draw_aa_cursor(
    canvas: np.ndarray,
    cx: float,
    cy: float,
    size: float,
    alpha: float,
    clip: tuple[int, int, int, int],
) -> None:
    """Draw a crisp 4x supersampled pointer arrow with dark border & subtle drop shadow."""
    if size <= 4.0 or alpha <= 0.01:
        return
    stroke = max(1.5, size * 0.065)
    pad = max(6.0, stroke * 3.0 + 4.0)
    x0 = int(math.floor(cx - pad))
    y0 = int(math.floor(cy - pad))
    x1 = int(math.ceil(cx + size * 0.85 + pad))
    y1 = int(math.ceil(cy + size * 1.15 + pad))
    if x1 <= clip[0] or x0 >= clip[2] or y1 <= clip[1] or y0 >= clip[3]:
        return
    tw = max(1, x1 - x0)
    th = max(1, y1 - y0)
    ss = 4
    hi = Image.new("RGBA", (tw * ss, th * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(hi)

    ox = (cx - x0) * ss
    oy = (cy - y0) * ss
    sz = size * ss

    # Classic high-contrast pointer arrow geometry (tip exactly at (ox, oy))
    raw_pts = [
        (0.0, 0.0),
        (0.0, 0.88),
        (0.22, 0.67),
        (0.38, 1.00),
        (0.51, 0.94),
        (0.35, 0.62),
        (0.65, 0.62),
    ]
    pts = [(ox + px * sz, oy + py * sz) for px, py in raw_pts]

    # Soft drop shadow
    sh_dx = max(1.0, size * 0.045) * ss
    sh_dy = max(1.5, size * 0.075) * ss
    sh_pts = [(px + sh_dx, py + sh_dy) for px, py in pts]
    sh_layer = Image.new("RGBA", (tw * ss, th * ss), (0, 0, 0, 0))
    ImageDraw.Draw(sh_layer).polygon(sh_pts, fill=(0, 0, 0, int(round(125 * alpha))))
    sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(radius=max(1.5, size * 0.045) * ss * 0.6))
    hi = Image.alpha_composite(hi, sh_layer)
    d = ImageDraw.Draw(hi)

    # Thick crisp dark outline via joined line segments + vertex caps
    outline_w = max(2, int(round(stroke * 2.0 * ss)))
    dark = (14, 16, 22, int(round(245 * alpha)))
    closed = pts + [pts[0]]
    d.line(closed, fill=dark, width=outline_w, joint="curve")
    cap_r = outline_w * 0.45
    for px, py in pts:
        d.ellipse([px - cap_r, py - cap_r, px + cap_r, py + cap_r], fill=dark)

    # Pure white interior
    d.polygon(pts, fill=(255, 255, 255, int(round(252 * alpha))))

    tile = hi.resize((tw, th), Image.Resampling.LANCZOS)
    _blend_rgba_tile(canvas, tile, x0, y0, clip)


def render_pointer_overlay(
    canvas: np.ndarray,
    *,
    aspect: float,
    scaling: ScalingMode,
    style: PointerStyle,
    pointer_on: bool,
    position: tuple[float, float] | None,
    last_move_at: float = 0.0,
    ripples: Sequence[ClickRipple] = (),
    now: float | None = None,
) -> np.ndarray:
    """Render the Screen cue pointer highlight, spotlight, click ripples, and cursor arrow.

    Shared by live Program/Preview/Output/Recording compositing and the Settings live preview.
    """
    h, w = canvas.shape[:2]
    px0, py0, pw, ph = PointerGeometry.picture_rect(aspect, float(w), float(h), scaling)
    clip_x0 = max(0, int(math.floor(px0)))
    clip_y0 = max(0, int(math.floor(py0)))
    clip_x1 = min(w, int(math.ceil(px0 + pw)))
    clip_y1 = min(h, int(math.ceil(py0 + ph)))
    if clip_x1 <= clip_x0 or clip_y1 <= clip_y0:
        return canvas
    clip = (clip_x0, clip_y0, clip_x1, clip_y1)

    # When highlight is OFF on this Screen cue, still draw the normal OS-sized pointer arrow
    # because Windows mss/PrintWindow captures omit the hardware cursor.
    if not pointer_on:
        if position is None:
            return canvas
        out = canvas.copy()
        cx = px0 + position[0] * pw
        cy = py0 + position[1] * ph
        _draw_aa_cursor(out, cx, cy, max(14.0, ph * 0.036), 1.0, clip)
        return out

    ts = time.monotonic() if now is None else now

    # Idle-hide alpha for the highlight (and Larger cursor)
    alpha = 1.0
    if style.idle.seconds > 0 and last_move_at > 0:
        idle_for = ts - last_move_at
        if idle_for > style.idle.seconds:
            fade = min(1.0, (idle_for - style.idle.seconds) / 0.5)
            alpha = max(0.0, 1.0 - fade)

    active_ripples = [r for r in ripples if 0.0 <= (ts - r.started_at) < 0.62] if style.clicks else []

    # Cursor visibility & size:
    # - NORMAL: always visible at normal size (like real OS cursor even when highlight fades)
    # - LARGER: oversized presentation cursor, fades together with highlight when idle
    # - HIDDEN: no cursor arrow drawn (only highlight + click ripples)
    cursor_size = 0.0
    cursor_alpha = 0.0
    if position is not None:
        if style.cursor is CursorMode.NORMAL:
            cursor_size = max(14.0, ph * 0.036)
            cursor_alpha = 1.0
        elif style.cursor is CursorMode.LARGER:
            cursor_size = max(24.0, ph * 0.085)
            cursor_alpha = alpha

    draw_highlight = position is not None and alpha > 0.01
    draw_cursor = position is not None and cursor_alpha > 0.01 and cursor_size > 0.0
    if not draw_highlight and not active_ripples and not draw_cursor:
        return canvas

    out = canvas.copy()
    r = max(8.0, ph * style.size.radius_fraction)
    tr, tg, tb = style.tint.rgb

    if draw_highlight and position is not None:
        cx = px0 + position[0] * pw
        cy = py0 + position[1] * ph

        if style.shape is PointerShape.SPOTLIGHT:
            sr = r * 1.6
            # Vectorized smooth anti-aliased spotlight cutout clipped strictly to picture rect
            ys = np.arange(clip_y0, clip_y1, dtype=np.float32)[:, None]
            xs = np.arange(clip_x0, clip_x1, dtype=np.float32)[None, :]
            dist = np.hypot(xs - np.float32(cx), ys - np.float32(cy))
            # 2.5px smooth anti-aliased transition across the spotlight rim
            outside = np.clip((dist - np.float32(sr - 1.25)) * np.float32(1.0 / 2.5), 0.0, 1.0)
            factor = np.float32(1.0) - np.float32(0.55 * alpha) * outside
            region = out[clip_y0:clip_y1, clip_x0:clip_x1].astype(np.float32)
            out[clip_y0:clip_y1, clip_x0:clip_x1] = np.clip(region * factor[:, :, None], 0.0, 255.0).astype(np.uint8)
            _draw_aa_circle(
                out,
                cx,
                cy,
                sr,
                fill=None,
                outline=(tr, tg, tb, int(round(230 * alpha))),
                stroke_width=max(2.0, r * 0.075),
                clip=clip,
            )
        elif style.shape is PointerShape.HALO:
            _draw_aa_circle(
                out,
                cx,
                cy,
                r,
                fill=(tr, tg, tb, int(round(96 * alpha))),
                outline=(tr, tg, tb, int(round(242 * alpha))),
                stroke_width=max(2.0, r * 0.09),
                clip=clip,
            )
        else:  # PointerShape.RING
            _draw_aa_circle(
                out,
                cx,
                cy,
                r,
                fill=None,
                outline=(tr, tg, tb, int(round(255 * alpha))),
                stroke_width=max(3.0, r * 0.14),
                clip=clip,
            )

    if active_ripples:
        for rip in active_ripples:
            age = ts - rip.started_at
            frac = max(0.0, min(1.0, age / 0.6))
            eased = 1.0 - (1.0 - frac) ** 2
            rr = r * (0.35 + (2.0 - 0.35) * eased)
            ra = int(round((1.0 - eased) * 255))
            if ra <= 2:
                continue
            rcx = px0 + rip.x * pw
            rcy = py0 + rip.y * ph
            col = (255, 255, 255, ra) if rip.right else (tr, tg, tb, ra)
            _draw_aa_circle(
                out,
                rcx,
                rcy,
                rr,
                fill=None,
                outline=col,
                stroke_width=max(2.5, r * 0.16),
                clip=clip,
            )

    if draw_cursor and position is not None:
        cx = px0 + position[0] * pw
        cy = py0 + position[1] * ph
        _draw_aa_cursor(out, cx, cy, cursor_size, cursor_alpha, clip)

    return out


def _overlay_pointer(
    canvas: np.ndarray,
    deck: Deck,
    scaling: ScalingMode,
    style: PointerStyle,
) -> np.ndarray:
    sc = deck.screen_capture
    cue = deck.cue
    if sc is None or cue is None or cue.screen is None:
        return canvas
    pos, last_move_at, ripples = sc.pointer.snapshot()
    if pos is None and not ripples:
        return canvas
    src = sc.latest_rgb
    aspect = (src.shape[1] / max(1.0, float(src.shape[0]))) if src is not None else (16.0 / 9.0)
    return render_pointer_overlay(
        canvas,
        aspect=aspect,
        scaling=scaling,
        style=style,
        pointer_on=cue.screen.pointer_on,
        position=pos,
        last_move_at=last_move_at,
        ripples=ripples,
    )


def _overlay_camera_box(
    canvas: np.ndarray,
    media: MediaManager,
    place: CameraBoxPlacement,
    cue,
    fading_out: bool,
    hall: bool,
) -> np.ndarray:
    cb = media.camera_box
    cam_id = cb.active_camera_id
    if not CameraBox.shows(cam_id, cue, fading_out, hall, cb.on_hall):
        return canvas
    frame, is_cutout = cb.current_frame()
    if frame is None:
        return canvas

    h, w = canvas.shape[:2]
    fx, fy, fw, fh = CameraBox.frame(float(w), float(h), place)
    ix, iy, iw, ih = int(round(fx)), int(round(fy)), max(1, int(round(fw))), max(1, int(round(fh)))
    if ix >= w or iy >= h:
        return canvas
    iw = min(iw, w - ix)
    ih = min(ih, h - iy)

    if is_cutout and frame.shape[2] == 4:
        resized = cv2.resize(frame, (iw, ih), interpolation=cv2.INTER_LINEAR)
        alpha = resized[:, :, 3:4].astype(np.float32) / 255.0
        fg = resized[:, :, :3].astype(np.float32)
        bg = canvas[iy : iy + ih, ix : ix + iw].astype(np.float32)
        blended = (fg * alpha + bg * (1.0 - alpha)).astype(np.uint8)
        canvas[iy : iy + ih, ix : ix + iw] = blended
        return canvas

    # Framed 16:9 PiP with crisp white border
    pip = scale_frame(frame[:, :, :3], iw, ih, ScalingMode.FILL)
    canvas[iy : iy + ih, ix : ix + iw] = pip
    border = max(1, int(round(iw * 0.007)))
    cv2.rectangle(canvas, (ix, iy), (ix + iw - 1, iy + ih - 1), (225, 228, 235), border)
    return canvas


def _render_deck(deck: Deck, width: int, height: int, scaling: ScalingMode, pointer_style: PointerStyle) -> np.ndarray | None:
    cue = deck.cue
    if cue is None:
        return None
    if cue.type is MediaType.SCREEN and deck.screen_state is not ScreenCaptureState.LIVE and deck.screen_message:
        return _draw_status_card(width, height, deck.screen_message)
    frame = deck.current_frame()
    if frame is None:
        if cue.is_audio:
            return _draw_status_card(width, height, f"♪  {cue.name}")
        return None
    scaled = scale_frame(frame, width, height, scaling)
    if cue.type is MediaType.SCREEN:
        scaled = _overlay_pointer(scaled, deck, scaling, pointer_style)
    return scaled


def render_program(
    media: MediaManager,
    width: int,
    height: int,
    scaling: ScalingMode | None = None,
    hall: bool = False,
    camera_backdrop: bool = False,
) -> np.ndarray:
    """Render Program output (or Camera+Media call feed when camera_backdrop=True)."""
    scale_mode = scaling or media.scaling_mode
    pointer_style = media.settings.load_pointer_style()

    # Base backdrop: camera (for Camera+media) or Idle screen
    if camera_backdrop:
        main_cam = media.resolved_main_camera_id()
        cam_rgb = media.hub.latest_frame(main_cam) if main_cam else None
        if cam_rgb is not None:
            canvas = scale_frame(cam_rgb, width, height, scale_mode)
        else:
            canvas = np.zeros((height, width, 3), dtype=np.uint8)
    else:
        idle_rgb, solid_rgb = media.idle.current_frame()
        if idle_rgb is not None:
            canvas = scale_frame(idle_rgb, width, height, scale_mode)
        else:
            canvas = np.empty((height, width, 3), dtype=np.uint8)
            canvas[:, :] = solid_rgb

    # Composite outgoing (layer 0) and incoming/program (layer 1)
    decks = [media.fading_out_deck, media.program_deck]
    for d in decks:
        if d is None or d.cue is None:
            continue
        rendered = _render_deck(d, width, height, scale_mode, pointer_style)
        if rendered is None:
            continue
        op = max(0.0, min(1.0, float(d.look.opacity)))
        if op >= 0.999:
            canvas = rendered
        elif op > 0.001:
            canvas = cv2.addWeighted(rendered, op, canvas, 1.0 - op, 0.0)

    canvas = _overlay_camera_box(
        canvas,
        media,
        media.camera_box.layout.live,
        media.program_deck.cue,
        media.fading_to_black,
        hall,
    )
    return canvas


def render_preview(
    media: MediaManager,
    width: int,
    height: int,
    scaling: ScalingMode | None = None,
) -> np.ndarray:
    """Render Preview monitor output with staged Camera Box placement."""
    scale_mode = scaling or media.scaling_mode
    pointer_style = media.settings.load_pointer_style()
    rendered = _render_deck(media.preview_deck, width, height, scale_mode, pointer_style)
    if rendered is None:
        canvas = np.zeros((height, width, 3), dtype=np.uint8)
    else:
        canvas = rendered

    canvas = _overlay_camera_box(
        canvas,
        media,
        media.camera_box.layout.preview_place,
        media.preview_deck.cue,
        False,
        hall=False,
    )
    return canvas
