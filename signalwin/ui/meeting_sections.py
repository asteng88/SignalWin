"""Official JW Meeting colored section metadata and 6x supersampled workbook graphics.

Sections mirror the official *Our Christian Life and Ministry* Meeting Workbook and
Weekend Meeting styling:
- Opening: Slate Blue + Music Note
- Treasures From God's Word: Teal (#2A6B77) + Faceted Gem
- Apply Yourself to the Field Ministry: Gold (#C18626) + Wheat Stalk
- Living as Christians: Maroon/Crimson (#8E2430) + Sheep
- Public Talk: Royal Blue (#2D6A9F) + Speaker Podium
- Watchtower Study: Deep Indigo (#5B478A) + Watchtower
"""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass

from modernttk.utils import hex_to_rgb
from PIL import Image, ImageDraw, ImageTk


@dataclass(frozen=True)
class MeetingSectionStyle:
    key: str
    title: str
    badge_bg: str      # Official workbook square icon badge color
    text_dark: str     # Readable accent text color on dark surfaces
    text_light: str    # Readable accent text color on light surfaces
    icon: str          # "music" | "gem" | "wheat" | "sheep" | "podium" | "watchtower"


SECTIONS: dict[str, MeetingSectionStyle] = {
    "opening": MeetingSectionStyle(
        key="opening",
        title="OPENING",
        badge_bg="#3B6287",
        text_dark="#7FB3E0",
        text_light="#2D4F70",
        icon="music",
    ),
    "treasures": MeetingSectionStyle(
        key="treasures",
        title="TREASURES FROM GOD’S WORD",
        badge_bg="#2A6B77",
        text_dark="#4BB4C4",
        text_light="#215B66",
        icon="gem",
    ),
    "apply": MeetingSectionStyle(
        key="apply",
        title="APPLY YOURSELF TO THE FIELD MINISTRY",
        badge_bg="#C18626",
        text_dark="#E5AE4E",
        text_light="#9B6816",
        icon="wheat",
    ),
    "living": MeetingSectionStyle(
        key="living",
        title="LIVING AS CHRISTIANS",
        badge_bg="#8E2430",
        text_dark="#E06674",
        text_light="#7C1D28",
        icon="sheep",
    ),
    "public_talk": MeetingSectionStyle(
        key="public_talk",
        title="PUBLIC TALK",
        badge_bg="#2D6A9F",
        text_dark="#60A8E8",
        text_light="#1F5485",
        icon="podium",
    ),
    "watchtower": MeetingSectionStyle(
        key="watchtower",
        title="WATCHTOWER STUDY",
        badge_bg="#5B478A",
        text_dark="#A68EE0",
        text_light="#483673",
        icon="watchtower",
    ),
}


def section_for_midweek_label(section_label: str) -> MeetingSectionStyle:
    """Map a ``MeetingMediaItem.section`` string from a Midweek meeting to its official workbook section."""
    low = (section_label or "").lower()
    if "opening" in low:
        return SECTIONS["opening"]
    if "treasure" in low:
        return SECTIONS["treasures"]
    if "apply" in low or "field ministry" in low:
        return SECTIONS["apply"]
    if any(k in low for k in ("living", "middle", "concluding", "bible study", "gb update")):
        return SECTIONS["living"]
    return SECTIONS["treasures"]


def section_for_cue_source(source: str | None) -> MeetingSectionStyle | None:
    """Resolve a ``MediaItem.source`` tag to its JW Meeting section header (or ``None`` for non-meeting cues)."""
    if not source:
        return None
    low = source.lower()
    if low.startswith("public talk"):
        return SECTIONS["public_talk"]
    if low.startswith("watchtower"):
        return SECTIONS["watchtower"]
    if low.startswith("midweek"):
        return section_for_midweek_label(source)
    return None


def _draw_round_seg(
    draw: ImageDraw.ImageDraw,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    w: float,
    col: tuple[int, int, int, int],
) -> None:
    draw.line([(x0, y0), (x1, y1)], fill=col, width=max(1, int(round(w))))
    r = w / 2.0
    draw.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=col)
    draw.ellipse([x1 - r, y1 - r, x1 + r, y1 + r], fill=col)


_PIL_ICON_CACHE: dict[tuple[str, int, str, str | None], Image.Image] = {}
_TK_ICON_CACHE: dict[tuple[int, str, int, str, str | None], ImageTk.PhotoImage] = {}


def render_section_badge_pil(
    section: MeetingSectionStyle,
    size: int = 24,
    *,
    bg_hex: str | None = None,
) -> Image.Image:
    """Render a crisp 6x supersampled rounded square badge with the official workbook graphic."""
    key = (section.icon, int(size), section.badge_bg, bg_hex)
    cached = _PIL_ICON_CACHE.get(key)
    if cached is not None:
        return cached

    sc = 6
    S = size * sc
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")

    br, bg_g, bb = hex_to_rgb(section.badge_bg)
    rad = int(round(S * 0.22))
    draw.rounded_rectangle([0, 0, S - 1, S - 1], radius=rad, fill=(br, bg_g, bb, 255))

    fg = (255, 255, 255, 248)
    fg_soft = (255, 255, 255, 195)
    bg_cut = (br, bg_g, bb, 255)
    sw = max(2.0, S * 0.068)

    if section.icon == "gem":
        # Official Treasures From God's Word faceted diamond / gem
        top_l = (S * 0.30, S * 0.25)
        top_r = (S * 0.70, S * 0.25)
        mid_l = (S * 0.17, S * 0.44)
        mid_r = (S * 0.83, S * 0.44)
        bot = (S * 0.50, S * 0.80)
        draw.polygon([top_l, top_r, mid_r, bot, mid_l], fill=fg)
        # Clean facet cutout lines in badge_bg so it reads unmistakably as a cut jewel
        fw = max(2, int(round(S * 0.042)))
        draw.line([mid_l, mid_r], fill=bg_cut, width=fw)
        draw.line([(S * 0.36, S * 0.44), (S * 0.50, S * 0.25), (S * 0.64, S * 0.44)], fill=bg_cut, width=fw)
        draw.line([(S * 0.36, S * 0.44), bot], fill=bg_cut, width=fw)
        draw.line([(S * 0.64, S * 0.44), bot], fill=bg_cut, width=fw)

    elif section.icon == "wheat":
        # Official Apply Yourself to the Field Ministry wheat stalk
        # Diagonal stem from bottom-left to top-right
        _draw_round_seg(draw, S * 0.24, S * 0.78, S * 0.72, S * 0.28, sw * 0.9, fg)
        # Paired wheat grains along stem
        for t in (0.28, 0.50, 0.72):
            gx = S * (0.24 + 0.48 * t)
            gy = S * (0.78 - 0.50 * t)
            # Upper-left grain
            ul = [
                (gx, gy),
                (gx - S * 0.11, gy - S * 0.04),
                (gx - S * 0.13, gy - S * 0.16),
                (gx - S * 0.02, gy - S * 0.12),
            ]
            draw.polygon(ul, fill=fg)
            # Lower-right grain
            lr = [
                (gx, gy),
                (gx + S * 0.12, gy + S * 0.02),
                (gx + S * 0.16, gy + S * 0.13),
                (gx + S * 0.04, gy + S * 0.11),
            ]
            draw.polygon(lr, fill=fg)
        # Top tip grain
        tx, ty = S * 0.72, S * 0.28
        tip = [
            (tx, ty),
            (tx + S * 0.03, ty - S * 0.11),
            (tx + S * 0.11, ty - S * 0.11),
            (tx + S * 0.11, ty - S * 0.03),
        ]
        draw.polygon(tip, fill=fg)

    elif section.icon == "sheep":
        # Official Living as Christians woolly sheep silhouette
        # Fluffy cloud body (overlapping circles)
        for cx_f, cy_f, r_f in (
            (0.42, 0.48, 0.14),
            (0.55, 0.44, 0.15),
            (0.67, 0.50, 0.13),
            (0.54, 0.56, 0.14),
            (0.42, 0.57, 0.12),
        ):
            cx, cy, rr = S * cx_f, S * cy_f, S * r_f
            draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=fg)
        # Head facing left + ear
        hx, hy = S * 0.27, S * 0.45
        draw.ellipse([hx - S * 0.10, hy - S * 0.08, hx + S * 0.10, hy + S * 0.09], fill=fg)
        draw.ellipse([hx - S * 0.02, hy - S * 0.12, hx + S * 0.09, hy - S * 0.03], fill=fg_soft)
        # 4 crisp legs
        leg_w = sw * 0.85
        for lx in (0.38, 0.46, 0.60, 0.68):
            _draw_round_seg(draw, S * lx, S * 0.63, S * lx, S * 0.78, leg_w, fg)

    elif section.icon == "music":
        # Crisp beamed eighth notes for Opening Song
        # Two noteheads
        draw.ellipse([S * 0.20, S * 0.60, S * 0.40, S * 0.78], fill=fg)
        draw.ellipse([S * 0.55, S * 0.54, S * 0.75, S * 0.72], fill=fg)
        # Stems
        _draw_round_seg(draw, S * 0.37, S * 0.68, S * 0.37, S * 0.28, sw, fg)
        _draw_round_seg(draw, S * 0.72, S * 0.62, S * 0.72, S * 0.22, sw, fg)
        # Top beam
        draw.polygon(
            [(S * 0.35, S * 0.25), (S * 0.75, S * 0.19), (S * 0.75, S * 0.30), (S * 0.35, S * 0.36)],
            fill=fg,
        )

    elif section.icon == "podium":
        # Public Talk speaker silhouette + lectern
        draw.ellipse([S * 0.40, S * 0.14, S * 0.60, S * 0.34], fill=fg)
        draw.pieslice([S * 0.27, S * 0.35, S * 0.73, S * 0.62], start=180, end=360, fill=fg)
        # Clean separator gap between speaker and lectern top
        draw.rectangle([S * 0.22, S * 0.48, S * 0.78, S * 0.53], fill=bg_cut)
        draw.rounded_rectangle([S * 0.24, S * 0.52, S * 0.76, S * 0.61], radius=int(S * 0.03), fill=fg)
        draw.rectangle([S * 0.42, S * 0.60, S * 0.58, S * 0.78], fill=fg)
        draw.rounded_rectangle([S * 0.30, S * 0.76, S * 0.70, S * 0.84], radius=int(S * 0.03), fill=fg)

    elif section.icon == "watchtower":
        # Classic Watchtower turret icon
        # Battlement crenellations (3 merlons)
        for mx in (0.24, 0.43, 0.62):
            draw.rectangle([S * mx, S * 0.18, S * (mx + 0.14), S * 0.31], fill=fg)
        # Crown parapet
        draw.rectangle([S * 0.24, S * 0.29, S * 0.76, S * 0.41], fill=fg)
        # Tapered tower body
        draw.polygon(
            [(S * 0.30, S * 0.41), (S * 0.70, S * 0.41), (S * 0.75, S * 0.82), (S * 0.25, S * 0.82)],
            fill=fg,
        )
        # Arched window cutout in badge_bg
        draw.ellipse([S * 0.42, S * 0.50, S * 0.58, S * 0.64], fill=bg_cut)
        draw.rectangle([S * 0.42, S * 0.57, S * 0.58, S * 0.70], fill=bg_cut)

    down = canvas.resize((size, size), Image.Resampling.LANCZOS)
    if bg_hex:
        r, g, b = hex_to_rgb(bg_hex)
        base = Image.new("RGBA", (size, size), (r, g, b, 255))
        down = Image.alpha_composite(base, down).convert("RGB")

    if len(_PIL_ICON_CACHE) > 256:
        _PIL_ICON_CACHE.clear()
    _PIL_ICON_CACHE[key] = down
    return down


def get_section_badge_photo(
    widget: tk.Misc,
    section: MeetingSectionStyle,
    size: int = 24,
    *,
    bg_hex: str | None = None,
) -> ImageTk.PhotoImage:
    """Return a cached PhotoImage for the section's workbook graphic badge."""
    interp_id = id(widget.tk)
    key = (interp_id, section.icon, int(size), section.badge_bg, bg_hex)
    photo = _TK_ICON_CACHE.get(key)
    if photo is not None:
        return photo
    pil = render_section_badge_pil(section, size=size, bg_hex=bg_hex)
    photo = ImageTk.PhotoImage(pil, master=widget)
    if len(_TK_ICON_CACHE) > 256:
        _TK_ICON_CACHE.clear()
    _TK_ICON_CACHE[key] = photo
    return photo
