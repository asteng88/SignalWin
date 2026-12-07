"""VerseImage — 1920x1080 Pillow scripture image renderer (port of VerseImage.swift)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..core.settings_store import assets_root
from .bible_audio import JWBibleAudio


class VerseTheme(str, Enum):
    BLACK = "Black"
    DARK = "Dark"
    LIGHT = "Light"
    NAVY = "Navy"
    SAND = "Sand"

    @property
    def background(self) -> tuple[int, int, int]:
        return {
            VerseTheme.BLACK: (0, 0, 0),
            VerseTheme.DARK: (13, 13, 15),
            VerseTheme.LIGHT: (250, 250, 247),
            VerseTheme.NAVY: (18, 33, 77),
            VerseTheme.SAND: (237, 224, 194),
        }[self]

    @property
    def text_color(self) -> tuple[int, int, int]:
        return {
            VerseTheme.BLACK: (255, 255, 255),
            VerseTheme.DARK: (247, 247, 247),
            VerseTheme.LIGHT: (20, 20, 20),
            VerseTheme.NAVY: (247, 247, 247),
            VerseTheme.SAND: (46, 31, 15),
        }[self]

    @property
    def accent_color(self) -> tuple[int, int, int]:
        return {
            VerseTheme.BLACK: (242, 199, 77),
            VerseTheme.DARK: (242, 199, 77),
            VerseTheme.LIGHT: (26, 77, 179),
            VerseTheme.NAVY: (242, 199, 77),
            VerseTheme.SAND: (140, 64, 26),
        }[self]


class VerseTypeface(str, Enum):
    JW = "JW Library"


class BackgroundKind(str, Enum):
    THEME = "theme"
    COLOR = "color"
    PHOTO = "photo"


@dataclass
class VerseStyle:
    background_kind: BackgroundKind = BackgroundKind.THEME
    theme: VerseTheme = VerseTheme.DARK
    color_rgb: tuple[int, int, int] = (18, 33, 77)
    photo_path: Path | None = None
    photo_dim: float = 0.55
    text_override: tuple[int, int, int] | None = None
    accent_override: tuple[int, int, int] | None = None
    typeface: VerseTypeface = VerseTypeface.JW
    text_size: float = 1.0  # 0.4..1.0
    show_verse_numbers: bool = True
    ellipsis_between_gaps: bool = True
    trim_punctuation: bool = False
    show_reference: bool = True

    def resolved_colors(self) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
        if self.background_kind is BackgroundKind.THEME:
            text_c, acc_c = self.theme.text_color, self.theme.accent_color
        elif self.background_kind is BackgroundKind.PHOTO:
            text_c, acc_c = (250, 250, 250), (247, 204, 82)
        else:
            r, g, b = self.color_rgb
            lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
            if lum > 0.55:
                text_c, acc_c = (20, 20, 20), (26, 77, 179)
            else:
                text_c, acc_c = (250, 250, 250), (247, 204, 82)
        return (self.text_override or text_c, self.accent_override or acc_c)


def load_font(typeface: VerseTypeface, size_px: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size = max(8, int(round(size_px)))
    noto = assets_root() / "Fonts" / "NotoSerif-Bold.ttf"
    candidates: list[str] = []
    if noto.is_file():
        candidates.append(str(noto))
    candidates.extend(["georgiab.ttf", "georgia.ttf", "segoeuib.ttf"])
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def built_in_backgrounds() -> list[Path]:
    bg_dir = assets_root() / "Backgrounds"
    if not bg_dir.is_dir():
        return []
    return sorted(p for p in bg_dir.iterdir() if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))


def format_reference(book_name: str, chapter: int, verses: list[int]) -> str:
    runs = JWBibleAudio.runs(verses)
    parts = [f"{r[0]}-{r[-1]}" if len(r) > 1 else str(r[0]) for r in runs]
    return f"{book_name} {chapter}:{', '.join(parts)}" if parts else f"{book_name} {chapter}"


@dataclass(frozen=True)
class _Span:
    text: str
    is_number: bool = False


def _build_spans(verses: list[tuple[int, str]], style: VerseStyle) -> list[_Span]:
    spans: list[_Span] = []
    prev_num: int | None = None
    for idx, (num, raw_text) in enumerate(verses):
        txt = raw_text.strip()
        if idx == len(verses) - 1 and style.trim_punctuation:
            txt = txt.rstrip(".,;:!?—-")
        if idx > 0:
            if prev_num is not None and num > 0 and num != prev_num + 1 and style.ellipsis_between_gaps:
                spans.append(_Span(" \u2026 "))
            else:
                spans.append(_Span(" "))
        if style.show_verse_numbers and num > 0:
            spans.append(_Span(f"{num} ", is_number=True))
        for w_i, word in enumerate(txt.split(" ")):
            if w_i > 0:
                spans.append(_Span(" "))
            spans.append(_Span(word))
        if num > 0:
            prev_num = num
    return spans


def _wrap_spans(
    spans: list[_Span],
    body_font: ImageFont.ImageFont,
    num_font: ImageFont.ImageFont,
    max_width: float,
) -> list[list[tuple[_Span, float]]]:
    lines: list[list[tuple[_Span, float]]] = []
    cur: list[tuple[_Span, float]] = []
    cur_w = 0.0

    for sp in spans:
        fnt = num_font if sp.is_number else body_font
        w = float(fnt.getlength(sp.text))
        if sp.text == " " and not cur:
            continue
        if cur and cur_w + w > max_width and sp.text != " ":
            # Trim trailing space
            if cur and cur[-1][0].text == " ":
                cur.pop()
            lines.append(cur)
            cur = [(sp, w)]
            cur_w = w
        else:
            cur.append((sp, w))
            cur_w += w
    if cur:
        if cur[-1][0].text == " ":
            cur.pop()
        if cur:
            lines.append(cur)
    return lines


def _measure_height(
    spans: list[_Span],
    typeface: VerseTypeface,
    font_size: float,
    max_width: float,
) -> float:
    body_f = load_font(typeface, int(round(font_size)), bold=False)
    num_f = load_font(typeface, int(round(font_size * 0.55)), bold=True)
    lines = _wrap_spans(spans, body_f, num_f, max_width)
    if not lines:
        return 0.0
    line_h = font_size * 1.18
    return len(lines) * line_h


class VerseImage:
    """1920x1080 virtual-canvas verse renderer with binary-search auto-fit."""

    CANVAS_W = 1920.0
    CANVAS_H = 1080.0
    MARGIN_X = 1920.0 * 0.08  # 153.6
    MARGIN_Y = 1920.0 * 0.08 * 0.9  # 138.24

    @classmethod
    def text_box(cls, show_reference: bool) -> tuple[float, float]:
        ref_h = cls.CANVAS_H * 0.12 if show_reference else 0.0
        return (cls.CANVAS_W - 2.0 * cls.MARGIN_X, cls.CANVAS_H - 2.0 * cls.MARGIN_Y - ref_h)

    @classmethod
    def fitting_size(cls, verses: list[tuple[int, str]], style: VerseStyle) -> float:
        box_w, box_h = cls.text_box(style.show_reference)
        spans = _build_spans(verses, style)
        lo, hi = 12.0, 200.0
        for _ in range(14):
            mid = (lo + hi) * 0.5
            if _measure_height(spans, style.typeface, mid, box_w) <= box_h:
                lo = mid
            else:
                hi = mid
        return lo

    @classmethod
    def render(
        cls,
        verses: list[tuple[int, str]],
        reference: str,
        style: VerseStyle,
        size: tuple[int, int] = (1920, 1080),
        max_points: float | None = None,
    ) -> Image.Image:
        out_w, out_h = size
        sx = out_w / cls.CANVAS_W
        sy = out_h / cls.CANVAS_H

        # 1. Background
        if style.background_kind is BackgroundKind.PHOTO and style.photo_path and style.photo_path.is_file():
            img = Image.new("RGB", (out_w, out_h), (0, 0, 0))
            try:
                with Image.open(style.photo_path) as ph:
                    ph_rgb = ph.convert("RGB")
                    pw, ph_h = ph_rgb.size
                    sc = max(out_w / max(1, pw), out_h / max(1, ph_h))
                    nw, nh = int(round(pw * sc)), int(round(ph_h * sc))
                    resized = ph_rgb.resize((nw, nh), Image.Resampling.LANCZOS)
                    img.paste(resized, ((out_w - nw) // 2, (out_h - nh) // 2))
            except Exception:
                pass
            dim = max(0.0, min(0.85, style.photo_dim))
            if dim > 0:
                overlay = Image.new("RGBA", (out_w, out_h), (0, 0, 0, int(round(dim * 255))))
                img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
        elif style.background_kind is BackgroundKind.COLOR:
            img = Image.new("RGB", (out_w, out_h), style.color_rgb)
        else:
            img = Image.new("RGB", (out_w, out_h), style.theme.background)

        draw = ImageDraw.Draw(img)
        text_color, accent_color = style.resolved_colors()

        # 2. Compute layout in virtual 1920x1080 coordinates so 960x540 previews wrap identically
        box_w, box_h = cls.text_box(style.show_reference)
        spans = _build_spans(verses, style)
        fit = cls.fitting_size(verses, style)
        if max_points is not None:
            fit = min(fit, max_points)
        final_pt = fit * max(0.4, min(1.0, style.text_size))

        body_font = load_font(style.typeface, int(round(final_pt * sy)), bold=False)
        num_font = load_font(style.typeface, int(round(final_pt * 0.55 * sy)), bold=True)
        # Wrap using virtual-scale font measurement
        v_body = load_font(style.typeface, int(round(final_pt)), bold=False)
        v_num = load_font(style.typeface, int(round(final_pt * 0.55)), bold=True)
        lines = _wrap_spans(spans, v_body, v_num, box_w)

        line_h_v = final_pt * 1.18
        total_h_v = len(lines) * line_h_v
        y_v = cls.MARGIN_Y + max(0.0, (box_h - total_h_v) * 0.5)

        for line in lines:
            line_w_v = sum(w for _, w in line)
            x_v = cls.MARGIN_X + (box_w - line_w_v) * 0.5
            for sp, sp_w in line:
                if sp.is_number:
                    draw.text(
                        (x_v * sx, (y_v - final_pt * 0.12) * sy),
                        sp.text,
                        fill=accent_color,
                        font=num_font,
                    )
                else:
                    draw.text((x_v * sx, y_v * sy), sp.text, fill=text_color, font=body_font)
                x_v += sp_w
            y_v += line_h_v

        # 3. Reference footer
        if style.show_reference and reference:
            ref_font = load_font(style.typeface, int(round(54.0 * sy)), bold=True)
            ref_y = 952.0 * sy
            draw.text((out_w * 0.5, ref_y), reference, fill=accent_color, font=ref_font, anchor="mm")

        return img

    @staticmethod
    def write(image: Image.Image, folder: Path, reference: str) -> Path:
        """Save rendered PNG with Windows NTFS-safe filename (colon replaced with dash)."""
        folder.mkdir(parents=True, exist_ok=True)
        # Note: Windows NTFS forbids ':', so replace ':' with '-' safely
        safe_ref = re.sub(r"[^A-Za-z0-9, -]", "-", reference).strip(" .") or "Verse"
        cand = folder / f"{safe_ref}.png"
        n = 2
        while cand.exists():
            cand = folder / f"{safe_ref} {n}.png"
            n += 1
        image.save(cand, format="PNG")
        return cand
