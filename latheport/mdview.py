"""The Markdown page: a widget that shows a Markdown file as GitHub shows it, in Latheport's light or dark theme.

bookport reads the Markdown (its "gfm" flavour); the page is drawn by Qt's rich-text view (QTextBrowser), picked
over a view of our own on typeport by measurement (work notes of the Markdown milestone, stage 19b). The HTML
bookport writes is cut into its top-level blocks; each block is made safe on its own (a block holding raw HTML
goes through the mail cleaner, email.clean_fragment; one holding only what the reader writes needs no parsing),
then turned into the rich text Qt draws: code coloured by language (codecolour), alerts with their icons, task
boxes, quotes, tables, maths drawn by maths.py from bookport's MathML. Blocks are cached, so after an edit only
the blocks that changed are made again; Qt then lays out the page as a whole (its rich text has no partial
layout: a frame per block, which would allow one, measured five times slower to build).

A long page is put in a piece at a time (_grow), the window answering in between: Qt holds Python's lock while it
takes a page in, and its time goes up with the square of the number of tables and code boxes (1 MB with 7,700 of
them: 35 s in one go). The first screen comes first and the rest is added below it; a page to be shown further
down (apart) grows out of sight, what was there staying until it is whole.

Nothing on the page runs or reaches out: links go nowhere by themselves (the view reports them: anchors scroll,
files between pages give file_link, web addresses give web_link for the caller to open), pictures come from the
file's own folder, and a picture from the web waits behind a click, as mail does."""

from __future__ import annotations

import bisect
import hashlib
import html
import math
import os
import re
import threading
import time
import unicodedata
import urllib.parse
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QImageReader,
    QPainter,
    QPainterPath,
    QPen,
    QRawFont,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import QTextBrowser

from . import codecolour, theme

# ---- colours: the page follows theme.py; code, alerts and links take GitHub's colours for each theme

ALERTS = ("note", "tip", "important", "warning", "caution")
MERMAID_NOTE = "Mermaid diagram, shown as its code (diagrams are not drawn)."
FIRST_SCREEN = 24_000  # characters of rich text put on first when a page is long (a few screens' worth)
PIECE = 20_000  # characters of rich text added at a time after that
PIECE_MAKE_S = 0.02  # and no longer than this making a piece's blocks (code colouring, pictures read)
_ALERT_COLOURS = {False: {"note": "#0969da", "tip": "#1a7f37", "important": "#8250df", "warning": "#9a6700",
                          "caution": "#cf222e"},
                  True: {"note": "#4493f8", "tip": "#3fb950", "important": "#ab7df8", "warning": "#d29922",
                         "caution": "#f85149"}}


def page_colours(dark: bool) -> dict[str, str]:
    t = theme.palette(dark)
    return {"page": t["surface"], "text": t["text"], "muted": t["muted"], "border": t["border"],
            "code_bg": "#2b2b2f" if dark else "#f6f8fa", "code_edge": "#3a3a40" if dark else "#e3e6ea",
            "rule": "#3d444d" if dark else "#d1d9e0",
            "link": "#4493f8" if dark else "#0969da", "quote": "#3d444d" if dark else "#d1d9e0",
            "row": "#2a2a2e" if dark else "#f6f8fa", "held": t["accent_soft"], **{
                f"alert_{k}": v for k, v in _ALERT_COLOURS[dark].items()}}


CODE_FONTS = ["Consolas", "Cascadia Mono"]
STYLE = """
body {{ color: {text}; font-family: {fonts}; font-size: 14px; }}
p {{ margin-top: 0px; margin-bottom: 16px; line-height: 121%; }}
a {{ color: {link}; text-decoration: none; }}
h1, h2, h3, h4, h5, h6 {{ font-weight: 600; margin-top: 8px; margin-bottom: 16px; }}
h1 {{ font-size: 28px; }} h2 {{ font-size: 21px; }} h3 {{ font-size: 17.5px; }} h4 {{ font-size: 14px; }}
h5 {{ font-size: 12.25px; }} h6 {{ font-size: 11.9px; color: {muted}; }}
ul, ol {{ margin-top: 0px; margin-bottom: 16px; }}
li {{ line-height: 121%; margin-top: 0px; }}
code {{ font-family: {mono}; font-size: 13px; background-color: {code_bg}; }}
pre {{ font-family: {mono}; font-size: 14px; margin: 0px; line-height: 19px; }}
table.grid {{ margin-bottom: 16px; border-collapse: collapse; }}
th {{ font-weight: 600; }}
del {{ text-decoration: line-through; }}
kbd {{ font-family: {mono}; font-size: 12px; background-color: {code_bg}; }}
"""

# ---- what the reader writes: a block made only of these needs no cleaning (its link targets still get checked)

GFM_TAGS = frozenset({"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code", "em",
                      "strong", "del", "a", "img", "br", "hr", "table", "thead", "tbody", "tr", "th", "td", "input",
                      "div", "section", "sup"})
GFM_ATTRS = frozenset({"id", "class", "href", "title", "src", "alt", "align", "start", "type", "disabled", "checked",
                       "data-source-line", "data-footnote-ref", "data-footnotes", "data-footnote-backref",
                       "aria-describedby", "aria-label"})
_TAG = re.compile(r"""<(/?)([a-zA-Z][a-zA-Z0-9]*)((?:[^>"']|"[^"]*"|'[^']*')*)>""")
_ATTR = re.compile(r"""([^\s"'=<>/`]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'>`]+))?""")


def reader_only(block: str) -> bool:
    """Every < in the block opens a whole tag the reader writes, with only attributes it writes, each value in
    double quotes (so the link check below reads every target): raw HTML that looks otherwise is cleaned."""
    tags = 0
    for m in _TAG.finditer(block):
        tags += 1
        if m.group(2).lower() not in GFM_TAGS:
            return False
        for a in _ATTR.finditer(m.group(3)):
            name = a.group(1).lower()
            if name == "/" and m.group(3).rstrip().endswith("/"):
                continue
            if name not in GFM_ATTRS or (a.group(2) is not None and not a.group(2).startswith('"')):
                return False
    return tags == block.count("<")


_STRIP_WHOLE = re.compile(r"<(style|title|textarea|select|button|noscript|template)\b[\s\S]*?</\1\s*>", re.IGNORECASE)
_STRIP_TAG = re.compile(r"</?(?:style|title|textarea|select|button|noscript|template|input|meta)\b[^>]*>", re.IGNORECASE)


def safe_block(block: str) -> str:
    """The block with nothing that runs or reaches out: the reader's own HTML as it is, anything else through the
    mail cleaner. Styles go too (a page's <style> would restyle the view; GitHub drops them as well)."""
    if reader_only(block):
        return block
    from .converters.email import clean_fragment
    out = clean_fragment(block)
    out = _STRIP_WHOLE.sub("", out)
    return _STRIP_TAG.sub(lambda m: m.group() if 'task-list-item-checkbox' in m.group() else "", out)


# ---- cutting the page into blocks

_OPENERS = frozenset({"ul", "ol", "blockquote", "table", "div", "section", "pre", "details", "dl", "figure"})


def split_blocks(page: str) -> list[str]:
    """The page's top-level blocks: the reader ends every block with a newline, so a cut falls at a newline where
    no container is open. Raw HTML that leaves one open keeps the rest in one block (slower, never wrong)."""
    blocks = []
    depth = 0
    start = 0
    pos = 0
    n = len(page)
    pre = False
    while pos < n:
        nl = page.find("\n", pos)
        if nl < 0:
            nl = n
        line = page[pos:nl]
        for m in _TAG.finditer(line):
            name = m.group(2).lower()
            if pre and name != "pre":
                continue
            if name in _OPENERS and not m.group(3).rstrip().endswith("/"):
                if m.group(1):
                    depth = max(0, depth - 1)
                    if name == "pre":
                        pre = False
                else:
                    depth += 1
                    if name == "pre":
                        pre = True
        pos = nl + 1
        if depth == 0 and line.strip():
            blocks.append(page[start:min(pos, n)])
            start = pos
        elif depth == 0 and not line.strip():
            start = pos
    if start < n and page[start:].strip():
        blocks.append(page[start:])
    return blocks


# ---- maths: $...$ and $$...$$ (and ```math) are taken out before the reader sees them, drawn after

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_CODE_SPAN = re.compile(r"(`+)[\s\S]*?\1")
_INLINE_MATH = re.compile(r"(?<![\\$\w])\$(?=[^\s$])((?:[^$\\\n]|\\.){1,2000}?)(?<=[^\s\\])\$(?![\d$])")
_DISPLAY_ONE = re.compile(r"(?<![\\$])\$\$([^$\n]{1,4000}?)\$\$")
_MATH_TOKEN = re.compile(r"LPMATH(\d+)X")


def take_maths(text: str) -> tuple[str, list[tuple[str, bool]]]:
    """(text with each formula replaced by a token the reader leaves alone, [(TeX, display)])."""
    if "$" not in text:
        return text, []
    found: list[tuple[str, bool]] = []

    def token(tex: str, display: bool) -> str:
        found.append((tex.strip(), display))
        return f"LPMATH{len(found) - 1}X"

    out = []
    lines = text.split("\n")
    fence = None
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _FENCE.match(line)
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not line[m.end():].strip():
                fence = None
            out.append(line)
            i += 1
            continue
        if m:
            fence = m.group(1)
            out.append(line)
            i += 1
            continue
        if line.strip() == "$$":  # a display formula over several lines
            end = next((j for j in range(i + 1, min(len(lines), i + 400)) if lines[j].strip() == "$$"), None)
            if end is not None:
                out.append(token("\n".join(lines[i + 1:end]), True))
                out.extend([""] * (end - i))  # the same number of lines, so later ones keep their numbers
                i = end + 1
                continue
        if "$" in line and not line.startswith(("    ", "\t")):
            parts = []
            last = 0
            for cm in _CODE_SPAN.finditer(line):
                parts.append(_maths_in(line[last:cm.start()], token))
                parts.append(cm.group())
                last = cm.end()
            parts.append(_maths_in(line[last:], token))
            line = "".join(parts)
        out.append(line)
        i += 1
    return "\n".join(out), found


def _maths_in(seg: str, token) -> str:
    seg = _DISPLAY_ONE.sub(lambda m: token(m.group(1), True), seg)
    return _INLINE_MATH.sub(lambda m: token(m.group(1), False), seg)


# ---- emoji codes: the common names (the rest by their Unicode names, where one fits)

EMOJI = {"+1": "\U0001F44D", "thumbsup": "\U0001F44D", "-1": "\U0001F44E", "thumbsdown": "\U0001F44E",
         "smile": "\U0001F604", "smiley": "\U0001F603", "grinning": "\U0001F600", "laughing": "\U0001F606",
         "joy": "\U0001F602", "wink": "\U0001F609", "blush": "\U0001F60A", "heart_eyes": "\U0001F60D",
         "thinking": "\U0001F914", "cry": "\U0001F622", "sob": "\U0001F62D", "angry": "\U0001F620",
         "heart": "❤️", "broken_heart": "\U0001F494", "star": "⭐", "sparkles": "✨",
         "fire": "\U0001F525", "tada": "\U0001F389", "rocket": "\U0001F680", "warning": "⚠️",
         "white_check_mark": "✅", "heavy_check_mark": "✔️", "x": "❌", "bug": "\U0001F41B",
         "memo": "\U0001F4DD", "pencil2": "✏️", "bulb": "\U0001F4A1", "zap": "⚡", "lock": "\U0001F512",
         "key": "\U0001F511", "wrench": "\U0001F527", "hammer": "\U0001F528", "gear": "⚙️",
         "package": "\U0001F4E6", "books": "\U0001F4DA", "book": "\U0001F4D6", "link": "\U0001F517",
         "eyes": "\U0001F440", "wave": "\U0001F44B", "clap": "\U0001F44F", "pray": "\U0001F64F",
         "point_right": "\U0001F449", "point_left": "\U0001F448", "ok_hand": "\U0001F44C", "muscle": "\U0001F4AA",
         "100": "\U0001F4AF", "question": "❓", "exclamation": "❗", "information_source": "ℹ️",
         "construction": "\U0001F6A7", "recycle": "♻️", "art": "\U0001F3A8", "lipstick": "\U0001F484",
         "boom": "\U0001F4A5", "coffee": "☕", "beer": "\U0001F37A", "cake": "\U0001F370", "gift": "\U0001F381",
         "trophy": "\U0001F3C6", "chart_with_upwards_trend": "\U0001F4C8", "calendar": "\U0001F4C6",
         "email": "\U0001F4E7", "phone": "☎️", "computer": "\U0001F4BB", "globe_with_meridians": "\U0001F310",
         "arrow_right": "➡️", "arrow_left": "⬅️", "arrow_up": "⬆️",
         "arrow_down": "⬇️", "new": "\U0001F195", "free": "\U0001F193", "sunny": "☀️",
         "cloud": "☁️", "snowflake": "❄️", "umbrella": "☔", "cat": "\U0001F431",
         "dog": "\U0001F436", "penguin": "\U0001F427", "snake": "\U0001F40D", "crab": "\U0001F980",
         "see_no_evil": "\U0001F648", "skull": "\U0001F480", "ghost": "\U0001F47B", "robot": "\U0001F916",
         "no_entry": "⛔", "stop_sign": "\U0001F6D1", "hourglass": "⌛", "alarm_clock": "⏰",
         "mag": "\U0001F50D", "label": "\U0001F3F7️", "pushpin": "\U0001F4CC", "paperclip": "\U0001F4CE",
         "scissors": "✂️", "clipboard": "\U0001F4CB", "file_folder": "\U0001F4C1", "speech_balloon": "\U0001F4AC"}
_EMOJI_CODE = re.compile(r":([a-z0-9_+\-]{1,40}):")
_SKIP_TEXT = re.compile(r"<pre[\s\S]*?</pre>|<code[\s\S]*?</code>|<[^>]*>")


def _emoji(name: str) -> str | None:
    if name in EMOJI:
        return EMOJI[name]
    try:
        ch = unicodedata.lookup(name.replace("_", " ").upper())
    except KeyError:
        return None
    return ch if unicodedata.category(ch) == "So" and ord(ch) >= 0x2190 else None


def emoji_codes(block: str) -> str:
    if ":" not in block:
        return block

    def text(seg: str) -> str:
        return _EMOJI_CODE.sub(lambda m: _emoji(m.group(1)) or m.group(), seg)
    out = []
    last = 0
    for m in _SKIP_TEXT.finditer(block):
        out.append(text(block[last:m.start()]))
        out.append(m.group())
        last = m.end()
    out.append(text(block[last:]))
    return "".join(out)


# ---- links and pictures

_HELD = re.compile(r'href="latheport-web-picture:(\w+)"')
_A_HREF = re.compile(r'(<a\b[^>]*?\s)href="([^"]*)"')
_IMG = re.compile(r"<img\b([^>]*?)/?>", re.IGNORECASE)
_ATTR_Q = re.compile(r'([\w:-]+)="([^"]*)"')
_WEB = re.compile(r"^(?:https?:|//|ftp:)", re.IGNORECASE)
_SAFE_LINK = re.compile(r"^(?:https?:|mailto:|#|[^:]*$|[a-zA-Z]:[\\/])", re.IGNORECASE)


def _link_target(raw: str) -> str | None:
    """A link's address as the page may keep it, or None for one that would run something (javascript: and
    the like) or isn't a web, mail, file or in-page link."""
    url = html.unescape(raw)
    if re.sub(r"[\x00-\x20]", "", url).lower().startswith(("javascript:", "vbscript:", "data:")):
        return None
    if url.startswith("\\\\") or url.lower().startswith("file://") and not url.lower().startswith("file:///"):
        return None  # a share on another computer: opening it reaches out
    return url if _SAFE_LINK.match(url) or url.lower().startswith("file:///") else None


def on_this_computer(path: str | Path, base: str | Path | None) -> bool:
    """False for a path on another computer's share (\\\\host\\share, //host, \\\\?\\UNC\\..., \\\\.\\ devices):
    even looking at one sends the Windows sign-in to that host. A file opened from a share (base: its folder) may
    reach that same share (the user chose it); no other share is ever touched."""
    text = os.path.normpath(str(path))  # as written: Path on Python 3.11 makes \\\\\\host (three) a folder of this disk
    path = Path(path)
    if not text.startswith(("\\\\", "//")):
        return True
    if text.startswith(("\\\\?\\", "\\\\.\\")):
        return False
    base = os.path.normpath(str(base)) if base is not None else ""
    drive = path.drive.lower()
    return bool(drive) and (base.lower() == drive or base.lower().startswith(drive + "\\"))


# ---- the widget

def _pre_block(code: str, lang: str, colours: dict[str, str], code_colours: dict[str, str]) -> str:
    body = codecolour.to_html(code, lang, code_colours)
    return (f'<table width="100%" cellspacing="0" cellpadding="12" bgcolor="{colours["code_bg"]}" '
            f'style="margin-bottom: 16px; border-collapse: collapse; border: 1px solid {colours["code_edge"]};">'
            f'<tr><td bgcolor="{colours["code_bg"]}"><pre style="white-space: pre-wrap;">{body}</pre></td></tr></table>')


HEADING_TOP = '<table width="100%" cellspacing="0" cellpadding="0" style="margin-top: 22px; margin-bottom: 14px;">'
_LIST_TAG = re.compile(r"<(/?)(ul|ol)\b([^>]*)>")
_HEADING_TIGHT = HEADING_TOP.replace("margin-top: 22px", "margin-top: 0px")


_FIRST_BLOCK = re.compile(r"<(p|h[1-6]|li|td|th|div|pre)\b([^>]*)>")


def _mark(block: str, k: int) -> str:
    """The block with its first paragraph (the first thing Qt makes a text block of) carrying user state k, so
    the page can find where each of the source's blocks landed (Qt keeps it and lays out nothing differently). Not an empty
    cell (the bar of a quote or an alert): that one loses it when it comes in with a piece of a page, and the text
    beside it stands as high."""
    found = list(_FIRST_BLOCK.finditer(block))
    m = next((m for m in found if not block.startswith("</td>", m.end())), found[0] if found else None)
    if m is None:
        return block
    attrs = m.group(2)
    if ' style="' in attrs:
        attrs = attrs.replace(' style="', f' style="-qt-user-state: {k}; ', 1)
    else:
        attrs = attrs.rstrip("/") + f' style="-qt-user-state: {k};"' + ("/" if attrs.endswith("/") else "")
    return f"{block[:m.start()]}<{m.group(1)}{attrs}>{block[m.end():]}"


def _join(made: list[str], marks: list[int] | None = None, before: str | None = None) -> str:
    """The page from its blocks. Qt adds the margins of neighbouring blocks where a browser lets them overlap, so
    a big heading at the top of the page, or straight under another heading, drops its own space above. And Qt
    drops a block's bottom margin when a table follows it: alerts, quotes, code and tables are tables here, so one
    after a paragraph or a list takes that 16 px as its own top margin. `before`: the block these go under, for a
    piece of a page."""
    out = []
    prev_heading = before is None or _is_heading(before)  # None: the top of the page
    prev_table = before is None or before.rstrip().endswith("</table>")
    for i, block in enumerate(made):
        if marks is not None and marks[i] >= 0:
            block = _mark(block, marks[i])
        if prev_heading and block.startswith(HEADING_TOP):
            block = _HEADING_TIGHT + block[len(HEADING_TOP):]
        elif not prev_table and block.startswith("<table") and not block.startswith(HEADING_TOP):
            block = _GAP_ABOVE.sub(_gap_above, block, count=1)
        out.append(block)
        prev_heading = _is_heading(block)
        prev_table = block.rstrip().endswith("</table>")
    return "".join(out)


def _is_heading(block: str) -> bool:
    return block.startswith((HEADING_TOP, _HEADING_TIGHT)) or block[:3] in ("<h3", "<h4", "<h5", "<h6")


def _parts_before(block: str) -> bool:
    """A page can be put in up to here and go on with this block, and be the same as put in at once: Qt starts a
    table (big headings, code, quotes, alerts and rules are tables here) by itself, and a plain paragraph's format
    is known. Other blocks would take on something of what stands above them."""
    return block.startswith(("<table", "<p>"))


_GAP_ABOVE = re.compile(r"<table\b([^>]*)>")


def _gap_above(m: re.Match) -> str:
    attrs = m.group(1)
    if ' style="' in attrs:
        return "<table" + attrs.replace(' style="', ' style="margin-top: 16px; ', 1) + ">"
    return f'<table{attrs} style="margin-top: 16px;">'


def _nested_lists(block: str) -> str:
    """A list inside a list item takes no space above or below (as on GitHub)."""
    depth = 0

    def one(m: re.Match) -> str:
        nonlocal depth
        if m.group(1):
            depth -= 1
            return m.group()
        depth += 1
        if depth < 2:
            return m.group()
        attrs = m.group(3)
        if "style=" in attrs:
            attrs = attrs.replace('style="', 'style="margin-top: 0px; margin-bottom: 0px; ', 1)
        else:
            attrs += ' style="margin-top: 0px; margin-bottom: 0px;"'
        return f"<{m.group(2)}{attrs}>"
    return _LIST_TAG.sub(one, block)


_PRE = re.compile(r'<pre><code(?: class="language-([^"]*)")?>([\s\S]*?)</code></pre>')
_ALERT_DIV = re.compile(r'<div class="markdown-alert markdown-alert-(\w+)">\s*<p class="markdown-alert-title">([^<]*)</p>')
_TASK_BOX = re.compile(r'<input\b[^>]*\bclass="task-list-item-checkbox"[^>]*>')
_SOURCE_LINE = re.compile(r'\bdata-source-line="(\d+)"')


def _task_box(m: re.Match) -> str:
    """A task box (as the reader writes it, or with its attributes in another order after the cleaner) as a
    drawn box that is a link to its source line."""
    line = _SOURCE_LINE.search(m.group())
    if line is None:
        return ""
    ticked = re.search(r"\bchecked\b", m.group()) is not None
    return (f'<a href="latheport-task:{line.group(1)}"><img src="latheport-box:{1 if ticked else 0}" width="16" '
            f'height="16" style="vertical-align: middle;" /></a>&nbsp;')
_HEADING = re.compile(r'<(h[1-6]) id="([^"]*)"([^>]*)>([\s\S]*?)</\1>')
_LIST_ITEM = re.compile(r"<(/?)(ul|ol|li)\b([^>]*)>(\s*<p>)?")


def _task_list_bullets(block: str) -> str:
    """Qt styles a whole list one way, and a list holding a task box has no bullets (the boxes stand in their
    place): its plain items get a drawn bullet the size of a box (or their number), as GitHub keeps theirs."""
    stack: list[list] = []  # [tag, holds tasks, next number]

    def one(m: re.Match) -> str:
        closing, tag, attrs = m.group(1), m.group(2), m.group(3)
        if tag in ("ul", "ol"):
            if closing:
                if stack:
                    stack.pop()
            else:
                start = re.search(r'\bstart="(\d+)"', attrs)
                stack.append([tag, "contains-task-list" in attrs, int(start.group(1)) if start else 1])
            return m.group()
        if closing or not stack or not stack[-1][1]:
            return m.group()
        top = stack[-1]
        number = top[2]
        top[2] += 1
        if "task-list-item" in attrs:
            return m.group()
        if top[0] == "ol":
            mark = f"{number}.&nbsp;"
        else:
            depth = sum(1 for s in stack if s[0] == "ul") - 1
            mark = (f'<img src="latheport-bullet:{min(depth, 2)}" width="16" height="16" '
                    f'style="vertical-align: middle;" />&nbsp;')
        return m.group() + mark
    return _LIST_ITEM.sub(one, block)


class PageRead(NamedTuple):
    """A whole document read (read_page): nothing of Qt's, so it can be done on another thread."""
    text: str
    maths: list
    rendered: object  # bookport's: html, blocks, tasks, headings
    blocks: list[str]
    safe: list[str]


def read_page(text: str) -> PageRead:
    from bookport.fmt import gfm
    text, maths = take_maths(text)
    rendered = gfm.render(text, "gfm", tagfilter=False)
    blocks = split_blocks(rendered.html)
    return PageRead(text, maths, rendered, blocks, [safe_block(b) for b in blocks])


class MarkdownView(QTextBrowser):
    """Shows Markdown text as a page. Signals: task_clicked(source line, ticked now), file_link(path, fragment)
    for a link to another file (relative to the page's file), web_link(address) for a web or mail link (the
    caller decides whether to open it). Nothing is opened, run or fetched by the view itself, apart from a web
    picture after its click (through `fetch`, which a caller or test may replace)."""

    task_clicked = Signal(int, bool)
    file_link = Signal(str, str)
    web_link = Signal(str)
    anchor_missing = Signal(str)
    grown = Signal()  # a long page put in piece by piece is all there
    _picture_arrived = Signal(str, QByteArray)

    def __init__(self, parent=None, fetch=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QTextBrowser.NoFrame)
        self.anchorClicked.connect(self._clicked)
        self._picture_arrived.connect(self._got_picture)
        self.fetch = fetch or _fetch_web
        self.base: Path | None = None
        self.text = ""
        self.page_width: int | None = None  # content width; None: up to 980 px, centred
        self.dark = theme.is_dark() if _app_ready() else False
        self._tasks: dict[int, bool] = {}
        self._ids: set[str] = set()
        self._web: dict[str, str] = {}  # held-back web pictures: key -> address
        self._web_shown: dict[str, QImage] = {}
        self._fetching: set[str] = set()
        self._images: dict[str, QImage | None] = {}
        self._blocks: list[str] = []  # the reader's blocks as last shown
        self._cache: dict[str, str] = {}
        self._safe: dict[str, str] = {}  # blocks made safe already (read_page), until they are on the page
        self._maths: list[tuple[str, bool]] = []
        self.blocks_made = 0  # how many blocks the last set_markdown made again (the rest came from the cache)
        self.blocks_replaced = 0  # how many blocks the last set_markdown put on the page (0: nothing changed)
        self.whole = True  # False while a long page is still growing (grow_to puts the rest in at once)
        self.first_line = 1  # the source line the text shown starts at (a part of a longer document: more)
        self.lines: list[tuple[int, int]] = []  # (first, last) source line of each top-level block on the page
        self.headings: list = []  # bookport's headings, lines counted from the whole document's start
        self.part = False  # the page shows part of a longer document (the caller scrolls it; no first screen)
        self.end = True  # the part reaches the document's end (its footnotes are shown)
        self._marks: list[int] = []
        self._placed_marks: list[int] = []
        self._pictures = False  # the page holds pictures from files (fitted to the column on a resize)
        self._tops: dict[int, float] | None = None
        self._on_page: tuple = ([], 1, False, True)  # lines, first_line, part, end of what is on the page now
        self._made: list[str] = []  # the blocks put in so far, as rich text
        self._apart: QTextDocument | None = None  # a page growing out of sight
        self._more = QTimer(self)
        self._more.setSingleShot(True)
        self._more.timeout.connect(self._grow)
        self._after_paint = None
        self._shown = 0
        self._grow_apart = False
        self._apply_colours()

    # -- public

    def set_markdown(self, text: str, base: str | Path | None = None, *, first_line: int = 1, part: bool = False,
                     lines: int | None = None, end: bool = True, skip: int = 0, shown: int = 0,
                     apart: bool = False, read: PageRead | None = None) -> None:
        """Show `text`; `base` is the file's folder (pictures and links between files are relative to it).
        For a part of a longer document: first_line is the source line `text` starts at, part=True, and `lines`
        how many lines of `text` are the part (what comes after them, link and footnote definitions from the
        rest of the document, is read but not shown); end=False for a part that stops before the document's end
        (its footnotes are left off). `skip`: lines at the top of `text` that are read but not shown (references to
        the footnotes the document refers to before the part, so the part's footnotes get the document's numbers);
        first_line and `lines` count from after them. shown: the page shows the text's top down to this source line
        already: at least that much goes in at once, scrolled as it was. apart: the page shows some other place of
        the text: it stays until the new page is whole, which then opens at that same source line. read: read_page of `text`, when the
        caller has it (all of a document only)."""
        base = Path(base) if base is not None else None
        if base != self.base:
            self.base = base
            self._images.clear()
            self._cache.clear()
            self._blocks = []
        self.text = text
        self._code_fonts()
        self.first_line = first_line
        self.part = part
        self.end = end or not part
        self._shown = shown
        self._grow_apart = apart
        self._render(lines, skip, read)

    # -- the source and the page, line by line

    def _block_tops(self) -> dict[int, float]:
        """The top of each top-level block on the page (by its number in the page's lines), found by its user state."""
        if self._tops is None:
            self._tops = {}
            self._add_tops(self.document().begin())
        return self._tops

    def _add_tops(self, block) -> None:
        """The tops from this text block on (a piece added at the end moves none above it)."""
        tops = self._tops
        lay = self.document().documentLayout()
        while block.isValid():
            k = block.userState()
            if k >= 0 and k not in tops:
                tops[k] = lay.blockBoundingRect(block).top()
            block = block.next()

    def _anchors(self) -> list[tuple[float, float]]:
        """(source line, page y) pairs in order, at each block's first line and just after its last."""
        tops = self._block_tops()
        known = sorted(k for k in tops if k < len(self._on_page[0]))
        lines = self._on_page[0]
        pairs: list[tuple[float, float]] = []
        height = self.document().size().height()
        for n, k in enumerate(known):
            first, last = lines[k]
            y = tops[k]
            if pairs and y < pairs[-1][1]:
                continue  # a block that landed above an earlier one (raw HTML): leave it out
            pairs.append((first, y))
            nxt = tops[known[n + 1]] if n + 1 < len(known) else height
            pairs.append((last + 1, max(y, nxt)))
        return pairs

    def y_for_line(self, line: float) -> float | None:
        """Where source line `line` (1-based, fractions within a line) is on the page; None when the page doesn't
        hold it (a part of the document that ends before or starts after it, or a page still growing)."""
        pairs = self._anchors()
        _lines, top_line, part, end = self._on_page
        end = (not part or end) and (self.whole or self._apart is not None)
        if not pairs:
            return None
        if line < pairs[0][0]:
            return 0.0 if not part or top_line <= 1 and line >= 1 else None
        if line > pairs[-1][0]:
            return pairs[-1][1] if end else None
        i = bisect.bisect_right([a for a, _ in pairs], line) - 1
        if i >= len(pairs) - 1:
            return pairs[-1][1]
        (l0, y0), (l1, y1) = pairs[i], pairs[i + 1]
        return y0 if l1 <= l0 else y0 + (y1 - y0) * (line - l0) / (l1 - l0)

    def line_at_y(self, y: float) -> float | None:
        """The source line at page height y (the inverse of y_for_line)."""
        pairs = self._anchors()
        if not pairs:
            return None
        if y <= pairs[0][1]:
            return float(pairs[0][0])
        ys = [b for _, b in pairs]
        i = bisect.bisect_right(ys, y) - 1
        if i >= len(pairs) - 1:
            return float(pairs[-1][0])
        (l0, y0), (l1, y1) = pairs[i], pairs[i + 1]
        return float(l0) if y1 <= y0 else l0 + (l1 - l0) * (y - y0) / (y1 - y0)

    def set_dark(self, dark: bool) -> None:
        """Repaint the page in the dark or light theme (theme.py's palettes)."""
        if dark != self.dark:
            self.dark = dark
            self._apply_colours()
            self._again(apart=False)

    def tick(self, line: int, ticked: bool) -> bool:
        """Show the task box of source line `line` ticked or not, in place (the page is not made again: on a long
        page that would take as long as opening it). False when the page has no box for that line."""
        doc = self.document()
        block = doc.begin()
        target = f"latheport-task:{line}"
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                fmt = frag.charFormat()
                if fmt.isImageFormat() and fmt.anchorHref() == target:
                    img = fmt.toImageFormat()
                    img.setName(f"latheport-box:{1 if ticked else 0}")
                    cur = QTextCursor(doc)
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.KeepAnchor)
                    cur.setCharFormat(img)
                    self._tasks[line] = ticked
                    return True
                it += 1
            block = block.next()
        return False

    def follow_theme(self) -> None:
        self.set_dark(theme.is_dark())

    def scroll_to_id(self, ident: str) -> bool:
        if ident not in self._ids:
            self.anchor_missing.emit(ident)
            return False
        if not self.whole:
            self.grow_to()
        self.scrollToAnchor(ident)
        return True

    def show_web_pictures(self) -> None:
        """Fetch every held-back web picture on the page (the caller's "show pictures" choice)."""
        for key in self._held_keys():
            self._ask(key)

    def held_pictures(self) -> list[str]:
        """The addresses of the web pictures on this page still waiting for a click."""
        return [self._web[k] for k in self._held_keys()]

    def _held_keys(self) -> list[str]:
        if not self.whole:
            self.grow_to()
        keys = []
        for block in self._blocks:
            for key in _HELD.findall(self._cache.get(block, "")):
                if key not in keys and self._web.get(key) not in self._web_shown:
                    keys.append(key)
        return keys

    # -- making the page

    def _apply_colours(self) -> None:
        self.colours = page_colours(self.dark)
        self.code_colours = codecolour.DARK if self.dark else codecolour.LIGHT
        font = QFont([n.strip(' "') for n in theme.fonts().split(",")])
        font.setPixelSize(14)
        self.document().setDefaultFont(font)
        self._code_fonts()
        self.setStyleSheet(f"QTextBrowser {{ background: {self.colours['page']}; color: {self.colours['text']};"
                           f" border: none; }}")

    def _code_fonts(self) -> None:
        """The page's style, with one font for code while it has every letter of the text. Else both (Cascadia Mono has
        Arabic and Hebrew): Windows' whole font list is read for the missing letter anyway (theme.fonts)."""
        first = theme.installed(*CODE_FONTS)
        odd = {c for c in self.text if c > "\x7f"}
        if odd:
            raw = QRawFont.fromFont(QFont(first))
            if not all(raw.supportsCharacter(ord(c)) for c in odd):
                first = CODE_FONTS
        self.document().setDefaultStyleSheet(STYLE.format(**self.colours, fonts=theme.fonts(),
                                                          mono=theme.css(first, "monospace")))

    def _render(self, lines: int | None = None, skip: int = 0, read: PageRead | None = None) -> None:
        from bookport.fmt import gfm
        if read is not None:
            text, self._maths, rendered = read[:3]
        else:
            text, self._maths = take_maths(self.text)
            rendered = gfm.render(text, "gfm", tagfilter=False)
        self._safe = {} if read is None else dict(zip(read.blocks, read.safe, strict=True))
        page = rendered.html
        top = list(rendered.blocks)
        shift = self.first_line - 1 - skip
        limit = None if lines is None else lines + skip
        if limit is not None:  # only the part's own blocks: what the added definitions make is cut off
            keep = [b for b in top if b[0] <= limit]
            if any(b[1] > limit for b in keep):  # an open fence or HTML block ran into them: read the part alone
                text = "\n".join(text.split("\n")[:limit]) + "\n"
                rendered = gfm.render(text, "gfm", tagfilter=False)
                page, keep = rendered.html, list(rendered.blocks)
            else:
                cut = top[len(keep)][2] if len(keep) < len(top) else len(page)
                notes = page.find('<section class="footnotes"', keep[-1][2] if keep else 0)
                body = page[:cut] if notes < 0 else page[:min(cut, notes)]
                page = body + (page[notes:] if notes >= 0 and self.end else "")
            top = keep
        if skip:  # the footnote references put before the part: read (they number the notes), not shown
            k = sum(1 for b in top if b[0] <= skip)
            if k:
                start = top[k][2] if k < len(top) else page.find('<section class="footnotes"', top[k - 1][2])
                start = len(page) if start < 0 else start
                page = page[start:]
                top = [(a, b, o - start) for a, b, o in top[k:]]
        self._tasks = {t.line + shift: t.checked for t in rendered.tasks
                       if t.line > skip and (limit is None or t.line <= limit)}
        self.headings = [h._replace(line=h.line + shift) for h in rendered.headings
                         if h.line > skip and (limit is None or h.line <= limit)]
        self._ids = {h.id for h in self.headings if h.id}
        blocks = split_blocks(page) if read is None else read.blocks
        self._ids.update(re.findall(r'<li id="([^"]+)"', page))
        self._ids.update(re.findall(r'id="(fnref-[^"]+)"', page))
        # which top-level block each piece of the page comes from (a long paragraph is cut into several pieces)
        offsets = [b[2] for b in top]
        self.lines = [(b[0] + shift, b[1] + shift) for b in top]
        marks = []
        pos = 0
        last = -1
        for b in blocks:
            pos = page.find(b, pos)
            k = bisect.bisect_right(offsets, pos) - 1
            marks.append(k if k > last and k >= 0 else -1)
            last = max(last, k)
            pos += len(b)
        self._marks = marks
        self._place(blocks)

    def _rich(self, block: str) -> str:
        key = block if not self._maths or "LPMATH" not in block else block + repr(self._maths)
        out = self._cache.get(key)
        if out is None:
            out = self._make(block)
            self._cache[key] = out
            self.blocks_made += 1
        return out

    def _place(self, blocks: list[str]) -> None:
        """Put the blocks on the page: a short page at once, a long one its first screen and then the rest piece by
        piece. An edit that leaves every block as it was changes nothing."""
        now = (self.lines, self.first_line, self.part, self.end)
        if blocks == self._blocks and not self.document().isEmpty() and self._marks == self._placed_marks:
            self.blocks_replaced = 0
            if self._apart is None:
                self._on_page = now
            return
        self._stop_growing()
        bar = self.verticalScrollBar().value()
        self._blocks = list(blocks)
        self._placed_marks = list(self._marks)
        self.blocks_replaced = len(blocks)
        self._made = []
        # a piece at a time only on a view already on screen: one still opening lays the page out while its window
        # comes up (measured from outside, a 200 KB page in a new window: 0.9 s at once, 1.3 s in two goes)
        long = self.isVisible() and not self.part and sum(map(len, blocks)) > FIRST_SCREEN // 2
        if long and self._grow_apart:
            self.whole = False
            self._apart = self._new_document()
            self._more.start(0)
            return
        self._on_page = now
        if long and (bar == 0 or self._shown):
            shown = self._shown
            self._make_until(lambda size, line: size >= FIRST_SCREEN and line > shown)
        else:
            self._made = [self._rich(b) for b in blocks]
        self._set_html(bar)
        if not self.whole:
            self._after_paint = self._grow  # the rest once the first screen is painted (or soon, if nothing paints)
            self._more.start(250)

    def _set_html(self, bar: int) -> None:
        """The blocks made so far as the page."""
        doc = self.document()
        page = _join(self._made, self._marks[:len(self._made)]).rstrip()  # or a space ends the last line
        doc.setHtml(page)
        self._tops = None
        doc.setDocumentMargin(0)
        self._margins(doc)
        self._pictures = 'src="file:' in page
        if self._pictures:
            self._fit_pictures(doc)
        self.whole = len(self._made) == len(self._blocks)
        self.moveCursor(QTextCursor.Start)  # a cursor left at the end would pull the page down when it's shown
        self.verticalScrollBar().setValue(bar)

    def _again(self, apart: bool) -> None:
        """The same text made again (other colours, a picture that came), the reader staying where they are."""
        self._cache.clear()
        self._blocks = []
        self._shown = 0
        self._grow_apart = apart or self._apart is not None
        self._render()

    # -- a long page, piece by piece

    def _new_document(self) -> QTextDocument:
        """An empty page as wide as this one, to be filled out of sight."""
        doc = QTextDocument(self)  # its pictures come from loadResource, as the page's own do
        doc.setUndoRedoEnabled(False)
        doc.documentLayout().setPaintDevice(self.viewport())
        doc.setDefaultFont(self.document().defaultFont())
        doc.setDefaultStyleSheet(self.document().defaultStyleSheet())
        doc.setDocumentMargin(0)
        doc.setTextWidth(self.viewport().width())
        self._margins(doc)
        return doc

    def _stop_growing(self) -> None:
        self._more.stop()
        self._after_paint = None
        if self._apart is not None:
            self._apart.deleteLater()
            self._apart = None

    def _make_until(self, enough) -> None:
        """More blocks made: at least one, up to where the page can be parted once enough(characters made, source
        line of the next block) is true."""
        first = len(self._made)
        size = line = 0
        for n in range(first, len(self._blocks)):
            block = self._rich(self._blocks[n])
            k = self._marks[n]
            line = self.lines[k][0] if k >= 0 else line
            if n > first and enough(size, line) and _parts_before(block):
                break
            self._made.append(block)
            size += len(block)

    def _grow(self) -> None:
        """The next piece of a long page."""
        if self.whole:
            return
        end = time.perf_counter() + PIECE_MAKE_S
        first = len(self._made)
        self._make_until(lambda size, _line: size >= PIECE or time.perf_counter() > end)
        self._add(first)
        if not self.whole:
            self._more.start(0)

    def grow_to(self, line: float | None = None) -> None:
        """What a growing page still lacks, at once: down to source line `line` (None, or a page growing out of
        sight: all of it)."""
        if self.whole:
            return
        first = len(self._made)
        all_of_it = line is None or self._apart is not None
        self._make_until(lambda _size, at: not all_of_it and at > line + 60)  # and what fills the screen under it
        self._add(first)

    def _add(self, first: int) -> None:
        """The made blocks from `first` on, put at the end of the page (or of the one out of sight)."""
        doc = self._apart or self.document()
        before = self._made[first - 1] if first else None
        page = _join(self._made[first:], self._marks[first:len(self._made)], before).rstrip()
        cur = QTextCursor(doc)
        cur.movePosition(QTextCursor.End)
        cur.beginEditBlock()
        if first and page.startswith("<p"):  # the first line put in keeps the format of the line it lands on
            plain = QTextDocument()
            plain.setDefaultStyleSheet(doc.defaultStyleSheet())
            plain.setHtml("<p>x</p>")
            cur.insertBlock(plain.begin().blockFormat(), QTextCharFormat())
        start = cur.block().blockNumber()
        cur.insertHtml(page)
        cur.endEditBlock()
        if 'src="file:' in page:
            self._pictures = True
            self._fit_pictures(doc, start)
        doc.documentLayout().documentSize()  # laid out now, while the piece is small
        whole = len(self._made) == len(self._blocks)
        if self._apart is not None:
            if whole:
                self._swap()
        elif self._tops is not None:
            self._add_tops(doc.findBlockByNumber(start))
        if whole:
            self._more.stop()
            self.whole = True
            self._safe = {}
            self.grown.emit()

    def _swap(self) -> None:
        """The page that grew out of sight is whole: in it comes, at the source line that was being read."""
        bar = self.verticalScrollBar()
        line = self.line_at_y(bar.value() + 13)
        doc, self._apart = self._apart, None
        self.hold_bar(False)
        old = self.document()
        ours = old.parent() is self  # Qt deletes the view's first page itself
        self.setDocument(doc)
        if ours:
            old.deleteLater()
        self._tops = None
        self._on_page = (self.lines, self.first_line, self.part, self.end)
        self.whole = True
        self._margins(doc)
        y = self.y_for_line(line) if line is not None else None
        bar.setValue(max(0, math.ceil((y or 0) - 13)))

    def hold_bar(self, on: bool) -> None:
        """No scroll bar for a page that isn't all there, but its room kept: the whole page then comes in with its bar
        and the text doesn't move."""
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff if on else Qt.ScrollBarAsNeeded)
        self.setViewportMargins(0, 0, self.verticalScrollBar().sizeHint().width() if on else 0, 0)

    def _margins(self, doc: QTextDocument) -> None:
        root = doc.rootFrame()
        f = root.frameFormat()
        width = self.viewport().width()
        content = self.page_width or min(980, max(200, width - 64))
        side = max(16, (width - content) // 2)
        right = max(16, width - content - side)
        if (f.leftMargin(), f.rightMargin(), f.topMargin(), f.bottomMargin()) == (side, right, 13, 32):
            return  # the same: setting them again would lay the whole page out again
        f.setLeftMargin(side)
        f.setRightMargin(right)
        f.setTopMargin(13)
        f.setBottomMargin(32)
        root.setFrameFormat(f)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._after_paint is not None:
            rest, self._after_paint = self._after_paint, None
            QTimer.singleShot(0, rest)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._margins(self.document())
        if self._pictures:
            self._fit_pictures(self.document())
        if self._apart is not None:
            self._apart.setTextWidth(self.viewport().width())
            self._margins(self._apart)
            self._fit_pictures(self._apart)
        self._tops = None

    def _make(self, block: str) -> str:
        """One of the reader's blocks as safe rich text for Qt."""
        c = self.colours
        safe = self._safe.get(block)
        block = safe_block(block) if safe is None else safe
        block = emoji_codes(block)
        if "LPMATH" in block:
            block = self._maths_html(block)

        def pre(m: re.Match) -> str:
            lang = html.unescape(m.group(1) or "").split()[0] if m.group(1) else ""
            code = html.unescape(m.group(2))
            if lang.lower() == "mermaid":
                note = f'<p style="color: {c["muted"]}; margin-bottom: 4px;">{MERMAID_NOTE}</p>' if MERMAID_NOTE else ""
                return note + _pre_block(code, "", c, self.code_colours)
            if lang.lower() == "math":
                return self._display_maths(code)
            return _pre_block(code.rstrip("\n"), lang, c, self.code_colours)
        block = _PRE.sub(pre, block)
        block = _A_HREF.sub(self._href, block)
        block = _IMG.sub(self._img, block)
        block = _TASK_BOX.sub(_task_box, block)
        if "contains-task-list" in block:
            block = _task_list_bullets(block)
        block = block.replace('<ul class="contains-task-list">', '<ul style="list-style-type: none;">')
        block = block.replace('<ol class="contains-task-list">', '<ol style="list-style-type: none;">')
        block = _HEADING.sub(self._heading, block)
        block = self._containers(block)
        if block.count("<ul") + block.count("<ol") > 1:
            block = _nested_lists(block)
        block = re.sub(r'<h2 id="footnote-label" class="sr-only">[^<]*</h2>',
                       f'<hr style="background-color: {c["rule"]};" />', block)
        block = block.replace('<section class="footnotes" data-footnotes="">',
                              f'<div style="font-size: 12px; color: {c["text"]};">').replace("</section>", "</div>")
        block = re.sub(r"<hr\s*/?>", f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-top: 8px; '
                                     f'margin-bottom: 24px;"><tr><td style="background-color: {c["rule"]}; '
                                     f'font-size: 2px;">&nbsp;</td></tr></table>', block)
        return block

    def _heading(self, m: re.Match) -> str:
        tag, ident, rest, inner = m.groups()
        anchor = f'<a name="{ident}"></a>'
        if tag in ("h1", "h2"):
            size = "28px" if tag == "h1" else "21px"
            return (HEADING_TOP +
                    f'<tr><td style="border-bottom: 1px solid {self.colours["rule"]}; padding-bottom: 2px;">'
                    f'<p style="font-size: {size}; font-weight: 600; margin: 0px;">{anchor}{inner}</p>'
                    f'</td></tr></table>')
        return f"<{tag}{rest}>{anchor}{inner}</{tag}>"

    def _containers(self, block: str) -> str:
        """Quotes and alerts as one-cell tables with a coloured left edge (Qt's rich text has no block borders)."""
        if "<blockquote" not in block and "markdown-alert" not in block and "<table" not in block:
            return block
        c = self.colours
        out = []
        stack = []
        last = 0
        for m in re.finditer(r'<div class="markdown-alert markdown-alert-(\w+)">\s*<p class="markdown-alert-title">'
                             r'([^<]*)</p>|<(/?)(blockquote|div|table)\b([^>]*)>', block):
            out.append(block[last:m.start()])
            last = m.end()
            if m.group(1):
                kind = m.group(1) if m.group(1) in ALERTS else "note"
                colour = c[f"alert_{kind}"]
                out.append(f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-bottom: 16px;"><tr>'
                           f'<td width="4" style="background-color: {colour};"></td><td style="padding-left: 14px;">'
                           f'<p style="color: {colour}; font-weight: 600; margin-bottom: 4px;">'
                           f'<img src="latheport-alert:{kind}" width="16" height="16" />&nbsp;&nbsp;{m.group(2)}</p>')
                stack.append("</td></tr></table>")
                continue
            closing, name, attrs = m.group(3), m.group(4), m.group(5)
            if not closing:
                if name == "blockquote":
                    out.append(f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-bottom: 16px;"><tr>'
                               f'<td width="4" style="background-color: {c["quote"]};"></td>'
                               f'<td style="padding-left: 14px; color: {c["muted"]};">')
                    stack.append("</td></tr></table>")
                elif name == "table" and "cellspacing" not in attrs:
                    out.append(f'<table class="grid" cellspacing="0" cellpadding="7" '
                               f'style="border-collapse: collapse; margin-bottom: 16px;"{attrs}>')
                    stack.append("</table>")
                else:
                    out.append(m.group())
                    stack.append(f"</{name}>")
            else:
                out.append(stack.pop() if stack else m.group())
        out.append(block[last:])
        res = "".join(out)
        if "<th" in res or "<td" in res:
            res = re.sub(r"<(th|td)( align=\"(\w+)\")?>", self._cell, res)
        return res

    def _cell(self, m: re.Match) -> str:
        tag = m.group(1)
        align = f' align="{m.group(3) or "left"}"'
        edge = "2px" if tag == "th" else "1px"
        return (f'<{tag}{align} style="border-bottom: {edge} solid {self.colours["rule"]}; padding: 7px 10px;">')

    def _href(self, m: re.Match) -> str:
        url = _link_target(m.group(2))
        if url is None:
            return m.group(1).rstrip() + " "
        return f'{m.group(1)}href="{html.escape(url)}"'

    def _img(self, m: re.Match) -> str:
        attrs = {k.lower(): html.unescape(v) for k, v in _ATTR_Q.findall(m.group(1))}
        src = attrs.get("src", "")
        alt = html.escape(attrs.get("alt", ""))
        if not src:
            return f"<i>{alt}</i>" if alt else ""
        if src.startswith(("latheport-", "data:")):
            return m.group()
        if _WEB.match(src) or src.startswith("\\\\") or (src.lower().startswith("file://")
                                                           and not src.lower().startswith("file:///")):
            key = hashlib.sha1(src.encode("utf-8", "replace")).hexdigest()[:16]  # the same on every page made
            self._web[key] = src
            if src in self._web_shown:
                return f'<img src="latheport-web:{key}" alt="{alt}" />'
            host = urllib.parse.urlsplit(src if "//" in src else "//" + src.lstrip("\\")).hostname or "the web"
            what = f": {alt}" if alt else ""
            return (f'<a href="latheport-web-picture:{key}" style="background-color: {self.colours["held"]}; '
                    f'color: {self.colours["text"]};">&nbsp;Picture from {html.escape(host)}{what} '
                    f'(click to show)&nbsp;</a>')
        path = self._local(src)
        if path is None or self._image(path) is None:
            return (f'<span style="color: {self.colours["muted"]}; background-color: {self.colours["code_bg"]};">'
                    f'&nbsp;Picture not found: {alt or html.escape(src)}&nbsp;</span>')
        return f'<img src="{html.escape(path.as_uri())}" alt="{alt}" />'

    def _local(self, src: str) -> Path | None:
        src = urllib.parse.unquote(src.split("#")[0].split("?")[0])
        if src.lower().startswith("file:///"):
            src = QUrl(src).toLocalFile()
        if not on_this_computer(src, self.base):
            return None
        p = Path(src)
        if not p.is_absolute():
            if self.base is None:
                return None
            p = self.base / p
        return p

    def _on_this_computer(self, path: Path) -> bool:
        return on_this_computer(path, self.base)

    def _image(self, path: Path) -> QImage | None:
        key = str(path)
        if key not in self._images:
            img = None
            if self._on_this_computer(path) and path.is_file():
                if path.suffix.lower() == ".svg":
                    img = _svg_image(path)
                else:
                    reader = QImageReader(str(path))
                    reader.setAutoTransform(True)
                    got = reader.read()
                    img = got if not got.isNull() else None
            self._images[key] = img
        return self._images[key]

    # -- maths

    def _maths_html(self, block: str) -> str:
        def one(m: re.Match) -> str:
            n = int(m.group(1))
            if n >= len(self._maths):
                return m.group()
            tex, display = self._maths[n]
            return self._math_img(tex, display)
        block = re.sub(r"<p>\s*LPMATH(\d+)X\s*</p>", lambda m: self._display_wrap(one(m)), block)
        return _MATH_TOKEN.sub(one, block)

    def _display_wrap(self, img: str) -> str:
        return f'<p align="center" style="margin-bottom: 16px;">{img}</p>'

    def _display_maths(self, tex: str) -> str:
        return self._display_wrap(self._math_img(tex, True))

    def _math_img(self, tex: str, display: bool) -> str:
        from . import maths
        img = maths.draw(tex, display, QColor(self.colours["text"]), 14 * (1.2 if display else 1.0),
                         self.devicePixelRatioF())
        if img is None:
            return f"<code>{html.escape(tex)}</code>"
        key = f"latheport-math:{len(self._images)}"
        self._images[key] = img
        w = round(img.width() / img.devicePixelRatio())
        h = round(img.height() / img.devicePixelRatio())
        return f'<img src="{key}" width="{w}" height="{h}" style="vertical-align: middle;" />'

    # -- pictures

    def loadResource(self, kind, url):
        name = url.toString()
        if name.startswith("latheport-box:"):
            return _box_image(name.endswith("1"), self.colours, self.devicePixelRatioF())
        if name.startswith("latheport-bullet:"):
            return _bullet_image(int(name[-1]) if name[-1].isdigit() else 0, self.colours, self.devicePixelRatioF())
        if name.startswith("latheport-alert:"):
            kind_ = name.split(":", 1)[1]
            return _alert_icon(kind_, self.colours[f"alert_{kind_}"], self.devicePixelRatioF())
        if name.startswith("latheport-math:"):
            return self._images.get(name)
        if name.startswith("latheport-web:"):
            src = self._web.get(name.split(":", 1)[1])
            return self._web_shown.get(src)
        if name.startswith("data:image/") and ";base64," in name[:64]:
            img = QImage()
            img.loadFromData(QByteArray.fromBase64(name.split(",", 1)[1].encode()))
            return img if not img.isNull() else None
        if url.isLocalFile():
            return self._image(Path(url.toLocalFile()))
        return None  # anything else (the web, a share) is never fetched by the page

    def _fit_pictures(self, doc: QTextDocument, first: int = 0) -> None:
        """Pictures wider than the column are drawn at its width (height in proportion), from text block `first` on."""
        avail = self.page_width or min(980, max(200, self.viewport().width() - 64))
        block = doc.findBlockByNumber(first)
        cur = None
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                fmt = frag.charFormat()
                if fmt.isImageFormat():
                    img_fmt = fmt.toImageFormat()
                    name = img_fmt.name()
                    if name.startswith("file:"):
                        img = self._image(Path(QUrl(name).toLocalFile()))
                        if img is not None:
                            nat_w = img.width() / max(1.0, img.devicePixelRatio())
                            nat_h = img.height() / max(1.0, img.devicePixelRatio())
                            w = min(nat_w, avail)
                            if abs(img_fmt.width() - w) > 0.5:
                                img_fmt.setWidth(w)
                                img_fmt.setHeight(nat_h * w / nat_w)
                                cur = cur or QTextCursor(doc)
                                cur.setPosition(frag.position())
                                cur.setPosition(frag.position() + frag.length(), QTextCursor.KeepAnchor)
                                cur.setCharFormat(img_fmt)
                it += 1
            block = block.next()

    def _ask(self, key: str) -> None:
        url = self._web.get(key)
        if url is None or url in self._web_shown or url in self._fetching:
            return
        self._fetching.add(url)
        fetch = self.fetch

        def run():
            try:
                data = fetch(url)
            except Exception:  # noqa: BLE001 - a picture that can't be fetched stays held back
                data = None
            self._picture_arrived.emit(url, QByteArray(data or b""))
        threading.Thread(target=run, daemon=True).start()

    def _got_picture(self, url: str, data: QByteArray) -> None:
        self._fetching.discard(url)
        img = QImage()
        if data.size() and img.loadFromData(data):
            self._web_shown[url] = img
            self._again(apart=self.verticalScrollBar().value() > 0)

    # -- clicks

    def _clicked(self, url: QUrl) -> None:
        name = url.toString()
        if name.startswith("latheport-task:"):
            line = int(name.split(":", 1)[1])
            self.task_clicked.emit(line, not self._tasks.get(line, False))
            return
        if name.startswith("latheport-web-picture:"):
            self._ask(name.split(":", 1)[1])
            return
        if name.startswith("#"):
            self.scroll_to_id(urllib.parse.unquote(name[1:]))
            return
        scheme = url.scheme().lower()
        if scheme in ("http", "https", "mailto"):
            self.web_link.emit(name)
            return
        if scheme in ("", "file") or len(scheme) == 1:  # a path (C: reads as a one-letter scheme)
            path, _, frag = name.partition("#")
            target = Path(QUrl(path).toLocalFile()) if scheme == "file" else Path(urllib.parse.unquote(path))
            if not target.is_absolute() and self.base is not None:
                target = self.base / target
            self.file_link.emit(str(target), frag)


def _app_ready() -> bool:
    from PySide6.QtGui import QGuiApplication
    return QGuiApplication.instance() is not None


def _fetch_web(url: str, limit: int = 20 << 20) -> bytes | None:
    """A picture from the web, after the reader asked for it: at most `limit` bytes, 10 s."""
    import urllib.request
    if not url.lower().startswith(("http://", "https://")):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": "Latheport"})
    with urllib.request.urlopen(req, timeout=10) as r:  # http(s) only, checked above
        data = r.read(limit + 1)
    return data if len(data) <= limit else None


def _svg_image(path: Path) -> QImage | None:
    try:
        from PySide6.QtSvg import QSvgRenderer
    except ImportError:
        return None
    r = QSvgRenderer(str(path))
    if not r.isValid():
        return None
    size = r.defaultSize()
    if size.isEmpty():
        size = QSize(300, 150)
    size = size.boundedTo(QSize(4000, 4000))
    img = QImage(size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    r.render(p)
    p.end()
    return img


def _box_image(ticked: bool, colours: dict[str, str], dpr: float) -> QImage:
    s = 16
    img = QImage(round(s * dpr), round(s * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    rect = QRectF(1.5, 1.5, s - 3, s - 3)
    if ticked:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(colours["link"]))
        p.drawRoundedRect(rect, 3, 3)
        pen = QPen(QColor(colours["page"]), 1.8)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPolyline([QPointF(4.5, 8.5), QPointF(7, 11), QPointF(11.5, 5)])
    else:
        p.setPen(QPen(QColor(colours["muted"]), 1.2))
        p.setBrush(QColor(colours["page"]))
        p.drawRoundedRect(rect, 3, 3)
    p.end()
    return img


def _bullet_image(depth: int, colours: dict[str, str], dpr: float) -> QImage:
    """A list bullet as wide as a task box: a disc, then a circle, then a square for lists further in."""
    s = 16
    img = QImage(round(s * dpr), round(s * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    ink = QColor(colours["text"])
    if depth == 0:
        p.setPen(Qt.NoPen)
        p.setBrush(ink)
        p.drawEllipse(QPointF(8, 8.5), 2.6, 2.6)
    elif depth == 1:
        p.setPen(QPen(ink, 1.1))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(8, 8.5), 2.4, 2.4)
    else:
        p.setPen(Qt.NoPen)
        p.setBrush(ink)
        p.drawRect(QRectF(5.6, 6.1, 4.8, 4.8))
    p.end()
    return img


def _alert_icon(kind: str, colour: str, dpr: float) -> QImage:
    """The alert's mark, drawn: note (i in a circle), tip (a bulb), important (a speech box with !), warning (!
    in a triangle), caution (! in an octagon)."""
    s = 16
    img = QImage(round(s * dpr), round(s * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(colour), 1.5)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    if kind == "note":
        p.drawEllipse(QRectF(1.5, 1.5, 13, 13))
        p.drawLine(QPointF(8, 7.5), QPointF(8, 11.5))
        p.drawPoint(QPointF(8, 5))
    elif kind == "tip":
        path = QPainterPath()
        path.moveTo(5.5, 10.5)
        path.cubicTo(2, 8, 3, 1.5, 8, 1.5)
        path.cubicTo(13, 1.5, 14, 8, 10.5, 10.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(6, 13), QPointF(10, 13))
        p.drawLine(QPointF(6.5, 15), QPointF(9.5, 15))
    elif kind == "important":
        p.drawRoundedRect(QRectF(1.5, 1.5, 13, 10), 2, 2)
        p.drawLine(QPointF(4, 11.5), QPointF(4, 14.5))
        p.drawLine(QPointF(4, 14.5), QPointF(7, 11.5))
        p.drawLine(QPointF(8, 4), QPointF(8, 7))
        p.drawPoint(QPointF(8, 9))
    elif kind == "warning":
        path = QPainterPath()
        path.moveTo(8, 1.5)
        path.lineTo(15, 14.5)
        path.lineTo(1, 14.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(8, 6), QPointF(8, 9.5))
        p.drawPoint(QPointF(8, 12))
    else:
        path = QPainterPath()
        pts = [(5, 1.5), (11, 1.5), (14.5, 5), (14.5, 11), (11, 14.5), (5, 14.5), (1.5, 11), (1.5, 5)]
        path.moveTo(*pts[0])
        for pt in pts[1:]:
            path.lineTo(*pt)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(8, 4.5), QPointF(8, 8.5))
        p.drawPoint(QPointF(8, 11))
    p.end()
    return img


__all__ = ["MarkdownView", "page_colours", "reader_only", "safe_block", "split_blocks", "take_maths"]
