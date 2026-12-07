"""MarkdownView — Crisp, theme-aware native Markdown renderer for SignalWin Help & Manual."""

from __future__ import annotations

import re
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from typing import Callable

import modernttk as mtk
from modernttk.utils import blend_colors

from .theme import palette

_INLINE_RE = re.compile(
    r"(`[^`]+`|\*\*[^*]+\*\*|\*[^*\n]+\*|\[[^\]]+\]\([^)]+\))"
)


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9\s-]", "", text.lower())
    s = re.sub(r"[\s-]+", "-", s).strip("-")
    return s


def _strip_md_inline(text: str) -> str:
    """Plain text version of inline markdown (for table cell measurement / fallback)."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text


class MarkdownView(mtk.Frame):
    """Scrollable rich Markdown viewer supporting headings, lists, tables, callouts, code pills, and anchor links."""

    def __init__(
        self,
        parent: tk.Misc,
        markdown_text: str = "",
        *,
        height: int = 480,
        on_headings_ready: Callable[[list[tuple[str, str]]], None] | None = None,
    ) -> None:
        super().__init__(parent, surface_role="surface")
        self._markdown = markdown_text
        self._on_headings_ready = on_headings_ready
        self._anchors: dict[str, str] = {}
        self._headings: list[tuple[str, str]] = []  # (title, slug)
        self._link_counter = 0
        self._embedded_tables: list[tk.Frame] = []
        self._search_matches: list[str] = []
        self._search_idx: int = -1

        p = palette()
        self.configure(highlightbackground=p.border, highlightthickness=1)

        body = tk.Frame(self, bg=p.surface, bd=0, highlightthickness=0)
        body.pack(fill="both", expand=True)

        self.text = tk.Text(
            body,
            wrap="word",
            bg=p.surface,
            fg=p.fg,
            insertbackground=p.fg,
            selectbackground=blend_colors(p.surface, p.primary, 0.35),
            selectforeground=p.fg,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=20,
            pady=16,
            cursor="arrow",
            spacing1=1,
            spacing2=2,
            spacing3=2,
        )
        self.text.configure(height=max(10, height // 20))

        self.scrollbar = mtk.Scrollbar(body, orient="vertical", command=self.text.yview, thickness=10)
        self.text.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y", padx=(2, 4), pady=6)
        self.text.pack(side="left", fill="both", expand=True)

        self.text.bind("<MouseWheel>", self._on_mousewheel)
        self.text.bind("<Configure>", self._on_text_resize)

        self._setup_tags()
        if markdown_text:
            self.set_markdown(markdown_text)

    def _on_mousewheel(self, e: tk.Event) -> str:
        delta = getattr(e, "delta", 0)
        if delta:
            steps = int(-1 * (delta / 120)) * 3
            if steps == 0:
                steps = -3 if delta > 0 else 3
            self.text.yview_scroll(steps, "units")
        return "break"

    def _on_text_resize(self, _e: tk.Event) -> None:
        w = max(360, self.text.winfo_width() - 48)
        for tbl in self._embedded_tables:
            if tbl.winfo_exists():
                tbl.configure(width=w)

    @property
    def headings(self) -> list[tuple[str, str]]:
        return list(self._headings)

    def _setup_tags(self) -> None:
        p = palette()
        dark = p.mode == "dark"
        fam = p.font_family

        self._f_body = tkfont.Font(family=fam, size=10)
        self._f_bold = tkfont.Font(family=fam, size=10, weight="bold")
        self._f_italic = tkfont.Font(family=fam, size=10, slant="italic")
        self._f_code = tkfont.Font(family="Consolas", size=9)
        self._f_h1 = tkfont.Font(family=fam, size=17, weight="bold")
        self._f_h2 = tkfont.Font(family=fam, size=12, weight="bold")
        self._f_h3 = tkfont.Font(family=fam, size=10, weight="bold")
        self._f_quote = tkfont.Font(family=fam, size=10)

        code_bg = blend_colors(p.surface, p.primary, 0.16 if dark else 0.10)
        code_fg = blend_colors(p.primary, "#ffffff", 0.30) if dark else p.primary
        quote_bg = blend_colors(p.surface, p.primary, 0.10 if dark else 0.06)
        block_bg = p.surface_alt
        hl_bg = blend_colors(p.surface, p.warning, 0.42 if dark else 0.30)

        t = self.text
        t.tag_configure("body", font=self._f_body, foreground=p.fg, spacing3=6)
        t.tag_configure("bold", font=self._f_bold, foreground=p.fg)
        t.tag_configure("italic", font=self._f_italic, foreground=p.fg_muted)
        t.tag_configure("code", font=self._f_code, background=code_bg, foreground=code_fg)
        t.tag_configure("codeblock", font=self._f_code, background=block_bg, foreground=p.fg, lmargin1=14, lmargin2=14, rmargin=14, spacing1=4, spacing3=4)
        t.tag_configure("h1", font=self._f_h1, foreground=p.fg, spacing1=4, spacing3=8)
        t.tag_configure("h2", font=self._f_h2, foreground=p.primary, spacing1=14, spacing3=6)
        t.tag_configure("h3", font=self._f_h3, foreground=p.fg, spacing1=10, spacing3=4)
        t.tag_configure("bullet_item", font=self._f_body, foreground=p.fg, lmargin1=14, lmargin2=28, spacing3=4)
        t.tag_configure("bullet_glyph", font=self._f_bold, foreground=p.primary)
        t.tag_configure("num_item", font=self._f_body, foreground=p.fg, lmargin1=14, lmargin2=32, spacing3=4)
        t.tag_configure("num_glyph", font=self._f_bold, foreground=p.primary)
        t.tag_configure(
            "quote",
            font=self._f_quote,
            foreground=p.fg,
            background=quote_bg,
            lmargin1=16,
            lmargin2=16,
            rmargin=14,
            spacing1=6,
            spacing3=6,
        )
        t.tag_configure("link", font=self._f_body, foreground=p.primary, underline=True)
        t.tag_configure("search_hit", background=hl_bg, foreground=p.fg)
        t.tag_configure("search_cur", background=p.primary, foreground="#ffffff")
        # Ensure inline formatting & search highlights always win over block styles (quote, bullet_item, etc.)
        for inline_tag in ("bold", "italic", "code", "link", "search_hit", "search_cur"):
            t.tag_raise(inline_tag)

    def _insert_divider(self) -> None:
        p = palette()
        hr = tk.Frame(self.text, height=1, width=540, bg=p.divider, bd=0, highlightthickness=0)
        hr.pack_propagate(False)
        hr.bind("<MouseWheel>", self._on_mousewheel)
        self._embedded_tables.append(hr)
        self.text.insert("end", "\n")
        self.text.window_create("end", window=hr, align="center")
        self.text.insert("end", "\n")

    def _insert_inline(self, text: str, base_tag: str) -> None:
        t = self.text
        pos = 0
        for m in _INLINE_RE.finditer(text):
            if m.start() > pos:
                t.insert("end", text[pos : m.start()], (base_tag,))
            tok = m.group(0)
            if tok.startswith("`") and tok.endswith("`"):
                t.insert("end", f" {tok[1:-1]} ", (base_tag, "code"))
            elif tok.startswith("**") and tok.endswith("**"):
                t.insert("end", tok[2:-2], (base_tag, "bold"))
            elif tok.startswith("*") and tok.endswith("*"):
                t.insert("end", tok[1:-1], (base_tag, "italic"))
            elif tok.startswith("["):
                lm = re.match(r"^\[([^\]]+)\]\(([^)]+)\)$", tok)
                if lm:
                    lbl, target = lm.group(1), lm.group(2).strip()
                    self._link_counter += 1
                    ltag = f"md_link_{self._link_counter}"
                    t.insert("end", lbl, (base_tag, "link", ltag))
                    t.tag_bind(ltag, "<Enter>", lambda _e: t.configure(cursor="hand2"))
                    t.tag_bind(ltag, "<Leave>", lambda _e: t.configure(cursor="arrow"))
                    t.tag_bind(ltag, "<Button-1>", lambda _e, tgt=target: self._handle_link(tgt))
                else:
                    t.insert("end", tok, (base_tag,))
            pos = m.end()
        if pos < len(text):
            t.insert("end", text[pos:], (base_tag,))

    def _insert_table(self, header_cells: list[str], body_rows: list[list[str]]) -> None:
        p = palette()
        dark = p.mode == "dark"
        ncols = max(1, len(header_cells))
        hdr_bg = blend_colors(p.surface, p.primary, 0.14 if dark else 0.08)
        row_even = p.surface
        row_odd = p.surface_alt

        outer = tk.Frame(
            self.text,
            bg=p.border,
            bd=0,
            highlightthickness=0,
            padx=1,
            pady=1,
        )
        outer.bind("<MouseWheel>", self._on_mousewheel)
        grid_host = tk.Frame(outer, bg=p.border, bd=0, highlightthickness=0)
        grid_host.pack(fill="both", expand=True)
        grid_host.bind("<MouseWheel>", self._on_mousewheel)

        # Proportion columns cleanly based on longest text per column
        col_max = [max(8, len(_strip_md_inline(h))) for h in header_cells]
        for row in body_rows:
            for ci in range(min(ncols, len(row))):
                col_max[ci] = max(col_max[ci], min(55, len(_strip_md_inline(row[ci]))))
        for ci in range(ncols):
            grid_host.columnconfigure(ci, weight=max(1, col_max[ci]))

        # Header row
        for ci, htxt in enumerate(header_cells):
            cell = tk.Frame(grid_host, bg=hdr_bg, padx=10, pady=7)
            cell.grid(row=0, column=ci, sticky="nsew", padx=(0, 1 if ci < ncols - 1 else 0), pady=(0, 1))
            cell.bind("<MouseWheel>", self._on_mousewheel)
            lbl = tk.Label(
                cell,
                text=_strip_md_inline(htxt),
                bg=hdr_bg,
                fg=p.fg,
                font=self._f_bold,
                anchor="w",
                justify="left",
            )
            lbl.pack(fill="x", anchor="w")
            lbl.bind("<MouseWheel>", self._on_mousewheel)

        # Data rows
        for ri, row in enumerate(body_rows, start=1):
            rbg = row_even if ri % 2 == 1 else row_odd
            for ci in range(ncols):
                raw_val = row[ci] if ci < len(row) else ""
                is_first = ci == 0
                cell = tk.Frame(grid_host, bg=rbg, padx=10, pady=6)
                cell.grid(
                    row=ri,
                    column=ci,
                    sticky="nsew",
                    padx=(0, 1 if ci < ncols - 1 else 0),
                    pady=(0, 1 if ri < len(body_rows) else 0),
                )
                cell.bind("<MouseWheel>", self._on_mousewheel)
                plain = _strip_md_inline(raw_val)
                # Style pure backtick shortcut cells with monospace accent
                is_code_cell = raw_val.strip().startswith("`") and raw_val.strip().endswith("`")
                fnt = self._f_code if is_code_cell else (self._f_bold if is_first else self._f_body)
                fg_c = (blend_colors(p.primary, "#ffffff", 0.28) if dark else p.primary) if is_code_cell else p.fg
                wrap_w = 180 if (is_first and ncols >= 2) else 340
                lbl = tk.Label(
                    cell,
                    text=plain,
                    bg=rbg,
                    fg=fg_c,
                    font=fnt,
                    anchor="w",
                    justify="left",
                    wraplength=wrap_w,
                )
                lbl.pack(fill="x", anchor="w")
                lbl.bind("<MouseWheel>", self._on_mousewheel)

        self._embedded_tables.append(outer)
        self.text.insert("end", "\n")
        self.text.window_create("end", window=outer, stretch=True)
        self.text.insert("end", "\n\n")

    def _handle_link(self, target: str) -> None:
        if target.startswith("#"):
            self.scroll_to_anchor(target[1:])
        elif target.startswith(("http://", "https://")):
            webbrowser.open(target)

    def scroll_to_anchor(self, slug: str) -> None:
        mark = self._anchors.get(slug)
        if not mark:
            # Fuzzy fallback by prefix/substring
            norm = _slugify(slug)
            mark = self._anchors.get(norm)
            if not mark:
                for k, m in self._anchors.items():
                    if norm in k or k in norm:
                        mark = m
                        break
        if mark:
            try:
                self.text.see(mark)
                # Scroll the heading cleanly to top of viewport
                idx_str = self.text.index(mark)
                line_num = int(idx_str.split(".")[0])
                total_lines = max(1, int(self.text.index("end-1c").split(".")[0]))
                self.text.yview_moveto(max(0.0, (line_num - 1) / float(total_lines)))
                self.text.see(mark)
            except tk.TclError:
                pass

    def find(self, query: str, advance: bool = False) -> tuple[int, int]:
        """Highlight all matches of `query` and jump to the first/next hit. Returns (current_1based, total)."""
        t = self.text
        t.tag_remove("search_hit", "1.0", "end")
        t.tag_remove("search_cur", "1.0", "end")
        q = query.strip()
        if not q:
            self._search_matches.clear()
            self._search_idx = -1
            return (0, 0)

        if not advance or not self._search_matches:
            self._search_matches.clear()
            start = "1.0"
            while True:
                pos = t.search(q, start, stopindex="end", nocase=True)
                if not pos:
                    break
                end_pos = f"{pos}+{len(q)}c"
                t.tag_add("search_hit", pos, end_pos)
                self._search_matches.append(pos)
                start = end_pos
            self._search_idx = 0 if self._search_matches else -1
        else:
            # Re-tag all hits
            for pos in self._search_matches:
                t.tag_add("search_hit", pos, f"{pos}+{len(q)}c")
            self._search_idx = (self._search_idx + 1) % len(self._search_matches)

        if self._search_idx >= 0:
            cur = self._search_matches[self._search_idx]
            t.tag_add("search_cur", cur, f"{cur}+{len(q)}c")
            t.see(cur)
            return (self._search_idx + 1, len(self._search_matches))
        return (0, 0)

    def set_markdown(self, md: str) -> None:
        self._markdown = md
        self._anchors.clear()
        self._headings.clear()
        self._embedded_tables.clear()
        self._link_counter = 0

        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")

        lines = md.replace("\r\n", "\n").split("\n")
        i = 0
        n = len(lines)
        in_code = False

        while i < n:
            line = lines[i]
            stripped = line.strip()

            # Fenced code block
            if stripped.startswith("```"):
                in_code = not in_code
                i += 1
                continue
            if in_code:
                t.insert("end", line + "\n", ("codeblock",))
                i += 1
                continue

            # Blank line
            if not stripped:
                i += 1
                continue

            # Horizontal rule
            if re.match(r"^[-*_]{3,}$", stripped):
                self._insert_divider()
                i += 1
                continue

            # Headings (#, ##, ###)
            hm = re.match(r"^(#{1,3})\s+(.*)$", stripped)
            if hm:
                lvl = len(hm.group(1))
                title = hm.group(2).strip()
                slug = _slugify(title)
                mark = f"md_anchor_{len(self._anchors)}"
                t.mark_set(mark, "end-1c")
                t.mark_gravity(mark, "left")
                self._anchors[slug] = mark
                if lvl == 2 and slug != "contents":
                    self._headings.append((title, slug))
                tag = f"h{lvl}"
                self._insert_inline(title, tag)
                t.insert("end", "\n", (tag,))
                if lvl == 1:
                    self._insert_divider()
                i += 1
                continue

            # Markdown table (header line + |---| separator line)
            if "|" in stripped and (i + 1) < n and re.match(r"^\|?[\s:|-]+\|[\s:|-]*$", lines[i + 1].strip()):
                def _split_row(r: str) -> list[str]:
                    s = r.strip().strip("|")
                    return [c.strip() for c in s.split("|")]

                headers = _split_row(stripped)
                i += 2
                rows: list[list[str]] = []
                while i < n and "|" in lines[i].strip() and lines[i].strip():
                    rows.append(_split_row(lines[i]))
                    i += 1
                self._insert_table(headers, rows)
                continue

            # Blockquote (> ...)
            if stripped.startswith(">"):
                q_lines: list[str] = []
                while i < n and lines[i].strip().startswith(">"):
                    q_lines.append(lines[i].strip().lstrip(">").strip())
                    i += 1
                self._insert_inline(" ".join(q_lines), "quote")
                t.insert("end", "\n\n", ("quote",))
                continue

            # Bulleted list (- or *)
            bm = re.match(r"^(\s*)[-*]\s+(.*)$", line)
            if bm:
                t.insert("end", "•  ", ("bullet_item", "bullet_glyph"))
                self._insert_inline(bm.group(2).strip(), "bullet_item")
                t.insert("end", "\n", ("bullet_item",))
                i += 1
                continue

            # Numbered list (1. ...)
            nm = re.match(r"^(\s*)(\d+)\.\s+(.*)$", line)
            if nm:
                t.insert("end", f"{nm.group(2)}.  ", ("num_item", "num_glyph"))
                self._insert_inline(nm.group(3).strip(), "num_item")
                t.insert("end", "\n", ("num_item",))
                i += 1
                continue

            # Regular paragraph (merge consecutive plain lines)
            para_parts = [stripped]
            i += 1
            while i < n:
                nxt = lines[i].strip()
                if (
                    not nxt
                    or nxt.startswith(("#", ">", "```", "- ", "* "))
                    or re.match(r"^[-*_]{3,}$", nxt)
                    or re.match(r"^\d+\.\s+", nxt)
                    or ("|" in nxt and (i + 1) < n and "---" in lines[i + 1])
                ):
                    break
                para_parts.append(nxt)
                i += 1
            self._insert_inline(" ".join(para_parts), "body")
            t.insert("end", "\n", ("body",))

        t.configure(state="disabled")
        if self._on_headings_ready is not None:
            self._on_headings_ready(list(self._headings))
