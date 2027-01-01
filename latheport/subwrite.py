"""Subtitles in memory and written out: SRT, WebVTT, ASS, SSA, MicroDVD, TTML, SAMI and SBV.

Reading is reelport's (reelport.read_subtitles); `from_reelport` turns what it read into a Doc. A Line keeps its
text as runs (text, flags) with italic, bold and underline, so the three carry from any format to any other; ASS
and SSA sources also keep their override text and event fields, and the Doc their info and styles, so ASS to ASS
or SSA loses nothing. No third-party imports."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path

ITALIC, BOLD, UNDERLINE = 1, 2, 4
_ORDER = (ITALIC, BOLD, UNDERLINE)
MICRODVD_FPS = 23.976  # .sub counts frames; files that don't say their frame rate are usually film
FORMATS = ("srt", "vtt", "ass", "ssa", "sub", "ttml", "smi", "sbv")

_EVENT = (0, "Default", "", 0, 0, 0, "")  # layer, style, name, margin_l, margin_r, margin_v, effect


@dataclass(slots=True)
class Line:
    start: int  # ms
    end: int
    runs: list  # [(text, flags)], "\n" between lines
    raw: str | None = None  # ASS/SSA sources: the text as written, override tags and all
    fields: tuple = _EVENT  # ASS/SSA sources: layer, style, name, margin_l, margin_r, margin_v, effect
    settings: str = ""  # WebVTT sources: cue settings

    @property
    def text(self) -> str:
        runs = self.runs
        return runs[0][0] if len(runs) == 1 else "".join(t for t, _ in runs)


@dataclass
class Doc:
    lines: list = field(default_factory=list)
    fps: float | None = None  # a frame-counted source's rate
    src: str = ""  # reelport's name for the source format: "Srt", "Ass", ...
    info: list | None = None  # ASS/SSA sources: [(key, value)]
    styles: list | None = None  # ASS/SSA sources: reelport's style dicts

    def __iter__(self):
        return iter(self.lines)

    def __len__(self) -> int:
        return len(self.lines)

    def style(self, **fields) -> dict:
        """The Default style (made when there is none) with `fields` set; a dict as reelport's styles are."""
        if self.styles is None:
            self.styles = [default_style()]
        st = next((s for s in self.styles if s["name"] == "Default"), self.styles[0])
        st.update(fields)
        return st

    def set_info(self, key: str, value) -> None:
        if self.info is None:
            self.info = default_info()
        self.info = [(k, v) for k, v in self.info if k != key] + [(key, str(value))]


def default_style(**fields) -> dict:
    st = {"name": "Default", "font": "Arial", "size": 20, "primary": 0x00FFFFFF, "secondary": 0x000000FF,
          "outline_colour": 0, "back": 0, "bold": 0, "italic": False, "underline": False, "strike": False,
          "scale_x": 100, "scale_y": 100, "spacing": 0, "angle": 0, "border_style": 1, "outline": 2, "shadow": 2,
          "alignment": 2, "margin_l": 10, "margin_r": 10, "margin_v": 10, "encoding": 1}
    st.update(fields)
    return st


def default_info() -> list:
    return [("ScriptType", "v4.00+"), ("WrapStyle", "0"), ("ScaledBorderAndShadow", "yes"), ("YCbCr Matrix", "None")]


def bgr(r: int, g: int, b: int, a: int = 0) -> int:
    """An ASS colour (0xAABBGGRR; alpha 0 is opaque) from red, green, blue."""
    return (a << 24) | (b << 16) | (g << 8) | r


def from_cues(cues) -> Doc:
    """A Doc from (start_s, end_s, text) with "\\n" between lines, as speech recognition gives them."""
    return Doc([Line(round(a * 1000), round(b * 1000), [(t, 0)] if t else []) for a, b, t in cues])


# ---- reading what reelport read

_HTML_TAG = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9]*)([^>]*)>|<\d[\d:.]*>")
_HTML_BITS = {"i": ITALIC, "em": ITALIC, "b": BOLD, "strong": BOLD, "u": UNDERLINE}
_TTML_ATTRS = ((re.compile(r"fontStyle\s*=\s*[\"'](?:italic|oblique)"), ITALIC),
               (re.compile(r"fontWeight\s*=\s*[\"']bold"), BOLD),
               (re.compile(r"textDecoration\s*=\s*[\"'][^\"']*underline"), UNDERLINE))


def _html_runs(raw: str, text: str, base: int) -> list | None:
    out, flags, stack, pos = [], 0, [], 0

    def emit(s: str) -> None:
        if s:
            out.append((s, flags))

    for m in _HTML_TAG.finditer(raw):
        emit(html.unescape(raw[pos:m.start()]))
        pos = m.end()
        name = (m.group(2) or "").lower()
        if not name:  # a WebVTT timestamp tag
            continue
        if name == "br":
            emit("\n")
        elif m.group(1):
            for i in range(len(stack) - 1, -1, -1):
                if stack[i][0] == name:
                    flags = stack[i][1]
                    del stack[i:]
                    break
        elif not m.group(0).endswith("/>"):
            stack.append((name, flags))
            flags |= _HTML_BITS.get(name, 0)
            if name == "span":
                for rx, bit in _TTML_ATTRS:
                    if rx.search(m.group(3)):
                        flags |= bit
    emit(html.unescape(raw[pos:]))
    return out if "".join(t for t, _ in out) == text else None


_ASS_PIECE = re.compile(r"\{[^}]*\}|\\[Nnh]")
_ASS_TFN = re.compile(r"\\t\([^)]*\)")
_ASS_TAG = re.compile(r"\\(?:([ibu])(-?\d+)?(?![A-Za-z])|(r)[^\\}]*|p(\d+))")


def _ass_runs(raw: str, text: str, base: int) -> list | None:
    out, flags, drawing, pos = [], base, False, 0

    def emit(s: str) -> None:
        if s and not drawing:
            out.append((s, flags))

    for m in _ASS_PIECE.finditer(raw):
        emit(raw[pos:m.start()])
        pos = m.end()
        piece = m.group(0)
        if piece[0] == "\\":
            emit({"N": "\n", "n": "\n", "h": " "}[piece[1]])
            continue
        for t in _ASS_TAG.finditer(_ASS_TFN.sub("", piece)):
            if t.group(3):
                flags = base
            elif t.group(4) is not None:
                drawing = int(t.group(4)) > 0
            else:
                bit = {"i": ITALIC, "b": BOLD, "u": UNDERLINE}[t.group(1)]
                val = t.group(2)
                on = val is None or val == "1" or (bit == BOLD and val.isdigit() and int(val) >= 600)
                flags = flags | bit if on else flags & ~bit
    emit(raw[pos:])
    return out if "".join(t for t, _ in out) == text else None


_DVD_CODE = re.compile(r"\{([A-Za-z]):([^}]*)\}")


def _dvd_runs(raw: str, text: str, base: int) -> list | None:
    out = []
    for n, line in enumerate(raw.split("|")):
        flags, pos = 0, 0
        while m := _DVD_CODE.match(line, pos):
            if m.group(1) in "yY":
                flags |= (ITALIC if "i" in m.group(2) else 0) | (BOLD if "b" in m.group(2) else 0) \
                    | (UNDERLINE if "u" in m.group(2) else 0)
            pos = m.end()
        line = line[pos:]
        if line.startswith("/"):  # MicroDVD and MPL2 mark an italic line with a slash
            flags |= ITALIC
            line = line[1:]
        if n:
            out.append(("\n", 0))
        if line:
            out.append((line, flags))
    return out if "".join(t for t, _ in out) == text else None


_PARSERS = {"Srt": _html_runs, "WebVtt": _html_runs, "Sami": _html_runs, "Ttml": _html_runs, "Ass": _ass_runs,
            "Ssa": _ass_runs, "MicroDvd": _dvd_runs, "Mpl2": _dvd_runs}


def from_reelport(subs, keep_script: bool = True) -> Doc:
    """A Doc from reelport.read_subtitles' result. An ASS or SSA source's own event fields and override text are
    kept only with `keep_script` (set it False when the Doc will not be written as ASS or SSA: it takes less). The
    cues and events are taken out of `subs` as they are turned into lines, so a long file isn't held twice."""
    fmt = subs.format
    parse = _PARSERS.get(fmt)
    script = subs.script
    ass = fmt in ("Ass", "Ssa") and script is not None
    styles = {s["name"]: s for s in script["styles"]} if ass else {}
    events = script["events"] if ass else []
    events.reverse()
    subs.cues.reverse()
    lines = []
    while subs.cues:
        c = subs.cues.pop()
        text, raw = c.text, c.raw
        base = 0
        fields = _EVENT
        if ass:
            event = events.pop() if events else _EVENT
            if keep_script:
                fields = tuple(event)
            st = styles.get(event[1])  # the line's own style, kept or not
            if st:
                base = (ITALIC if st["italic"] else 0) | (BOLD if st["bold"] else 0) | (UNDERLINE if st["underline"] else 0)
        runs = None
        if parse is not None and (raw != text or base):
            runs = parse(raw, text, base)
        if runs is None:
            runs = [(text, base)] if text else []
        lines.append(Line(round(c.start_ms), round(c.end_ms), runs, raw if ass and keep_script else None, fields,
                          c.settings if fmt == "WebVtt" else ""))
    fps = subs.fps if fmt == "MicroDvd" else None
    return Doc(lines, fps, fmt, [tuple(kv) for kv in script["info"]] if ass and keep_script else None,
               [dict(s) for s in script["styles"]] if ass and keep_script else None)


# ---- writing

_HTML_TAGS = {ITALIC: ("<i>", "</i>"), BOLD: ("<b>", "</b>"), UNDERLINE: ("<u>", "</u>")}
_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_SRT_TAGLIKE = re.compile(r"<(?=[A-Za-z/!])")
_SRT_ENTITY = re.compile(r"&(?=#?\w+;)")
_BLANK_LINE = re.compile(r"(?:^|\n)[ \t]*(?:\n|$)")


def _esc_srt(s: str) -> str:
    """SubRip has no escapes; a "<" that would start a tag, or an "&" that would start an entity, is written as
    the entity so readers don't take the text for markup."""
    return _SRT_TAGLIKE.sub("&lt;", _SRT_ENTITY.sub("&amp;", s)) if ("<" in s or "&" in s) else s


def _esc_vtt(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _esc_xml(s: str) -> str:
    return _XML_BAD.sub("", s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _squeezed(runs: list) -> list:
    """runs without blank lines (they would end a cue in SubRip, WebVTT, SBV and break MicroDVD's lines)."""
    if not _BLANK_LINE.search(runs[0][0] if len(runs) == 1 else "".join(t for t, _ in runs)):
        return runs
    lines, cur = [], []
    for text, flags in runs:
        for i, part in enumerate(text.split("\n")):
            if i:
                lines.append(cur)
                cur = []
            if part:
                cur.append((part, flags))
    lines.append(cur)
    out = []
    for line in lines:
        if "".join(t for t, _ in line).strip():
            if out:
                out.append(("\n", out[-1][1] & line[0][1]))
            out.extend(line)
    return out


def _tagged(runs: list, esc, nl: str = "\n") -> str:
    """runs as text with <i> <b> <u> around what is italic, bold or underlined, properly nested."""
    if len(runs) == 1 and not runs[0][1]:
        return esc(runs[0][0]).replace("\n", nl)
    out, stack = [], []
    for text, flags in runs:
        want = [b for b in _ORDER if flags & b]
        k = 0
        while k < len(stack) and stack[k] in want:
            k += 1
        for b in reversed(stack[k:]):
            out.append(_HTML_TAGS[b][1])
        del stack[k:]
        for b in want:
            if b not in stack:
                out.append(_HTML_TAGS[b][0])
                stack.append(b)
        out.append(esc(text).replace("\n", nl))
    for b in reversed(stack):
        out.append(_HTML_TAGS[b][1])
    return "".join(out)


def _hms(ms: int, sep: str) -> str:
    s, ms = divmod(max(0, ms), 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02}:{m:02}:{s:02}{sep}{ms:03}"


def _ass_time(ms: int) -> str:
    cs = (max(0, ms) + 5) // 10  # centiseconds, half up
    s, cs = divmod(cs, 100)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}.{cs:02}"


def _shown(doc: Doc, esc, sort: bool = True):
    """(line, its body) for every line that has text, by start time; blank lines inside a cue are dropped (they
    would end the cue in SRT, WebVTT and SBV)."""
    lines = doc.lines
    if sort and any(lines[i].start > lines[i + 1].start for i in range(len(lines) - 1)):
        lines = sorted(lines, key=lambda ln: ln.start)
    for ln in lines:
        if not ln.runs:
            continue
        body = _tagged(_squeezed(ln.runs), esc)
        if body.strip():
            yield ln, body


def _srt(doc: Doc) -> str:
    return "\n".join(f"{n}\n{_hms(ln.start, ',')} --> {_hms(ln.end, ',')}\n{body}\n"
                     for n, (ln, body) in enumerate(_shown(doc, _esc_srt), 1))


_VTT_SETTING = re.compile(r"(?:line|position|size|align|vertical):\S+")


def _vtt(doc: Doc) -> str:
    out = ["WEBVTT\n"]
    for ln, body in _shown(doc, _esc_vtt):
        settings = " " + " ".join(_VTT_SETTING.findall(ln.settings)) if ln.settings else ""
        out.append(f"{_hms(ln.start, '.')} --> {_hms(ln.end, '.')}{settings.rstrip()}\n{body}\n")
    return "\n".join(out)


def _sbv(doc: Doc) -> str:
    def stamp(ms: int) -> str:
        return f"{ms // 3600000}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02}.{ms % 1000:03}"
    plain = Doc([Line(ln.start, ln.end, [(ln.text, 0)]) for ln in doc.lines])
    blocks = [f"{stamp(ln.start)},{stamp(ln.end)}\n{body}" for ln, body in _shown(plain, lambda s: s)]
    return "\n\n".join(blocks) + "\n"


def _smi(doc: Doc) -> str:
    """Microsoft SAMI (.smi): each line shown at its <SYNC Start>, cleared by an empty one at its end."""
    out = ["<SAMI>", "<HEAD>", "<TITLE></TITLE>", '<STYLE TYPE="text/css"><!--',
           "P { margin-left: 8pt; margin-right: 8pt; text-align: center; font-family: sans-serif; }",
           ".ENCC { Name: English; lang: en-US; }", "--></STYLE>", "</HEAD>", "<BODY>"]
    events = [(ln, body) for ln, body in _shown(doc, html.escape)]
    for i, (e, body) in enumerate(events):
        out.append(f"<SYNC Start={e.start}><P Class=ENCC>" + body.replace("\n", "<br>"))
        if i + 1 == len(events) or events[i + 1][0].start > e.end:
            out.append(f"<SYNC Start={e.end}><P Class=ENCC>&nbsp;")
    out += ["</BODY>", "</SAMI>"]
    return "\n".join(out) + "\n"


def _ttml(doc: Doc) -> str:
    def span(text: str, flags: int) -> str:
        text = _esc_xml(text).replace("\n", "<br/>")
        if not flags:
            return text
        attrs = ((' tts:fontStyle="italic"' if flags & ITALIC else "") + (' tts:fontWeight="bold"' if flags & BOLD else "")
                 + (' tts:textDecoration="underline"' if flags & UNDERLINE else ""))
        return f"<span{attrs}>{text}</span>"

    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<tt xml:lang="en" xmlns="http://www.w3.org/ns/ttml" xmlns:tts="http://www.w3.org/ns/ttml#styling">',
           "<body>", "<div>"]
    lines = sorted(doc.lines, key=lambda ln: ln.start)
    for ln in lines:
        if ln.text.strip():
            out.append(f'<p begin="{_hms(ln.start, ".")}" end="{_hms(ln.end, ".")}">'
                       + "".join(span(t, f) for t, f in _squeezed(ln.runs)) + "</p>")
    out += ["</div>", "</body>", "</tt>"]
    return "\n".join(out) + "\n"


def _num(v) -> str:
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else f"{v:g}"
    return str(int(v)) if isinstance(v, bool) else str(v)


def _frame_rate(fps: float) -> float:
    """The rate frames are counted at: 23.976, 29.97 and 59.94 mean the NTSC 24000/1001, 30000/1001 and 60000/1001
    that readers (reelport's) divide by."""
    return next((n / 1001 for n in (24000, 30000, 60000) if abs(fps - n / 1001) < 0.002), fps)


def _dvd(doc: Doc) -> str:
    fps = doc.fps or MICRODVD_FPS
    out = [f"{{1}}{{1}}{fps:g}"]
    fps = _frame_rate(fps)
    for ln in sorted(doc.lines, key=lambda ln: ln.start):
        if not ln.text.strip():
            continue
        first = round(ln.start * fps / 1000)
        last = max(first + 1, round(ln.end * fps / 1000)) if ln.end > ln.start else first
        rows, cur, flags = [], [], []
        for text, f in _squeezed(ln.runs):  # a style covers a whole line in MicroDVD: only a line styled throughout gets one
            parts = text.split("\n")
            for j, p in enumerate(parts):
                if j:
                    rows.append((cur, flags))
                    cur, flags = [], []
                if p:
                    cur.append(p)
                    flags.append((p, f))
        rows.append((cur, flags))
        body = []
        for _, parts in rows:
            if not parts:
                continue
            common = parts[0][1]
            for _, f in parts:
                common &= f
            code = "".join(f"{{y:{c}}}" for bit, c in ((ITALIC, "i"), (BOLD, "b"), (UNDERLINE, "u")) if common & bit)
            body.append(code + "".join(p for p, _ in parts))
        out.append(f"{{{first}}}{{{last}}}" + "|".join(body))
    return "\n".join(out) + "\n"


_STYLE_ASS = ("name", "font", "size", "primary", "secondary", "outline_colour", "back", "bold", "italic", "underline",
              "strike", "scale_x", "scale_y", "spacing", "angle", "border_style", "outline", "shadow", "alignment",
              "margin_l", "margin_r", "margin_v", "encoding")
_ASS_FORMAT = ("Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
               "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
               "MarginL, MarginR, MarginV, Encoding")
_SSA_FORMAT = ("Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, TertiaryColour, BackColour, Bold, Italic, "
               "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, AlphaLevel, Encoding")
_ASS_ESC = str.maketrans({"\n": "\\N", "\xa0": "\\h", "{": "\uff5b", "}": "\uff5d"})  # ASS has no escape for braces


def _sign(v) -> str:
    return "-1" if v else "0"


def _bgr_decimal(v: int) -> str:
    return str(v & 0xFFFFFF)  # SSA's colours: decimal BGR


def _ass_style(st: dict) -> str:
    f = {k: st.get(k, v) for k, v in default_style().items()}
    return "Style: " + ",".join([
        str(f["name"]), str(f["font"]), _num(f["size"]), f"&H{f['primary'] & 0xFFFFFFFF:08X}",
        f"&H{f['secondary'] & 0xFFFFFFFF:08X}", f"&H{f['outline_colour'] & 0xFFFFFFFF:08X}",
        f"&H{f['back'] & 0xFFFFFFFF:08X}", _sign(f["bold"]), _sign(f["italic"]), _sign(f["underline"]), _sign(f["strike"]),
        _num(f["scale_x"]), _num(f["scale_y"]), _num(f["spacing"]), _num(f["angle"]), _num(f["border_style"]),
        _num(f["outline"]), _num(f["shadow"]), _num(f["alignment"]), _num(f["margin_l"]), _num(f["margin_r"]),
        _num(f["margin_v"]), _num(f["encoding"])])


_SSA_ALIGN = {1: 1, 2: 2, 3: 3, 4: 9, 5: 10, 6: 11, 7: 5, 8: 6, 9: 7}  # numpad -> SSA's (4 top, 8 middle)


def _ssa_style(st: dict) -> str:
    f = {k: st.get(k, v) for k, v in default_style().items()}
    return "Style: " + ",".join([
        str(f["name"]), str(f["font"]), _num(f["size"]), _bgr_decimal(f["primary"]), _bgr_decimal(f["secondary"]),
        _bgr_decimal(f["outline_colour"]), _bgr_decimal(f["back"]), _sign(f["bold"]), _sign(f["italic"]), _num(f["border_style"]),
        _num(f["outline"]), _num(f["shadow"]), str(_SSA_ALIGN.get(int(f["alignment"]), 2)), _num(f["margin_l"]),
        _num(f["margin_r"]), _num(f["margin_v"]), "0", _num(f["encoding"])])


def _ass_body(runs: list) -> str:
    out, cur = [], 0
    for text, flags in runs:
        if flags != cur:
            tags = "".join(f"\\{c}{1 if flags & bit else 0}" for bit, c in ((ITALIC, "i"), (BOLD, "b"), (UNDERLINE, "u"))
                           if (flags ^ cur) & bit)
            out.append("{" + tags + "}")
            cur = flags
        out.append(text.translate(_ASS_ESC))
    return "".join(out)


def _ass(doc: Doc, ssa: bool = False) -> str:
    own = doc.src in ("Ass", "Ssa") and doc.styles is not None
    info = [(k, v) for k, v in (doc.info if doc.info is not None else default_info()) if k != "ScriptType"]
    info.insert(0, ("ScriptType", "v4.00" if ssa else "v4.00+"))
    styles = doc.styles or [default_style()]
    out = ["[Script Info]", "; Script written by Latheport", *(f"{k}: {v}" for k, v in info), "",
           "[V4 Styles]" if ssa else "[V4+ Styles]", "Format: " + (_SSA_FORMAT if ssa else _ASS_FORMAT),
           *((_ssa_style if ssa else _ass_style)(s) for s in styles), "", "[Events]",
           "Format: " + ("Marked, " if ssa else "Layer, ") + "Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    first = "Marked=0" if ssa else None
    for ln in doc.lines:
        layer, style, name, ml, mr, mv, effect = ln.fields if own else _EVENT
        body = ln.raw if own and ln.raw is not None else _ass_body(ln.runs)
        out.append(f"Dialogue: {first or layer},{_ass_time(ln.start)},{_ass_time(ln.end)},{style},{name},{ml},{mr},{mv},"
                   f"{effect},{body}")
    return "\n".join(out) + "\n"


def write(doc: Doc, fmt: str) -> str:
    """The Doc as the text of a `fmt` file: srt vtt ass ssa sub ttml smi sbv."""
    if fmt == "srt":
        return _srt(doc)
    if fmt == "vtt":
        return _vtt(doc)
    if fmt in ("ass", "ssa"):
        return _ass(doc, fmt == "ssa")
    if fmt == "sub":
        return _dvd(doc)
    if fmt == "ttml":
        return _ttml(doc)
    if fmt == "smi":
        return _smi(doc)
    if fmt == "sbv":
        return _sbv(doc)
    raise ValueError(f"no subtitle writer for {fmt}")


def save(doc: Doc, dst: Path, fmt: str) -> None:
    Path(dst).write_bytes(write(doc, fmt).encode("utf-8"))
