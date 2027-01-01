"""Subtitles: SRT <-> WebVTT built in; every other pair read by reelport and written by Latheport's own writers
(subwrite); subtitle tracks pulled out of videos via FFmpeg."""

import html
import re
from pathlib import Path

from .. import subwrite
from ..errors import ConversionError
from ..losses import loss
from ..registry import converter, note, option
from ..textfile import decode
from .media import VIDEO_IN, ffmpeg

TEXT_SUBS = {"srt", "vtt"}
STYLED_SUBS = {"ass", "ssa"}
OTHER_SUBS = {"sbv", "sub", "ttml", "smi"}
ALL_SUBS = TEXT_SUBS | STYLED_SUBS | OTHER_SUBS
MICRODVD_FPS = subwrite.MICRODVD_FPS

_TIMING = re.compile(r"(?P<a>[\d:.,]+)\s*-->\s*(?P<b>[\d:.,]+)")
_VTT_TAG = re.compile(r"</?(?:c|v|lang|ruby|rt)(?:[.\s][^>]*)?>|<\d[\d:.]*>")  # keeps <i> <b> <u>
_NOT_TAG = re.compile(r"<(?!/?(?:[ibu]|font(?:\s[^<>]*)?)>)", re.IGNORECASE)  # a "<" that starts none of SRT's tags


def _blocks(text: str) -> list[list[str]]:
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    return [b.split("\n") for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]


def _stamp(t: str, sep: str) -> str:
    """'1:02.5' / '00:01:02,500' -> '00:01:02<sep>500'."""
    parts = t.replace(",", ".").split(":")
    secs = float(parts[-1])
    mins = int(parts[-2]) if len(parts) > 1 else 0
    hours = int(parts[-3]) if len(parts) > 2 else 0
    ms = round(secs * 1000)
    return f"{hours:02}:{mins:02}:{ms // 1000:02}{sep}{ms % 1000:03}"


def _text(src: Path) -> str:
    """The file's text: UTF-8 or UTF-16 as read_text does; a legacy code page (neither) is the one reelport
    guesses from the subtitles, not always Windows-1252."""
    data = src.read_bytes()
    if b"\x00" in data[:4096] or data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return decode(data)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        import reelport
        return data.decode(f"cp{reelport.read_subtitles(data).code_page}", "replace")
    except (reelport.ReelportError, LookupError):
        return decode(data)


def _cues(src: Path) -> list[tuple[str, str, list[str]]]:
    cues = []
    for block in _blocks(_text(src)):
        idx = next((i for i, line in enumerate(block) if "-->" in line), None)
        if idx is None:  # WEBVTT header, NOTE, STYLE, REGION, or junk
            continue
        m = _TIMING.search(block[idx])
        if m:
            cues.append((m["a"], m["b"], block[idx + 1:]))
    if not cues:
        raise ConversionError("No subtitles found in this file")
    return cues


def _vtt_text(line: str) -> str:
    """A line of an SRT cue as WebVTT, which writes '&' and '<' as references. <font> isn't WebVTT:
    players skip the tag and show the text inside, so it stays a tag."""
    return _NOT_TAG.sub("&lt;", line.replace("&", "&amp;"))


_OVERRIDE = re.compile(r"\{\\([^{}]*)\}")


def _vtt_cue(lines: list[str]) -> tuple[str, list[str]]:
    """Translate SRT's ASS-style overrides into settings for the whole cue."""
    position = None

    def strip_override(match: re.Match) -> str:
        nonlocal position
        for code in match[1].split("\\"):
            if re.fullmatch(r"an[1-9]", code) and position is None:
                position = int(code[-1])
            else:
                note("Removed subtitle overrides that could not be represented in WebVTT")
        return ""

    # A line containing only overrides would leave a blank line, ending the cue.
    text = [_vtt_text(clean) for line in lines if (clean := _OVERRIDE.sub(strip_override, line)).strip()]
    if position is None:
        return "", text
    # ASS positions follow the numeric keypad, starting at the bottom left.
    row, column = divmod(position - 1, 3)
    line = ("line:-1", "line:50%,center", "line:0")[row]
    align = (" align:start", "", " align:end")[column]
    return f" {line}{align}", text


def _srt_text(line: str) -> str:
    """A line of a WebVTT cue with its references read; one for a line break can't end the cue."""
    return re.sub(r"[\r\n]+", " ", html.unescape(line))


@converter(inputs=TEXT_SUBS, outputs=TEXT_SUBS)
def srt_vtt(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    out = []
    for n, (a, b, lines) in enumerate(_cues(src), 1):
        if dst_fmt == "vtt":
            settings = ""
            if src_fmt == "srt":
                settings, lines = _vtt_cue(lines)
            out.append(f"{_stamp(a, '.')} --> {_stamp(b, '.')}{settings}\n" + "\n".join(lines))
        else:
            lines = [_VTT_TAG.sub("", line) for line in lines]
            if src_fmt == "vtt":
                lines = [_srt_text(line) for line in lines]
            out.append(f"{n}\n{_stamp(a, ',')} --> {_stamp(b, ',')}\n" + "\n".join(lines))
    head = "WEBVTT\n\n" if dst_fmt == "vtt" else ""
    dst.write_text(head + "\n\n".join(out) + "\n", encoding="utf-8")


def _load(src: Path, fmt: str, keep_script: bool = True) -> subwrite.Doc:
    """The subtitles in src as reelport reads them (any of its formats, whatever the extension says; a legacy
    code page is guessed)."""
    import reelport
    data = src.read_bytes()
    if fmt == "sub" and b"\x00" in data[:16]:
        raise ConversionError("This .sub holds DVD subtitle pictures (VobSub), not text")
    try:
        doc = subwrite.from_reelport(reelport.read_subtitles(data), keep_script)
    except reelport.ReelportError:
        raise ConversionError("No subtitles found in this file") from None
    if not doc.lines:
        raise ConversionError("No subtitles found in this file")
    return doc


def _frame_notes(src: str, dst: str, opts: dict) -> list:
    if "sub" in (src, dst):
        return [loss(f"SUB counts frames: times assume {MICRODVD_FPS} frames a second unless the file says", weight=0)]
    return []


@converter(inputs=ALL_SUBS, outputs=STYLED_SUBS | OTHER_SUBS, notes=_frame_notes)
@converter(inputs=STYLED_SUBS | OTHER_SUBS, outputs=TEXT_SUBS, notes=_frame_notes)
def subs_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    subwrite.save(_load(src, src_fmt, dst_fmt in STYLED_SUBS), dst, dst_fmt)


def _video_subs_notes(src: str, dst: str, opts: dict) -> list:
    if opts.get("subtitles_from") == "speech":
        from .smart import SPEECH_NOTE
        return [SPEECH_NOTE]
    return [loss("Only the first subtitle track is taken", "subtitle_tracks", affects=("subtitle_tracks",))]


@converter(inputs=VIDEO_IN | {"mka"}, outputs=TEXT_SUBS | STYLED_SUBS, engine="ffmpeg", notes=_video_subs_notes,
           options=("subtitles_from", "language"))
def video_subs(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    """The video's first subtitle track, or what's said in it written down."""
    if option("subtitles_from") == "speech":
        from ..smart import need
        from .smart import heard, write_subtitles
        need("speech")
        return write_subtitles(heard(src), dst, dst_fmt)
    try:
        ffmpeg(src, dst, ["-map", "0:s:0"])
    except ConversionError as exc:
        if "no subtitle track" in str(exc) or "matches no streams" in str(exc):
            raise ConversionError("This video has no subtitle track. To write down what's said instead, "
                                  "set Subtitles from to What's said (--subtitles-from speech)") from None
        raise
