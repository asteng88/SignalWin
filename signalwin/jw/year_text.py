"""YearText — wol.jw.org fetcher and 1920x1080 Pillow renderer (port of YearText.swift)."""

from __future__ import annotations

import html
import re
import urllib.request
from dataclasses import dataclass
from datetime import datetime

from PIL import Image, ImageDraw

from .media_client import USER_AGENT
from .verse_image import VerseTheme, VerseTypeface, load_font


@dataclass(frozen=True)
class YearTextData:
    year: int
    text: str
    reference: str
    is_last_year: bool = False


def parse_year_text_html(raw_html: str) -> tuple[str, str] | None:
    m = re.search(r"<p[^>]*>\s*Yeartext[^<]*(?:<[^>]+>[^<]*)*?</p>", raw_html, flags=re.IGNORECASE)
    if not m:
        return None
    s = re.sub(r"<[^>]+>", "", m.group(0))
    s = s.replace("\u200B", "")
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^Yeartext\s*", "", s, flags=re.IGNORECASE).strip()

    parts = re.split(r"\u201D\s*\u2014", s, maxsplit=1)
    if len(parts) != 2:
        parts = re.split(r'"\s*—', s, maxsplit=1)
    if len(parts) != 2:
        return None
    quote = (parts[0].strip() + "\u201D").lstrip()
    ref = parts[1].strip().rstrip(".")
    if len(quote) <= 6 or not ref:
        return None
    return (quote, ref)


def fetch_year_text(year: int | None = None) -> YearTextData:
    target = year or datetime.now().year
    for offset, yr in enumerate((target, target - 1)):
        url = f"https://wol.jw.org/en/wol/d/r1/lp-e/110{yr}212"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if (resp.getcode() or 200) != 200:
                    continue
                body = resp.read().decode("utf-8", errors="ignore")
            parsed = parse_year_text_html(body)
            if parsed is not None:
                return YearTextData(year=yr, text=parsed[0], reference=parsed[1], is_last_year=(offset > 0))
        except Exception:
            continue
    raise RuntimeError("Could not fetch the year text from jw.org.")


def render_year_text(
    text: str,
    reference: str,
    theme_name: str = "Black",
    typeface_name: str = "JW Library",
    size: tuple[int, int] = (1920, 1080),
) -> Image.Image:
    try:
        theme = VerseTheme(theme_name)
    except ValueError:
        theme = VerseTheme.BLACK
    try:
        face = VerseTypeface(typeface_name)
    except ValueError:
        face = VerseTypeface.JW

    w, h = size
    img = Image.new("RGB", (w, h), theme.background)
    draw = ImageDraw.Draw(img)

    full = text if not reference.strip() else f"{text.strip()}\n\u2014{reference.strip().rstrip('.')}."
    box_w = w * 0.585
    max_h = h * 0.62
    font_size = h * 0.0735

    def _wrap_paragraphs(fs: float) -> tuple[list[str], float, ImageFont.ImageFont]:
        fnt = load_font(face, int(round(fs)), bold=True)
        lines: list[str] = []
        for para in full.splitlines():
            words = para.split(" ")
            cur = ""
            for word in words:
                trial = f"{cur} {word}".strip()
                if cur and fnt.getlength(trial) > box_w:
                    lines.append(cur)
                    cur = word
                else:
                    cur = trial
            if cur:
                lines.append(cur)
        line_h = fs * 1.38
        return (lines, len(lines) * line_h, fnt)

    lines, total_h, font = _wrap_paragraphs(font_size)
    while total_h > max_h and font_size > 12:
        font_size -= 1.0
        lines, total_h, font = _wrap_paragraphs(font_size)

    line_h = font_size * 1.38
    y = (h - total_h) * 0.5
    for line in lines:
        draw.text((w * 0.5, y + line_h * 0.5), line, fill=theme.text_color, font=font, anchor="mm")
        y += line_h
    return img
