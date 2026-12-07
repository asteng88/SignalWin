"""WelcomeCue — Congregation-branded dreamlike static & seamlessly animated Welcome cue generator."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import av
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..models.media_item import EndAction, MediaItem, MediaType
from .media_library import MediaLibrary
from .settings_store import SettingsStore, assets_root


@dataclass(frozen=True)
class WelcomeBackground:
    key: str
    title: str
    subtitle: str
    motion: str  # "sway" | "mist" | "ripple" | "aurora" | "petals"
    fallback_top: tuple[int, int, int]
    fallback_bottom: tuple[int, int, int]


WELCOME_BACKGROUNDS: tuple[WelcomeBackground, ...] = (
    WelcomeBackground(
        key="golden_meadow",
        title="Golden Meadow",
        subtitle="Sunlit tall grass swaying gently in a warm breeze",
        motion="sway",
        fallback_top=(58, 72, 54),
        fallback_bottom=(142, 118, 62),
    ),
    WelcomeBackground(
        key="misty_valley",
        title="Misty Valley",
        subtitle="Soft morning mist drifting across quiet dawn hills",
        motion="mist",
        fallback_top=(42, 66, 86),
        fallback_bottom=(96, 128, 126),
    ),
    WelcomeBackground(
        key="sunlit_brook",
        title="Sunlit Brook",
        subtitle="Gentle forest stream shimmering in dappled light",
        motion="ripple",
        fallback_top=(26, 62, 52),
        fallback_bottom=(58, 114, 92),
    ),
    WelcomeBackground(
        key="twilight_aurora",
        title="Twilight Aurora",
        subtitle="Peaceful twilight ribbons glowing over still water",
        motion="aurora",
        fallback_top=(18, 28, 62),
        fallback_bottom=(42, 86, 112),
    ),
    WelcomeBackground(
        key="blossom_breeze",
        title="Blossom Breeze",
        subtitle="Soft spring petals drifting lightly in morning air",
        motion="petals",
        fallback_top=(66, 62, 84),
        fallback_bottom=(146, 112, 124),
    ),
)

WELCOME_BG_BY_KEY: dict[str, WelcomeBackground] = {bg.key: bg for bg in WELCOME_BACKGROUNDS}
WELCOME_CUE_SOURCE = "Welcome"


@dataclass
class WelcomeConfig:
    congregation: str = ""
    background: str = "golden_meadow"
    animated: bool = True

    def normalized_bg(self) -> WelcomeBackground:
        return WELCOME_BG_BY_KEY.get(self.background, WELCOME_BACKGROUNDS[0])

    def cache_hash(self) -> str:
        raw = f"{self.congregation.strip()}|{self.normalized_bg().key}|{int(self.animated)}|v2"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def load_welcome_config(settings: SettingsStore) -> WelcomeConfig:
    cong = settings.get_str("welcome.congregation", "").strip()
    bg = settings.get_str("welcome.background", "golden_meadow")
    if bg not in WELCOME_BG_BY_KEY:
        bg = WELCOME_BACKGROUNDS[0].key
    anim = settings.get_bool("welcome.animated", True)
    return WelcomeConfig(congregation=cong, background=bg, animated=anim)


def save_welcome_config(settings: SettingsStore, cfg: WelcomeConfig) -> None:
    settings.set("welcome.congregation", cfg.congregation.strip())
    settings.set("welcome.background", cfg.normalized_bg().key)
    settings.set("welcome.animated", bool(cfg.animated))


def welcome_background_path(key: str) -> Path:
    bg = WELCOME_BG_BY_KEY.get(key, WELCOME_BACKGROUNDS[0])
    return assets_root() / "WelcomeBackgrounds" / f"{bg.key}.png"


def _load_base_background(key: str, size: tuple[int, int]) -> Image.Image:
    """Load and aspect-fill a Welcome background preset onto `size`."""
    w, h = size
    bg = WELCOME_BG_BY_KEY.get(key, WELCOME_BACKGROUNDS[0])
    path = welcome_background_path(bg.key)
    if path.is_file():
        try:
            with Image.open(path) as im:
                src = im.convert("RGB")
                sw, sh = src.size
                ratio = max(w / max(1, sw), h / max(1, sh))
                nw, nh = int(round(sw * ratio)), int(round(sh * ratio))
                res = src.resize((nw, nh), Image.Resampling.LANCZOS)
                left = max(0, (nw - w) // 2)
                top = max(0, (nh - h) // 2)
                return res.crop((left, top, left + w, top + h))
        except Exception:
            pass

    # Clean painterly gradient fallback if asset is absent
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
    c1 = np.array(bg.fallback_top, dtype=np.float32)[None, None, :]
    c2 = np.array(bg.fallback_bottom, dtype=np.float32)[None, None, :]
    grad = np.clip(c1 * (1.0 - y) + c2 * y, 0, 255).astype(np.uint8)
    arr = np.broadcast_to(grad, (h, w, 3)).copy()
    return Image.fromarray(arr, mode="RGB")


def _load_serif_font(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    bundled = assets_root() / "Fonts" / "NotoSerif-Bold.ttf"
    for candidate in (str(bundled), "georgia.ttf", "georgiab.ttf", "segoeuib.ttf"):
        try:
            return ImageFont.truetype(candidate, max(10, int(px)))
        except Exception:
            continue
    return ImageFont.load_default()


def _load_sans_font(px: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    names = ("segoeuib.ttf", "segoeui.ttf") if bold else ("segoeui.ttf", "segoeuib.ttf")
    for candidate in names:
        try:
            return ImageFont.truetype(candidate, max(10, int(px)))
        except Exception:
            continue
    return ImageFont.load_default()


def _wrap_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_w: int,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        cand = f"{cur} {word}"
        if draw.textlength(cand, font=font) <= max_w:
            cur = cand
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def render_welcome_overlay_rgba(size: tuple[int, int], congregation: str) -> Image.Image:
    """Render soft cinematic vignette + crisp Welcome & Congregation typography as an RGBA overlay."""
    w, h = size
    cong = congregation.strip()

    # Soft central radial scrim so luminous white lettering reads cleanly on any scene
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    nx = (xx - w * 0.5) / max(1.0, w * 0.42)
    ny = (yy - h * 0.48) / max(1.0, h * 0.36)
    dist = np.sqrt(nx * nx + ny * ny)
    scrim_alpha = np.clip(1.0 - dist * 0.72, 0.0, 1.0) ** 1.6
    # Subtle outer edge vignette + gentle center readability wash
    edge = np.clip((dist - 0.85) * 0.45, 0.0, 0.38)
    alpha_u8 = np.clip((scrim_alpha * 0.38 + edge * 0.42) * 255.0, 0, 255).astype(np.uint8)
    scrim = np.zeros((h, w, 4), dtype=np.uint8)
    scrim[:, :, 0] = 10
    scrim[:, :, 1] = 14
    scrim[:, :, 2] = 22
    scrim[:, :, 3] = alpha_u8
    overlay = Image.fromarray(scrim, mode="RGBA")

    # Separate text layer + soft Gaussian drop shadow for gallery-grade legibility
    txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(txt_layer)

    scale = h / 720.0
    title_px = max(20, int(round(92 * scale)))
    title_font = _load_serif_font(title_px)

    if cong:
        # Fit congregation cleanly across at most 2 lines
        sub_px = max(14, int(round(42 * scale)))
        max_text_w = int(w * 0.78)
        sub_font = _load_sans_font(sub_px, bold=False)
        lines = _wrap_lines(tdraw, cong, sub_font, max_text_w)
        while len(lines) > 2 and sub_px > max(12, int(round(24 * scale))):
            sub_px -= max(2, int(round(3 * scale)))
            sub_font = _load_sans_font(sub_px, bold=False)
            lines = _wrap_lines(tdraw, cong, sub_font, max_text_w)

        title_y = int(h * 0.42)
        rule_y = int(h * 0.525)
        rule_half = max(36, int(w * 0.09))
        sub_start_y = int(h * 0.575)
        line_step = int(round(sub_px * 1.32))

        tdraw.text((w // 2, title_y), "Welcome", fill=(255, 255, 255, 252), font=title_font, anchor="mm")
        tdraw.rounded_rectangle(
            [w // 2 - rule_half, rule_y - max(1, int(scale)), w // 2 + rule_half, rule_y + max(1, int(scale))],
            radius=max(1, int(scale)),
            fill=(255, 245, 224, 185),
        )
        for i, line in enumerate(lines):
            tdraw.text(
                (w // 2, sub_start_y + i * line_step),
                line,
                fill=(248, 250, 255, 242),
                font=sub_font,
                anchor="mm",
            )
    else:
        tdraw.text((w // 2, int(h * 0.48)), "Welcome", fill=(255, 255, 255, 252), font=title_font, anchor="mm")

    # Soft drop shadow behind typography
    shadow_alpha = txt_layer.split()[3].filter(ImageFilter.GaussianBlur(radius=max(2.0, 8.0 * scale)))
    shadow = Image.new("RGBA", (w, h), (6, 9, 16, 0))
    shadow.putalpha(shadow_alpha.point(lambda a: int(a * 0.65)))

    out = Image.alpha_composite(overlay, shadow)
    out = Image.alpha_composite(out, txt_layer)
    return out


def render_welcome_image(cfg: WelcomeConfig, size: tuple[int, int] = (1920, 1080)) -> Image.Image:
    """Render a crisp static Welcome cue image (RGB) for the given config."""
    base = _load_base_background(cfg.normalized_bg().key, size).convert("RGBA")
    overlay = render_welcome_overlay_rgba(size, cfg.congregation)
    return Image.alpha_composite(base, overlay).convert("RGB")


def render_background_thumbnail(key: str, size: tuple[int, int] = (128, 72)) -> Image.Image:
    """Render a clean 16:9 thumbnail of one of the 5 dreamlike background presets."""
    return _load_base_background(key, size)


def _animate_frame(
    base_rgb: np.ndarray,
    motion: str,
    phase: float,
    x_grid: np.ndarray,
    y_grid: np.ndarray,
    x_norm_lo: np.ndarray,
    y_norm_lo: np.ndarray,
    particles: np.ndarray,
) -> np.ndarray:
    """Compute one smoothly displaced & softly lit dreamlike frame at periodic phase in [0, 2*pi).

    Displacement fields are evaluated at quarter resolution and upscaled linearly (mathematically
    identical for smooth low-frequency wind/water/mist waves, ~12x faster).
    """
    h, w = base_rgb.shape[:2]
    scale = w / 1280.0

    if motion == "sway":
        # Golden Meadow: travelling wind gusts swaying tall sunlit grass + drifting warm bokeh motes
        grass_w = np.clip((y_norm_lo - 0.20) / 0.80, 0.0, 1.0) ** 1.25
        wave1 = np.sin(x_norm_lo * 4.4 - phase + y_norm_lo * 5.0)
        wave2 = np.sin(2.0 * phase - x_norm_lo * 3.0 + y_norm_lo * 3.6)
        dx_lo = (12.0 * wave1 + 4.8 * wave2) * grass_w * scale
        dy_lo = (3.2 * np.cos(x_norm_lo * 3.4 - phase + y_norm_lo * 2.8)) * grass_w * scale
        dx = cv2.resize(dx_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        dy = cv2.resize(dy_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        frame = cv2.remap(
            base_rgb, x_grid + dx, y_grid + dy, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
        )
        # Warm golden sunlight breathing gently across the meadow
        sun_lo = (
            np.exp(-((x_norm_lo - 0.52) ** 2) / 0.22 - ((y_norm_lo - 0.32) ** 2) / 0.14)
            * (0.55 + 0.45 * math.sin(phase))
            * 0.12
        ).astype(np.float32)
        sun = cv2.resize(sun_lo, (w, h), interpolation=cv2.INTER_LINEAR)[:, :, None]
        warm = np.array([255.0, 232.0, 174.0], dtype=np.float32)[None, None, :]
        frame = np.clip(frame.astype(np.float32) * (1.0 - sun) + warm * sun, 0, 255).astype(np.uint8)
        _draw_drifting_motes(frame, particles, phase, color=(255, 240, 186), drift=(0.24, -0.14))
        return frame

    if motion == "mist":
        # Misty Valley: parallax dawn mist layers gliding across hills + gentle reed breeze
        reed_w = np.clip((y_norm_lo - 0.56) / 0.44, 0.0, 1.0) ** 1.3
        dx_lo = (9.0 * np.sin(x_norm_lo * 4.5 - phase + y_norm_lo * 3.8)) * reed_w * scale
        dy_lo = (2.4 * np.cos(x_norm_lo * 3.2 - phase)) * reed_w * scale
        dx = cv2.resize(dx_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        dy = cv2.resize(dy_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        frame = cv2.remap(
            base_rgb, x_grid + dx, y_grid + dy, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
        )
        # Two smooth periodic parallax mist layers drifting across the valley
        band1 = np.exp(-((y_norm_lo - 0.48) ** 2) / 0.055)
        wave1 = 0.52 + 0.34 * np.sin(x_norm_lo * 2.0 * math.pi - phase) + 0.14 * np.cos(x_norm_lo * 4.0 * math.pi - phase + y_norm_lo * 4.0)
        band2 = np.exp(-((y_norm_lo - 0.68) ** 2) / 0.065)
        wave2 = 0.50 + 0.36 * np.sin(x_norm_lo * 2.0 * math.pi - 2.0 * phase + 1.2) + 0.14 * np.cos(x_norm_lo * 4.0 * math.pi + phase)
        ma_lo = np.clip(band1 * wave1 * 0.24 + band2 * wave2 * 0.22, 0.0, 0.36).astype(np.float32)
        ma = cv2.resize(ma_lo, (w, h), interpolation=cv2.INTER_LINEAR)[:, :, None]
        mist_col = np.array([232.0, 242.0, 248.0], dtype=np.float32)[None, None, :]
        frame = np.clip(frame.astype(np.float32) * (1.0 - ma) + mist_col * ma, 0, 255).astype(np.uint8)
        return frame

    if motion == "ripple":
        # Sunlit Brook: flowing water ripples + sunlit caustic shimmer + soft canopy sway
        water_w = np.clip((y_norm_lo - 0.42) / 0.58, 0.0, 1.0) ** 1.15
        canopy_w = np.clip((0.46 - y_norm_lo) / 0.46, 0.0, 1.0) ** 1.25
        dx_lo = (
            (10.0 * np.sin(phase + y_norm_lo * 22.0 + x_norm_lo * 3.8) + 3.8 * np.cos(2.0 * phase - x_norm_lo * 7.0)) * water_w
            + (6.0 * np.sin(x_norm_lo * 3.0 - phase)) * canopy_w
        ) * scale
        dy_lo = (4.2 * np.cos(phase + x_norm_lo * 9.0 + y_norm_lo * 14.0)) * water_w * scale
        dx = cv2.resize(dx_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        dy = cv2.resize(dy_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        frame = cv2.remap(
            base_rgb, x_grid + dx, y_grid + dy, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
        )
        # Dancing sunlit water caustics on the stream
        caustic_lo = (
            water_w
            * (0.5 + 0.5 * np.sin(x_norm_lo * 6.0 * math.pi + phase + y_norm_lo * 10.0))
            * (0.5 + 0.5 * np.cos(y_norm_lo * 14.0 - 2.0 * phase))
            * 0.14
        ).astype(np.float32)
        caustic = cv2.resize(caustic_lo, (w, h), interpolation=cv2.INTER_LINEAR)[:, :, None]
        glint = np.array([232.0, 255.0, 224.0], dtype=np.float32)[None, None, :]
        frame = np.clip(frame.astype(np.float32) * (1.0 - caustic) + glint * caustic, 0, 255).astype(np.uint8)
        _draw_drifting_motes(frame, particles, phase, color=(238, 255, 222), drift=(0.18, -0.08))
        return frame

    if motion == "aurora":
        # Twilight Aurora: flowing luminous sky curtains + shimmering lake reflection + twinkling stars
        sky_w = np.clip((0.66 - y_norm_lo) / 0.66, 0.0, 1.0) ** 1.1
        lake_w = np.clip((y_norm_lo - 0.66) / 0.34, 0.0, 1.0) ** 1.15
        dx_lo = (
            (15.0 * np.sin(x_norm_lo * 3.0 - phase + y_norm_lo * 3.4) + 5.0 * np.cos(2.0 * phase + x_norm_lo * 4.2)) * sky_w
            + (8.0 * np.sin(phase + y_norm_lo * 22.0 + x_norm_lo * 4.5)) * lake_w
        ) * scale
        dy_lo = (5.2 * np.cos(x_norm_lo * 3.6 - phase)) * sky_w * scale
        dx = cv2.resize(dx_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        dy = cv2.resize(dy_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        frame = cv2.remap(
            base_rgb, x_grid + dx, y_grid + dy, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
        )
        # Dual-tone emerald/cyan aurora ribbons sweeping across sky and reflected on water
        curtain1 = (0.5 + 0.5 * np.sin(x_norm_lo * 2.0 * math.pi - phase + y_norm_lo * 2.2)) ** 2
        curtain2 = (0.5 + 0.5 * np.cos(x_norm_lo * 4.0 * math.pi + phase - y_norm_lo * 3.5)) ** 2
        sh_lo = ((sky_w * 0.18 + lake_w * 0.11) * (0.6 * curtain1 + 0.4 * curtain2)).astype(np.float32)
        shimmer = cv2.resize(sh_lo, (w, h), interpolation=cv2.INTER_LINEAR)[:, :, None]
        tint = np.array([120.0, 232.0, 242.0], dtype=np.float32)[None, None, :]
        frame = np.clip(frame.astype(np.float32) * (1.0 - shimmer) + tint * shimmer, 0, 255).astype(np.uint8)
        _draw_drifting_motes(frame, particles, phase, color=(215, 244, 255), drift=(0.0, 0.0), star_mode=True)
        return frame

    # "petals" (Blossom Breeze): swaying spring branches + floating cherry blossom petals
    breeze_w = 0.35 + 0.65 * np.sin(y_norm_lo * math.pi)
    dx_lo = (8.8 * np.sin(y_norm_lo * 3.8 - phase + x_norm_lo * 2.6) + 3.0 * np.cos(2.0 * phase + x_norm_lo * 3.2)) * breeze_w * scale
    dy_lo = (3.4 * np.cos(x_norm_lo * 3.0 - phase)) * breeze_w * scale
    dx = cv2.resize(dx_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    dy = cv2.resize(dy_lo.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    frame = cv2.remap(
        base_rgb, x_grid + dx, y_grid + dy, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
    )
    _draw_drifting_motes(frame, particles, phase, color=(255, 228, 238), drift=(0.30, 0.18), petal_shape=True)
    return frame


def _draw_drifting_motes(
    frame: np.ndarray,
    particles: np.ndarray,
    phase: float,
    color: tuple[int, int, int],
    drift: tuple[float, float],
    petal_shape: bool = False,
    star_mode: bool = False,
) -> None:
    """Blend delicate periodic-looping pollen motes, twinkling stars, or blossom petals into `frame`."""
    h, w = frame.shape[:2]
    scale = w / 1280.0
    frac = phase / (2.0 * math.pi)
    layer = np.zeros((h, w, 3), dtype=np.uint8)
    vx_i = 0 if abs(drift[0]) < 1e-4 else (1 if drift[0] > 0 else -1)
    vy_i = 0 if abs(drift[1]) < 1e-4 else (1 if drift[1] > 0 else -1)

    for px, py, rad, p_off, alpha in particles:
        if star_mode:
            # Pinpoint stars stay gently anchored in the upper night sky and twinkle softly
            x_n = px
            yn = py * 0.56
            twinkle = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(phase * 2.0 + p_off * 3.0)) ** 2
            r = max(1, int(round(rad * 0.42 * scale)))
            col = tuple(min(255, int(c * alpha * 0.65 * twinkle)) for c in color)
            cv2.circle(layer, (int(x_n * w), int(yn * h)), r, col, -1, cv2.LINE_AA)
            continue

        x_n = (px + vx_i * frac + 0.028 * math.sin(phase + p_off)) % 1.0
        yn = (py + vy_i * frac + 0.022 * math.cos(phase + p_off * 1.3)) % 1.0
        cx = int(x_n * w)
        cy = int(yn * h)
        twinkle = 0.55 + 0.45 * math.sin(phase + p_off * 2.0)
        if petal_shape:
            rx = max(2, int(round(rad * 1.15 * scale)))
            ry = max(1, int(round(rad * 0.62 * scale)))
            ang = int((p_off * 57.3 + frac * 360.0) % 360)
            col = tuple(min(255, int(c * alpha * 0.78 * twinkle)) for c in color)
            cv2.ellipse(layer, (cx, cy), (rx, ry), ang, 0, 360, col, -1, cv2.LINE_AA)
        else:
            r = max(1, int(round(rad * 0.75 * scale)))
            col = tuple(min(255, int(c * alpha * 0.52 * twinkle)) for c in color)
            cv2.circle(layer, (cx, cy), r, col, -1, cv2.LINE_AA)

    sigma = max(0.6, 1.0 * scale) if (petal_shape or star_mode) else max(0.9, 1.8 * scale)
    blurred = cv2.GaussianBlur(layer, (0, 0), sigmaX=sigma)
    cv2.add(frame, blurred, dst=frame)


class WelcomeAnimator:
    """Precomputed lightweight animator for real-time Settings preview & HD video export."""

    def __init__(self, cfg: WelcomeConfig, size: tuple[int, int]) -> None:
        self.cfg = WelcomeConfig(
            congregation=cfg.congregation,
            background=cfg.normalized_bg().key,
            animated=cfg.animated,
        )
        self.size = size
        w, h = size
        self.bg = self.cfg.normalized_bg()
        self.base_rgb = np.asarray(_load_base_background(self.bg.key, (w, h)), dtype=np.uint8)

        ov_rgba = np.asarray(render_welcome_overlay_rgba((w, h), self.cfg.congregation), dtype=np.float32)
        ov_a = (ov_rgba[:, :, 3:4] / 255.0).astype(np.float32)
        self._ov_premul = ov_rgba[:, :, :3] * ov_a
        self._inv_a = 1.0 - ov_a

        self._y_grid, self._x_grid = np.mgrid[0:h, 0:w].astype(np.float32)
        lw, lh = max(96, w // 4), max(54, h // 4)
        y_norm_lo, x_norm_lo = np.mgrid[0:lh, 0:lw].astype(np.float32)
        self._x_norm_lo = x_norm_lo / float(lw)
        self._y_norm_lo = y_norm_lo / float(lh)

        # Deterministic per-background seed (stable across processes, unlike built-in hash())
        seed = int.from_bytes(hashlib.sha1(self.bg.key.encode("utf-8")).digest()[:4], "little")
        rng = np.random.default_rng(seed)
        n_parts = 30 if self.bg.motion == "petals" else 22
        self._particles = np.column_stack(
            [
                rng.uniform(0.0, 1.0, n_parts),
                rng.uniform(0.05, 0.95, n_parts),
                rng.uniform(2.8, 6.8, n_parts),
                rng.uniform(0.0, 2.0 * math.pi, n_parts),
                rng.uniform(0.42, 0.85, n_parts),
            ]
        )

    def frame_rgb(self, phase: float) -> np.ndarray:
        anim = _animate_frame(
            self.base_rgb,
            self.bg.motion,
            phase,
            self._x_grid,
            self._y_grid,
            self._x_norm_lo,
            self._y_norm_lo,
            self._particles,
        )
        return np.clip(anim.astype(np.float32) * self._inv_a + self._ov_premul, 0, 255).astype(np.uint8)

    def frame_image(self, phase: float) -> Image.Image:
        return Image.fromarray(self.frame_rgb(phase), mode="RGB")


def render_welcome_video(
    cfg: WelcomeConfig,
    out_path: Path,
    *,
    size: tuple[int, int] = (1280, 720),
    fps: int = 24,
    duration_s: float = 6.0,
    on_progress: Callable[[float], None] | None = None,
) -> Path:
    """Render a seamless looping HD H.264 MP4 Welcome cue with dreamlike animation."""
    w, h = size
    animator = WelcomeAnimator(cfg, (w, h))
    total_frames = max(24, int(round(fps * duration_s)))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".tmp.mp4")

    with av.open(str(tmp_path), mode="w", options={"movflags": "faststart"}) as container:
        vstream = container.add_stream("libx264", rate=fps)
        vstream.width = w
        vstream.height = h
        vstream.pix_fmt = "yuv420p"
        vstream.options = {"preset": "ultrafast", "crf": "20"}

        for idx in range(total_frames):
            phase = (2.0 * math.pi * idx) / float(total_frames)
            comp = animator.frame_rgb(phase)
            vf = av.VideoFrame.from_ndarray(comp, format="rgb24")
            vf.pts = idx
            for pkt in vstream.encode(vf):
                container.mux(pkt)
            if on_progress is not None and (idx % 12 == 0 or idx == total_frames - 1):
                on_progress((idx + 1) / float(total_frames))

        for pkt in vstream.encode():
            container.mux(pkt)

    tmp_path.replace(out_path)
    return out_path


def build_welcome_cue(
    cfg: WelcomeConfig,
    library: MediaLibrary,
    on_progress: Callable[[float], None] | None = None,
) -> MediaItem:
    """Create (or reuse cached) static PNG or animated looping MP4 Welcome cue MediaItem."""
    folder = library.root / "Welcome"
    folder.mkdir(parents=True, exist_ok=True)
    tag = cfg.cache_hash()
    bg = cfg.normalized_bg()

    static_path = folder / f"welcome_{bg.key}_{tag}.png"
    if not static_path.is_file():
        render_welcome_image(cfg, size=(1920, 1080)).save(static_path, format="PNG")

    cong = cfg.congregation.strip()
    cue_name = f"Welcome — {cong}" if cong else "Welcome"

    if cfg.animated:
        video_path = folder / f"welcome_{bg.key}_{tag}.mp4"
        if not video_path.is_file():
            render_welcome_video(cfg, video_path, size=(1280, 720), fps=24, duration_s=6.0, on_progress=on_progress)
        return MediaItem(
            name=cue_name,
            path=video_path,
            type=MediaType.VIDEO,
            on_end=EndAction.LOOP,
            source=WELCOME_CUE_SOURCE,
            cover_path=static_path,
        )

    return MediaItem(
        name=cue_name,
        path=static_path,
        type=MediaType.IMAGE,
        on_end=EndAction.FREEZE,
        source=WELCOME_CUE_SOURCE,
    )


def is_welcome_cue(item: MediaItem) -> bool:
    return item.source == WELCOME_CUE_SOURCE or item.name.strip().lower() == "welcome" or item.name.strip().lower().startswith("welcome —")
