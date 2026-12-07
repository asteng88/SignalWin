"""CountdownRenderer — Real-time 6-style HD broadcast countdown graphics engine."""

from __future__ import annotations

import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ..models.countdown import (
    COUNTDOWN_CUE_SOURCE,
    CountdownSpec,
    CountdownStyle,
)
from ..models.media_item import EndAction, MediaItem, MediaType
from .media_library import MediaLibrary
from .settings_store import assets_root
from .welcome_cue import WELCOME_BG_BY_KEY, _load_base_background


def _rgb_blend(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, float(t)))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def _load_font(candidates: tuple[str, ...], px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    px = max(9, int(round(px)))
    for name in candidates:
        try:
            return ImageFont.truetype(name, px)
        except Exception:
            continue
    return ImageFont.load_default()


def _sans_bold(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _load_font(("segoeuib.ttf", "arialbd.ttf", "segoeui.ttf"), px)


def _sans_semi(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _load_font(("seguisb.ttf", "segoeuib.ttf", "segoeui.ttf"), px)


def _serif_bold(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    bundled = str(assets_root() / "Fonts" / "NotoSerif-Bold.ttf")
    return _load_font((bundled, "georgiab.ttf", "georgia.ttf", "timesbd.ttf"), px)


def _mono_bold(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _load_font(("consolab.ttf", "bahnschrift.ttf", "segoeuib.ttf"), px)


def format_countdown_clock(remaining: float, show_hours: bool = False, show_tenths: bool = False) -> str:
    """Format remaining seconds cleanly for broadcast display (ceiling to whole second unless tenths shown)."""
    rem = max(0.0, float(remaining))
    if show_tenths:
        total_t = int(math.ceil(rem * 10.0 - 1e-6))
        tenths = total_t % 10
        whole = total_t // 10
        h = whole // 3600
        m = (whole % 3600) // 60
        s = whole % 60
        if show_hours or h > 0:
            return f"{h:02d}:{m:02d}:{s:02d}.{tenths}"
        return f"{m:02d}:{s:02d}.{tenths}"

    whole = int(math.ceil(rem - 1e-6))
    h = whole // 3600
    m = (whole % 3600) // 60
    s = whole % 60
    if show_hours or h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _build_backdrop(spec: CountdownSpec, size: tuple[int, int]) -> np.ndarray:
    """Precompute the static studio or dreamlike backdrop RGB array."""
    w, h = size
    pal = spec.theme.palette

    if spec.background == "black":
        return np.zeros((h, w, 3), dtype=np.uint8)

    if spec.background in WELCOME_BG_BY_KEY:
        bg_im = _load_base_background(spec.background, (w, h))
        arr = np.asarray(bg_im, dtype=np.float32)
        # Keep the dreamlike artwork vivid while softly deepening the center behind the clock for crisp contrast
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        nx = (xx - w * 0.5) / max(1.0, w * 0.44)
        ny = (yy - h * 0.5) / max(1.0, h * 0.44)
        dist = np.sqrt(nx * nx + ny * ny)
        center_scrim = np.clip(1.0 - dist * 0.85, 0.0, 1.0) ** 1.5
        edge_vig = np.clip((dist - 0.95) * 0.35, 0.0, 0.28)
        shade = np.clip(0.86 - center_scrim * 0.24 - edge_vig * 0.32, 0.52, 0.88)[:, :, None]
        out = arr * shade
        return np.clip(out, 0, 255).astype(np.uint8)

    # Rich radial-vignetted studio gradient ("theme")
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    y_norm = yy / max(1.0, float(h - 1))
    top = np.array(pal["bg_top"], dtype=np.float32)[None, None, :]
    bot = np.array(pal["bg_bottom"], dtype=np.float32)[None, None, :]
    grad = top * (1.0 - y_norm[:, :, None]) + bot * y_norm[:, :, None]

    # Subtle ambient radial glow centered behind the timer
    nx = (xx - w * 0.5) / max(1.0, w * 0.45)
    ny = (yy - h * 0.48) / max(1.0, h * 0.48)
    halo = np.exp(-(nx * nx + ny * ny) * 1.45)[:, :, None]
    accent = np.array(pal["accent"], dtype=np.float32)[None, None, :]
    grad = grad + accent * (halo * 0.11)
    return np.clip(grad, 0, 255).astype(np.uint8)


def _draw_aa_ring_arc(
    rgb: np.ndarray,
    center: tuple[int, int],
    radius: int,
    fraction: float,
    thickness: int,
    color: tuple[int, int, int],
    glow: bool = True,
) -> None:
    """Draw a smooth anti-aliased clockwise-shrinking circular progress arc starting at 12 o'clock."""
    frac = max(0.0, min(1.0, float(fraction)))
    if frac <= 0.0005:
        return
    cx, cy = center
    sweep = 360.0 * frac
    # Start at -90 deg (12 o'clock) and sweep counter-clockwise by `sweep` so arc drains cleanly
    start_deg = -90.0
    end_deg = -90.0 + sweep

    if glow:
        h, w = rgb.shape[:2]
        hw, hh = max(1, w // 2), max(1, h // 2)
        glow_lo = np.zeros((hh, hw, 3), dtype=np.uint8)
        cv2.ellipse(
            glow_lo,
            (cx // 2, cy // 2),
            (max(2, radius // 2), max(2, radius // 2)),
            0.0,
            start_deg,
            end_deg,
            color,
            max(2, (thickness + max(4, thickness // 2)) // 2),
            cv2.LINE_AA,
        )
        sigma = max(1.5, thickness * 0.45)
        glow_lo = cv2.GaussianBlur(glow_lo, (0, 0), sigmaX=sigma)
        glow_blur = cv2.resize(glow_lo, (w, h), interpolation=cv2.INTER_LINEAR)
        cv2.addWeighted(rgb, 1.0, glow_blur, 0.55, 0.0, dst=rgb)

    cv2.ellipse(
        rgb,
        (cx, cy),
        (radius, radius),
        0.0,
        start_deg,
        end_deg,
        color,
        thickness,
        cv2.LINE_AA,
    )
    # Rounded start & end caps + luminous tip dot
    cap_r = max(2, thickness // 2)
    for ang_deg in (start_deg, end_deg):
        rad_a = math.radians(ang_deg)
        px = int(round(cx + radius * math.cos(rad_a)))
        py = int(round(cy + radius * math.sin(rad_a)))
        cv2.circle(rgb, (px, py), cap_r, color, -1, cv2.LINE_AA)
    # Bright specular bead at leading tip
    tip_rad = math.radians(end_deg)
    tx = int(round(cx + radius * math.cos(tip_rad)))
    ty = int(round(cy + radius * math.sin(tip_rad)))
    tip_col = _rgb_blend(color, (255, 255, 255), 0.62)
    cv2.circle(rgb, (tx, ty), max(2, int(round(cap_r * 0.72))), tip_col, -1, cv2.LINE_AA)


def _draw_tapered_hand(
    rgb: np.ndarray,
    center: tuple[int, int],
    angle_rad: float,
    length: float,
    tail: float,
    width_base: float,
    width_tip: float,
    color: tuple[int, int, int],
    shadow: bool = True,
) -> None:
    """Draw a crisp anti-aliased tapered horological clock hand."""
    cx, cy = center
    ca, sa = math.cos(angle_rad), math.sin(angle_rad)
    px, py = -sa, ca  # perpendicular unit vector

    pts = np.array(
        [
            [cx - tail * ca + width_base * 0.55 * px, cy - tail * sa + width_base * 0.55 * py],
            [cx + length * ca + width_tip * 0.5 * px, cy + length * sa + width_tip * 0.5 * py],
            [cx + length * ca - width_tip * 0.5 * px, cy + length * sa - width_tip * 0.5 * py],
            [cx - tail * ca - width_base * 0.55 * px, cy - tail * sa - width_base * 0.55 * py],
        ],
        dtype=np.int32,
    )
    if shadow:
        sh_pts = pts + np.array([[2, 3]], dtype=np.int32)
        overlay = rgb.copy()
        cv2.fillPoly(overlay, [sh_pts], (0, 0, 0), cv2.LINE_AA)
        cv2.addWeighted(overlay, 0.36, rgb, 0.64, 0.0, dst=rgb)
    cv2.fillPoly(rgb, [pts], color, cv2.LINE_AA)


class CountdownRenderer:
    """Precomputed high-speed renderer producing crisp RGB frames for any CountdownSpec."""

    def __init__(self, spec: CountdownSpec, size: tuple[int, int] = (1280, 720)) -> None:
        self.spec = spec
        self.size = size
        self.w, self.h = size
        self.scale = self.h / 720.0
        self.pal = spec.theme.palette
        self.show_hours = spec.duration_seconds >= 3600.0

        # Precompute fonts once
        sc = self.scale
        self._f_title = _sans_semi(max(11, int(round(30 * sc))))
        self._f_title_serif = _serif_bold(max(11, int(round(30 * sc))))
        self._f_sub = _sans_semi(max(9, int(round(16 * sc))))
        self._f_modern_num = _sans_bold(max(24, int(round((102 if not self.show_hours else 76) * sc))))
        self._f_text_num = _sans_bold(max(32, int(round((224 if not self.show_hours else 166) * sc))))
        self._f_bar_num = _sans_bold(max(28, int(round((168 if not self.show_hours else 132) * sc))))
        self._f_trad_num = _serif_bold(max(16, int(round(44 * sc))))
        self._f_chrono_num = _mono_bold(max(12, int(round(30 * sc))))
        self._f_flip_num = _sans_bold(max(26, int(round((152 if not self.show_hours else 112) * sc))))

        # Precompute static scene (backdrop + static style dial/bezel/title)
        self._static_rgb = self._build_static_scene()

    def _effective_accent(self, remaining: float) -> tuple[int, int, int]:
        acc = self.pal["accent"]
        if not self.spec.warn_final_ten or remaining > 10.0:
            return acc
        # Smooth blend toward warn color over final 10 seconds with gentle 1 Hz pulse
        t_urg = max(0.0, min(1.0, (10.0 - remaining) / 6.0))
        pulse = 0.85 + 0.15 * math.sin(remaining * 2.0 * math.pi)
        blended = _rgb_blend(acc, self.pal["warn"], t_urg)
        return _rgb_blend(blended, (255, 255, 255), (pulse - 0.85) * 0.5)

    def _build_static_scene(self) -> np.ndarray:
        """Render the static background + style-specific dial/tracks/title once at 2x supersampling."""
        base = _build_backdrop(self.spec, self.size)
        style = self.spec.style
        w, h = self.w, self.h
        sc = self.scale
        pal = self.pal

        # Draw crisp static chrome at 2x resolution onto transparent RGBA overlay, then composite
        ss = 2
        W, H = w * ss, h * ss
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)

        def _draw_title(y_frac: float, use_serif: bool = False) -> None:
            if not self.spec.title:
                return
            fnt = _serif_bold(max(18, int(round(32 * sc * ss)))) if use_serif else _sans_semi(max(16, int(round(28 * sc * ss))))
            txt = self.spec.title if use_serif else self.spec.title.upper()
            ty = int(round(H * y_frac))
            # Soft drop shadow
            d.text((W // 2, ty + int(2 * ss)), txt, fill=(0, 0, 0, 140), font=fnt, anchor="mm")
            col = (*pal["muted"], 235) if not use_serif else (*pal["accent_soft"], 240)
            d.text((W // 2, ty), txt, fill=col, font=fnt, anchor="mm")

        if style is CountdownStyle.MODERN:
            cx, cy = W // 2, int(round(H * (0.53 if self.spec.title else 0.50)))
            rad = int(round(238 * sc * ss))
            # Subtle translucent glass disc behind ring
            d.ellipse(
                [cx - rad - int(22 * sc * ss), cy - rad - int(22 * sc * ss),
                 cx + rad + int(22 * sc * ss), cy + rad + int(22 * sc * ss)],
                fill=(*pal["bg_bottom"], 110),
                outline=(*pal["track"], 140),
                width=max(2, int(2 * sc * ss)),
            )
            # 60 subtle tick dots around perimeter
            tick_r = rad + int(12 * sc * ss)
            for i in range(60):
                ang = math.radians(i * 6.0 - 90.0)
                tx = cx + tick_r * math.cos(ang)
                ty = cy + tick_r * math.sin(ang)
                major = (i % 5 == 0)
                tr = max(2, int(round((3.0 if major else 1.4) * sc * ss)))
                tcol = (*pal["muted"], 150 if major else 70)
                d.ellipse([tx - tr, ty - tr, tx + tr, ty + tr], fill=tcol)
            # Track ring
            ring_w = max(4, int(round(14 * sc * ss)))
            d.ellipse(
                [cx - rad, cy - rad, cx + rad, cy + rad],
                outline=(*pal["track"], 200),
                width=ring_w,
            )
            # Subtle micro-label inside ring
            sub_f = _sans_semi(max(12, int(round(16 * sc * ss))))
            d.text((cx, cy + int(round(82 * sc * ss))), "REMAINING", fill=(*pal["muted"], 175), font=sub_f, anchor="mm")
            _draw_title(0.09)

        elif style is CountdownStyle.TRADITIONAL:
            cx, cy = W // 2, int(round(H * (0.47 if self.spec.title else 0.45)))
            rad = int(round(215 * sc * ss))
            # Outer metallic bezel
            bezel_pad = int(round(18 * sc * ss))
            d.ellipse(
                [cx - rad - bezel_pad, cy - rad - bezel_pad, cx + rad + bezel_pad, cy + rad + bezel_pad],
                fill=(*pal["bg_top"], 235),
                outline=(*pal["accent"], 210),
                width=max(3, int(round(4 * sc * ss))),
            )
            # Inner classic dress-watch face
            d.ellipse(
                [cx - rad, cy - rad, cx + rad, cy + rad],
                fill=(*_rgb_blend(pal["bg_bottom"], pal["bg_top"], 0.45), 245),
                outline=(*pal["accent_soft"], 120),
                width=max(2, int(round(2 * sc * ss))),
            )
            # Inner railroad chapter ring
            inner_r = int(round(rad * 0.87))
            d.ellipse(
                [cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r],
                outline=(*pal["muted"], 90),
                width=max(1, int(round(1.5 * sc * ss))),
            )
            # 60 precision tick marks
            for i in range(60):
                ang = math.radians(i * 6.0 - 90.0)
                is_hr = (i % 5 == 0)
                r0 = rad * (0.87 if is_hr else 0.91)
                r1 = rad * 0.97
                lw = max(2, int(round((3.4 if is_hr else 1.5) * sc * ss)))
                col = (*pal["accent_soft"], 230) if is_hr else (*pal["muted"], 130)
                d.line(
                    [cx + r0 * math.cos(ang), cy + r0 * math.sin(ang),
                     cx + r1 * math.cos(ang), cy + r1 * math.sin(ang)],
                    fill=col,
                    width=lw,
                )
            # Classic Roman numerals
            romans = ("XII", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI")
            rfnt = _serif_bold(max(14, int(round(26 * sc * ss))))
            num_r = rad * 0.72
            for idx, label in enumerate(romans):
                ang = math.radians(idx * 30.0 - 90.0)
                nx = cx + num_r * math.cos(ang)
                ny = cy + num_r * math.sin(ang)
                col = (*pal["text"], 238) if idx % 3 == 0 else (*pal["muted"], 205)
                d.text((nx, ny), label, fill=col, font=rfnt, anchor="mm")
            _draw_title(0.075, use_serif=True)

        elif style is CountdownStyle.CHRONOGRAPH:
            cx, cy = W // 2, int(round(H * (0.53 if self.spec.title else 0.50)))
            rad = int(round(256 * sc * ss))
            # Brushed metallic tachymeter outer bezel
            b_pad = int(round(24 * sc * ss))
            d.ellipse(
                [cx - rad - b_pad, cy - rad - b_pad, cx + rad + b_pad, cy + rad + b_pad],
                fill=(18, 22, 30, 245),
                outline=(*pal["muted"], 135),
                width=max(2, int(round(3 * sc * ss))),
            )
            # Main instrument dial
            d.ellipse(
                [cx - rad, cy - rad, cx + rad, cy + rad],
                fill=(10, 13, 19, 250),
                outline=(*pal["track"], 220),
                width=max(2, int(round(2.5 * sc * ss))),
            )
            # Precision 120-division (half-second) outer scale + 5s baton markers
            for i in range(120):
                ang = math.radians(i * 3.0 - 90.0)
                if i % 10 == 0:
                    r0, r1 = rad * 0.84, rad * 0.96
                    lw = max(3, int(round(4.0 * sc * ss)))
                    col = (*pal["text"], 242)
                elif i % 2 == 0:
                    r0, r1 = rad * 0.90, rad * 0.96
                    lw = max(2, int(round(2.0 * sc * ss)))
                    col = (*pal["muted"], 170)
                else:
                    r0, r1 = rad * 0.93, rad * 0.96
                    lw = max(1, int(round(1.2 * sc * ss)))
                    col = (*pal["muted"], 85)
                d.line(
                    [cx + r0 * math.cos(ang), cy + r0 * math.sin(ang),
                     cx + r1 * math.cos(ang), cy + r1 * math.sin(ang)],
                    fill=col,
                    width=lw,
                )
            # Outer Arabic 5-second numerals
            cfnt = _sans_semi(max(12, int(round(20 * sc * ss))))
            for i in range(12):
                val = 60 if i == 0 else i * 5
                ang = math.radians(i * 30.0 - 90.0)
                nx = cx + rad * 0.74 * math.cos(ang)
                ny = cy + rad * 0.74 * math.sin(ang)
                d.text((nx, ny), f"{val:02d}", fill=(*pal["muted"], 210), font=cfnt, anchor="mm")

            # Left sub-dial (MIN) & Right sub-dial (TENTHS / SEC)
            sub_r = int(round(62 * sc * ss))
            sub_y = cy - int(round(6 * sc * ss))
            sub_off = int(round(104 * sc * ss))
            sub_lbl_f = _sans_semi(max(10, int(round(13 * sc * ss))))
            for sx, lbl in ((cx - sub_off, "MIN"), (cx + sub_off, "1/10S")):
                d.ellipse(
                    [sx - sub_r, sub_y - sub_r, sx + sub_r, sub_y + sub_r],
                    fill=(16, 20, 28, 240),
                    outline=(*pal["muted"], 130),
                    width=max(2, int(round(2 * sc * ss))),
                )
                for k in range(12):
                    a = math.radians(k * 30.0 - 90.0)
                    sr0 = sub_r * (0.76 if k % 3 == 0 else 0.84)
                    sr1 = sub_r * 0.94
                    d.line(
                        [sx + sr0 * math.cos(a), sub_y + sr0 * math.sin(a),
                         sx + sr1 * math.cos(a), sub_y + sr1 * math.sin(a)],
                        fill=(*pal["muted"], 190 if k % 3 == 0 else 110),
                        width=max(1, int(round(2.0 * sc * ss))),
                    )
                d.text((sx, sub_y + int(round(sub_r * 0.42))), lbl, fill=(*pal["muted"], 190), font=sub_lbl_f, anchor="mm")

            # 6 o'clock recessed digital date/time aperture
            ap_w = int(round(196 * sc * ss))
            ap_h = int(round(52 * sc * ss))
            ap_y = cy + int(round(118 * sc * ss))
            d.rounded_rectangle(
                [cx - ap_w // 2, ap_y - ap_h // 2, cx + ap_w // 2, ap_y + ap_h // 2],
                radius=int(round(10 * sc * ss)),
                fill=(6, 8, 12, 248),
                outline=(*pal["accent"], 175),
                width=max(2, int(round(2 * sc * ss))),
            )
            _draw_title(0.068)

        elif style is CountdownStyle.PROGRESS_BAR:
            bar_w = int(round(W * 0.68))
            bar_h = int(round(22 * sc * ss))
            bx0 = (W - bar_w) // 2
            by0 = int(round(H * 0.67))
            d.rounded_rectangle(
                [bx0, by0, bx0 + bar_w, by0 + bar_h],
                radius=bar_h // 2,
                fill=(*pal["track"], 205),
                outline=(*pal["muted"], 80),
                width=max(1, int(round(1.5 * sc * ss))),
            )
            # Subtle quarter-mark ticks underneath bar
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                tx = bx0 + int(round(bar_w * frac))
                d.line(
                    [tx, by0 + bar_h + int(8 * sc * ss), tx, by0 + bar_h + int(16 * sc * ss)],
                    fill=(*pal["muted"], 115),
                    width=max(1, int(round(2 * sc * ss))),
                )
            _draw_title(0.20)

        elif style is CountdownStyle.FLIP:
            _draw_title(0.14)

        else:  # TEXT_ONLY
            _draw_title(0.23)

        ov_1x = ov.resize((w, h), Image.Resampling.LANCZOS)
        base_rgba = Image.fromarray(base, mode="RGB").convert("RGBA")
        return np.asarray(Image.alpha_composite(base_rgba, ov_1x).convert("RGB"), dtype=np.uint8)

    def render_frame(self, remaining_seconds: float) -> np.ndarray:
        """Render a single live countdown frame (RGB uint8) for `remaining_seconds`."""
        rem = max(0.0, min(self.spec.duration_seconds, float(remaining_seconds)))
        frac = rem / max(1e-6, self.spec.duration_seconds)
        accent = self._effective_accent(rem)
        rgb = self._static_rgb.copy()
        style = self.spec.style

        if style is CountdownStyle.MODERN:
            return self._render_modern(rgb, rem, frac, accent)
        if style is CountdownStyle.TRADITIONAL:
            return self._render_traditional(rgb, rem, frac, accent)
        if style is CountdownStyle.TEXT_ONLY:
            return self._render_text_only(rgb, rem, accent)
        if style is CountdownStyle.CHRONOGRAPH:
            return self._render_chronograph(rgb, rem, frac, accent)
        if style is CountdownStyle.FLIP:
            return self._render_flip(rgb, rem, accent)
        return self._render_progress_bar(rgb, rem, frac, accent)

    def render_image(self, remaining_seconds: float) -> Image.Image:
        return Image.fromarray(self.render_frame(remaining_seconds), mode="RGB")

    # --- Individual Style Dynamic Renderers ---

    def _draw_centered_text(
        self,
        rgb: np.ndarray,
        text: str,
        center: tuple[int, int],
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        color: tuple[int, int, int],
        shadow: bool = True,
    ) -> np.ndarray:
        im = Image.fromarray(rgb, mode="RGB")
        draw = ImageDraw.Draw(im)
        cx, cy = center
        if shadow:
            off = max(1, int(round(3 * self.scale)))
            draw.text((cx, cy + off), text, fill=(0, 0, 0), font=font, anchor="mm")
        draw.text((cx, cy), text, fill=color, font=font, anchor="mm")
        return np.asarray(im, dtype=np.uint8)

    def _render_modern(
        self,
        rgb: np.ndarray,
        rem: float,
        frac: float,
        accent: tuple[int, int, int],
    ) -> np.ndarray:
        cx = self.w // 2
        cy = int(round(self.h * (0.53 if self.spec.title else 0.50)))
        rad = int(round(238 * self.scale))
        ring_w = max(3, int(round(14 * self.scale)))
        _draw_aa_ring_arc(rgb, (cx, cy), rad, frac, ring_w, accent, glow=True)
        txt = format_countdown_clock(rem, show_hours=self.show_hours)
        txt_col = _rgb_blend(self.pal["text"], accent, 0.22 if (self.spec.warn_final_ten and rem <= 10.0) else 0.0)
        return self._draw_centered_text(rgb, txt, (cx, cy - int(round(8 * self.scale))), self._f_modern_num, txt_col)

    def _render_traditional(
        self,
        rgb: np.ndarray,
        rem: float,
        frac: float,
        accent: tuple[int, int, int],
    ) -> np.ndarray:
        cx = self.w // 2
        cy = int(round(self.h * (0.47 if self.spec.title else 0.45)))
        rad = int(round(215 * self.scale))

        # Subtle glowing remaining arc right inside the outer bezel
        _draw_aa_ring_arc(
            rgb,
            (cx, cy),
            int(round(rad * 0.99)),
            frac,
            max(2, int(round(4 * self.scale))),
            accent,
            glow=True,
        )

        # Horological hands point to remaining minutes & seconds (reaching 12 o'clock at 00:00)
        rem_mins = (rem / 60.0) % 60.0
        rem_secs = rem % 60.0
        min_ang = math.radians(-90.0 + (rem_mins / 60.0) * 360.0)
        sec_ang = math.radians(-90.0 + (rem_secs / 60.0) * 360.0)

        # Classic tapered minute hand (ivory/white)
        _draw_tapered_hand(
            rgb,
            (cx, cy),
            min_ang,
            length=rad * 0.62,
            tail=rad * 0.14,
            width_base=max(4.0, 9.0 * self.scale),
            width_tip=max(1.5, 2.5 * self.scale),
            color=self.pal["text"],
        )
        # Slender sweeping second hand (accent color)
        _draw_tapered_hand(
            rgb,
            (cx, cy),
            sec_ang,
            length=rad * 0.80,
            tail=rad * 0.22,
            width_base=max(2.0, 4.2 * self.scale),
            width_tip=max(1.0, 1.5 * self.scale),
            color=accent,
        )
        # Center jeweled pinion cap
        cv2.circle(rgb, (cx, cy), max(4, int(round(9 * self.scale))), accent, -1, cv2.LINE_AA)
        cv2.circle(rgb, (cx, cy), max(2, int(round(4 * self.scale))), self.pal["bg_bottom"], -1, cv2.LINE_AA)

        # Refined serif readout cleanly below dial
        txt = format_countdown_clock(rem, show_hours=self.show_hours)
        num_y = int(round(self.h * 0.875))
        return self._draw_centered_text(rgb, txt, (cx, num_y), self._f_trad_num, self.pal["text"])

    def _render_text_only(
        self,
        rgb: np.ndarray,
        rem: float,
        accent: tuple[int, int, int],
    ) -> np.ndarray:
        txt = format_countdown_clock(rem, show_hours=self.show_hours)
        cy = int(round(self.h * (0.54 if self.spec.title else 0.50)))
        if self.spec.warn_final_ten and rem <= 10.0:
            t_urg = max(0.0, min(1.0, (10.0 - rem) / 7.0))
            col = _rgb_blend(self.pal["text"], accent, t_urg * 0.85)
        else:
            col = self.pal["text"]
        return self._draw_centered_text(rgb, txt, (self.w // 2, cy), self._f_text_num, col)

    def _render_chronograph(
        self,
        rgb: np.ndarray,
        rem: float,
        frac: float,
        accent: tuple[int, int, int],
    ) -> np.ndarray:
        cx = self.w // 2
        cy = int(round(self.h * (0.53 if self.spec.title else 0.50)))
        rad = int(round(256 * self.scale))

        # Luminous perimeter progress ring
        _draw_aa_ring_arc(
            rgb,
            (cx, cy),
            int(round(rad * 1.02)),
            frac,
            max(2, int(round(5 * self.scale))),
            accent,
            glow=True,
        )

        # Sub-dial needles: left = remaining minutes (0..60), right = tenths of second (0..10)
        sub_r = int(round(62 * self.scale))
        sub_y = cy - int(round(6 * self.scale))
        sub_off = int(round(104 * self.scale))

        min_ang = math.radians(-90.0 + ((rem / 60.0) % 60.0) / 60.0 * 360.0)
        _draw_tapered_hand(
            rgb,
            (cx - sub_off, sub_y),
            min_ang,
            length=sub_r * 0.72,
            tail=sub_r * 0.20,
            width_base=max(2.0, 4.0 * self.scale),
            width_tip=1.2,
            color=self.pal["text"],
            shadow=False,
        )
        cv2.circle(rgb, (cx - sub_off, sub_y), max(2, int(round(4 * self.scale))), accent, -1, cv2.LINE_AA)

        tenths_ang = math.radians(-90.0 + (rem % 1.0) * 360.0)
        _draw_tapered_hand(
            rgb,
            (cx + sub_off, sub_y),
            tenths_ang,
            length=sub_r * 0.74,
            tail=sub_r * 0.18,
            width_base=max(2.0, 3.6 * self.scale),
            width_tip=1.0,
            color=accent,
            shadow=False,
        )
        cv2.circle(rgb, (cx + sub_off, sub_y), max(2, int(round(4 * self.scale))), self.pal["text"], -1, cv2.LINE_AA)

        # Main sweeping chronograph second hand
        sec_ang = math.radians(-90.0 + (rem % 60.0) / 60.0 * 360.0)
        _draw_tapered_hand(
            rgb,
            (cx, cy),
            sec_ang,
            length=rad * 0.86,
            tail=rad * 0.24,
            width_base=max(2.5, 5.5 * self.scale),
            width_tip=max(1.2, 1.8 * self.scale),
            color=accent,
        )
        cv2.circle(rgb, (cx, cy), max(4, int(round(10 * self.scale))), self.pal["text"], -1, cv2.LINE_AA)
        cv2.circle(rgb, (cx, cy), max(2, int(round(5 * self.scale))), accent, -1, cv2.LINE_AA)

        # 6 o'clock precision digital readout (MM:SS.t)
        ap_y = cy + int(round(118 * self.scale))
        txt = format_countdown_clock(rem, show_hours=self.show_hours, show_tenths=True)
        return self._draw_centered_text(rgb, txt, (cx, ap_y), self._f_chrono_num, self.pal["text"], shadow=False)

    def _render_flip(
        self,
        rgb: np.ndarray,
        rem: float,
        accent: tuple[int, int, int],
    ) -> np.ndarray:
        """Mechanical retro split-flap board with animated vertical fold transitions."""
        im = Image.fromarray(rgb, mode="RGB")
        draw = ImageDraw.Draw(im)
        sc = self.scale

        # Current displayed whole-second string & previous second string for fold animation
        whole = int(math.ceil(rem - 1e-6))
        frac_in_sec = rem - math.floor(rem)  # 1.0 right at boundary, decreasing toward 0
        # Fold animation runs smoothly over 0.24s right after each second tick
        if frac_in_sec > 0.001 and rem > 0.0 and rem < self.spec.duration_seconds:
            elapsed_since_tick = 1.0 - frac_in_sec
            flip_t = min(1.0, elapsed_since_tick / 0.24)
        else:
            flip_t = 1.0
        prev_whole = min(int(math.ceil(self.spec.duration_seconds)), whole + 1)

        cur_str = format_countdown_clock(whole, show_hours=self.show_hours)
        prev_str = format_countdown_clock(prev_whole, show_hours=self.show_hours)
        if len(prev_str) != len(cur_str):
            prev_str = cur_str

        # Group into 2-digit tiles ("MM", "SS" or "HH", "MM", "SS")
        groups = cur_str.split(":")
        prev_groups = prev_str.split(":")
        n_groups = len(groups)

        tile_w = int(round((220 if n_groups == 2 else 174) * sc))
        tile_h = int(round((244 if n_groups == 2 else 206) * sc))
        colon_w = int(round(46 * sc))
        total_w = n_groups * tile_w + (n_groups - 1) * colon_w
        x0 = (self.w - total_w) // 2
        y0 = int(round(self.h * (0.54 if self.spec.title else 0.50))) - tile_h // 2
        rad = max(8, int(round(18 * sc)))

        top_fill = (32, 36, 44)
        bot_fill = (24, 27, 34)
        border_col = _rgb_blend((66, 74, 88), accent, 0.28)
        num_col = _rgb_blend(self.pal["text"], accent, 0.35 if (self.spec.warn_final_ten and rem <= 10.0) else 0.0)

        for gi, (g_cur, g_prev) in enumerate(zip(groups, prev_groups)):
            gx = x0 + gi * (tile_w + colon_w)
            mid_y = y0 + tile_h // 2

            # Soft drop shadow behind card
            sh_off = max(3, int(round(7 * sc)))
            draw.rounded_rectangle(
                [gx + sh_off // 2, y0 + sh_off, gx + tile_w + sh_off // 2, y0 + tile_h + sh_off],
                radius=rad,
                fill=(4, 5, 8),
            )
            # Base card (top half lighter, bottom half slightly deeper)
            draw.rounded_rectangle([gx, y0, gx + tile_w, y0 + tile_h], radius=rad, fill=top_fill, outline=border_col, width=max(1, int(round(2 * sc))))
            draw.rounded_rectangle([gx + 2, mid_y, gx + tile_w - 2, y0 + tile_h - 2], radius=max(4, rad - 2), fill=bot_fill)

            # Render crisp static card text onto mini tile so we can animate flap cleanly
            tile_cur = Image.new("RGBA", (tile_w, tile_h), (0, 0, 0, 0))
            ImageDraw.Draw(tile_cur).text((tile_w // 2, tile_h // 2), g_cur, fill=(*num_col, 255), font=self._f_flip_num, anchor="mm")

            changing = (g_cur != g_prev) and (flip_t < 0.99)
            if not changing:
                im.paste(tile_cur, (gx, y0), tile_cur)
            else:
                tile_prev = Image.new("RGBA", (tile_w, tile_h), (0, 0, 0, 0))
                ImageDraw.Draw(tile_prev).text((tile_w // 2, tile_h // 2), g_prev, fill=(*num_col, 255), font=self._f_flip_num, anchor="mm")
                half_h = tile_h // 2
                # Static back halves: top = new digit, bottom = old digit
                top_new = tile_cur.crop((0, 0, tile_w, half_h))
                bot_old = tile_prev.crop((0, half_h, tile_w, tile_h))
                im.paste(top_new, (gx, y0), top_new)
                im.paste(bot_old, (gx, mid_y), bot_old)
            # Animated folding flap (inset 3px so card border stays razor-clean)
                pad_in = max(2, int(round(3 * sc)))
                if flip_t < 0.5:
                    scale_y = max(0.06, math.cos(flip_t * math.pi))
                    fh = max(2, int(round((half_h - pad_in) * scale_y)))
                    flap = Image.new("RGBA", (tile_w - pad_in * 2, half_h - pad_in), (*top_fill, 255))
                    flap.alpha_composite(tile_prev.crop((pad_in, pad_in, tile_w - pad_in, half_h)))
                    flap_res = flap.resize((tile_w - pad_in * 2, fh), Image.Resampling.BILINEAR)
                    im.paste(flap_res, (gx + pad_in, mid_y - fh))
                else:
                    scale_y = max(0.06, math.sin((flip_t - 0.5) * math.pi))
                    fh = max(2, int(round((half_h - pad_in) * scale_y)))
                    flap = Image.new("RGBA", (tile_w - pad_in * 2, half_h - pad_in), (*bot_fill, 255))
                    flap.alpha_composite(tile_cur.crop((pad_in, half_h, tile_w - pad_in, tile_h - pad_in)))
                    flap_res = flap.resize((tile_w - pad_in * 2, fh), Image.Resampling.BILINEAR)
                    im.paste(flap_res, (gx + pad_in, mid_y))

            # Center mechanical split line & side hinge pins
            draw.line([gx + 2, mid_y, gx + tile_w - 2, mid_y], fill=(8, 10, 14), width=max(2, int(round(3 * sc))))
            pin_w = max(3, int(round(6 * sc)))
            pin_h = max(6, int(round(16 * sc)))
            draw.rounded_rectangle([gx - 1, mid_y - pin_h // 2, gx + pin_w, mid_y + pin_h // 2], radius=2, fill=border_col)
            draw.rounded_rectangle([gx + tile_w - pin_w, mid_y - pin_h // 2, gx + tile_w + 1, mid_y + pin_h // 2], radius=2, fill=border_col)

            # Luminous colon dots between tile groups
            if gi < n_groups - 1:
                col_cx = gx + tile_w + colon_w // 2
                dot_r = max(4, int(round(9 * sc)))
                for dy_off in (-int(round(38 * sc)), int(round(38 * sc))):
                    draw.ellipse(
                        [col_cx - dot_r, mid_y + dy_off - dot_r, col_cx + dot_r, mid_y + dy_off + dot_r],
                        fill=accent,
                    )

        return np.asarray(im, dtype=np.uint8)

    def _render_progress_bar(
        self,
        rgb: np.ndarray,
        rem: float,
        frac: float,
        accent: tuple[int, int, int],
    ) -> np.ndarray:
        bar_w = int(round(self.w * 0.68))
        bar_h = max(6, int(round(22 * self.scale)))
        bx0 = (self.w - bar_w) // 2
        by0 = int(round(self.h * 0.67))
        fill_w = int(round(bar_w * max(0.0, min(1.0, frac))))

        if fill_w > 2:
            # Soft neon glow behind active fill bar (computed at half-res for speed)
            hw, hh = max(1, self.w // 2), max(1, self.h // 2)
            glow_lo = np.zeros((hh, hw, 3), dtype=np.uint8)
            rad = bar_h // 2
            cv2.line(
                glow_lo,
                ((bx0 + rad) // 2, (by0 + rad) // 2),
                ((bx0 + max(rad, fill_w - rad)) // 2, (by0 + rad) // 2),
                accent,
                max(3, (bar_h + max(4, int(round(8 * self.scale)))) // 2),
                cv2.LINE_AA,
            )
            glow_lo = cv2.GaussianBlur(glow_lo, (0, 0), sigmaX=max(2.0, 6.0 * self.scale))
            glow_blur = cv2.resize(glow_lo, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
            cv2.addWeighted(rgb, 1.0, glow_blur, 0.55, 0.0, dst=rgb)

            # Crisp rounded bar fill
            cv2.line(
                rgb,
                (bx0 + rad, by0 + rad),
                (bx0 + max(rad, fill_w - rad), by0 + rad),
                accent,
                bar_h,
                cv2.LINE_AA,
            )
            # Bright specular leading bead
            lead_col = _rgb_blend(accent, (255, 255, 255), 0.65)
            cv2.circle(rgb, (bx0 + max(rad, fill_w - rad), by0 + rad), max(2, int(round(rad * 0.68))), lead_col, -1, cv2.LINE_AA)

        txt = format_countdown_clock(rem, show_hours=self.show_hours)
        num_y = int(round(self.h * 0.45))
        txt_col = _rgb_blend(self.pal["text"], accent, 0.28 if (self.spec.warn_final_ten and rem <= 10.0) else 0.0)
        rgb = self._draw_centered_text(rgb, txt, (self.w // 2, num_y), self._f_bar_num, txt_col)

        pct_txt = f"{int(round(frac * 100))}% REMAINING"
        foot_y = by0 + bar_h + int(round(36 * self.scale))
        return self._draw_centered_text(rgb, pct_txt, (self.w // 2, foot_y), self._f_sub, self.pal["muted"], shadow=False)


def render_countdown_thumbnail(spec: CountdownSpec, size: tuple[int, int] = (320, 180)) -> Image.Image:
    """Render a crisp 16:9 cue thumbnail showing the timer at its starting duration."""
    renderer = CountdownRenderer(spec, size=size)
    return renderer.render_image(spec.duration_seconds)


def build_countdown_cue(
    spec: CountdownSpec,
    library: MediaLibrary,
    name: str | None = None,
) -> MediaItem:
    """Create a real-time Countdown MediaItem with cached cue-card thumbnail."""
    folder = library.root / "Countdowns"
    folder.mkdir(parents=True, exist_ok=True)
    thumb_path = folder / f"countdown_{spec.cache_hash()}.png"
    if not thumb_path.is_file():
        render_countdown_thumbnail(spec, size=(320, 180)).save(thumb_path, format="PNG")

    cue_name = (name or "").strip() or spec.default_cue_name()
    return MediaItem(
        name=cue_name,
        path=Path("/"),
        type=MediaType.VIDEO,
        on_end=EndAction.STOP if spec.fade_to_black else EndAction.FREEZE,
        end_fade=spec.fade_to_black,
        source=COUNTDOWN_CUE_SOURCE,
        cover_path=thumb_path,
        countdown=spec,
    )
