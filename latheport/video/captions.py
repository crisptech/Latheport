"""Captions: lines with a time, as title clips on a track of their own. They come from any subtitle file Latheport reads, or
from what is said, and go out as a subtitle file again. A caption is a title like any other (clip data `caption` tells them
apart), so its look, place and time are edited like a title's."""

from __future__ import annotations

import copy
import math
import re
import textwrap
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from . import sequence as seq
from . import titles

TRACK = "Captions"
FORMATS = {"srt": "SubRip", "vtt": "WebVTT", "ass": "Advanced SubStation", "ttml": "Timed Text", "sbv": "YouTube", "smi": "SAMI"}
LINES = 2
LONGEST = 6.0  # seconds one caption of speech is on show
SHORTEST = 0.8


@dataclass(frozen=True)
class Line:
    start: float  # seconds
    end: float
    text: str


def read(path: str | Path) -> list[Line]:
    """The lines of a subtitle file. ConversionError, in words, when there are none."""
    from ..converters import subtitles
    path = Path(path)
    doc = subtitles._load(path, path.suffix.lower().lstrip("."))
    out = [Line(x.start / 1000, x.end / 1000, "".join(t for t, _ in x.runs).strip()) for x in doc.lines]
    return sorted((x for x in out if x.text and x.end > x.start), key=lambda x: (x.start, x.end))


def write(path: str | Path, lines: Iterable[Line]) -> None:
    from .. import subwrite
    path = Path(path)
    fmt = path.suffix.lower().lstrip(".")
    doc = subwrite.Doc([subwrite.Line(round(x.start * 1000), round(x.end * 1000), [(x.text, 0)]) for x in lines])
    subwrite.save(doc, path, fmt)


def wide(s: seq.Sequence, t: dict, text: str) -> int:
    """About how many letters of this text fit next to each other in its size and font, with an edge left free."""
    from ..photo import drawn
    flat = " ".join(text.split())
    long = drawn.text_path({**drawn.TEXT, **t, "text": flat, "width": 0.0}).boundingRect().width()
    return max(8, int(0.84 * s.width / s.height * titles.HIGH * len(flat) / max(long, 1.0)))


def broken(text: str, most: int) -> str:
    """The text in rows of at most `most` letters, as even as they get; rows that fit stay as they are."""
    rows = [r.strip() for r in text.splitlines() if r.strip()]
    if all(len(r) <= most for r in rows):
        return "\n".join(rows)
    whole = " ".join(rows)
    n = len(textwrap.wrap(whole, most))
    for width in range(max(1, len(whole) // n), most + 1):
        got = textwrap.wrap(whole, width)
        if len(got) <= n:
            return "\n".join(got)
    return "\n".join(textwrap.wrap(whole, most))


def note(text: str, s: seq.Sequence, look: list | None = None) -> str:
    """The title of a caption: the text in the look's, its last row where the look's only row is."""
    items = copy.deepcopy(look or titles.LOOKS["Caption"])
    t = next(i["text"] for i in items if "text" in i)
    old = str(t.get("text", "")).count("\n")
    t["text"] = broken(text, wide(s, t, text))
    x, y = t["at"]
    t["at"] = [x, y - (t["text"].count("\n") - old) * row(t)]
    return titles.to_note(items)


def row(t: dict) -> float:
    """How far a text's rows are from each other."""
    from ..photo import drawn
    two, one = (drawn.text_path({**drawn.TEXT, **t, "text": x, "at": [0.0, 0.0]}).boundingRect().bottom() for x in ("H\nH", "H"))
    return two - one


def text_of(c: seq.Clip) -> str:
    return "\n".join(str(i["text"].get("text", "")) for i in titles.from_note(str(c.get("title") or "")) if "text" in i)


def placed(s: seq.Sequence, lines: Iterable[Line], at: int = 0, look: list | None = None) -> tuple[seq.Sequence, int, int]:
    """The lines as title clips on a new video track over everything, the file's zero at frame `at`: (the sequence, the
    track's id, how many there are). Lines that overlap are shown one after the other."""
    clips: list[seq.Clip] = []
    for x in lines:
        a, b = at + round(x.start * s.rate), at + round(x.end * s.rate)
        if clips and a < clips[-1].end:
            before = clips[-1]
            if a - before.at >= 1:
                clips[-1] = replace(before, length=a - before.at, total=0)
            else:
                a = before.end
        a = max(a, 0)
        if b <= a:
            continue
        clips.append(seq.Clip(a, b - a, seq.TITLE, name=x.text.splitlines()[0][:60]).with_data(title=note(x.text, s, look), caption=True))
    if not clips:
        raise seq.CantDo("There are no captions in it.")
    names = {t.name for t in s.tracks}
    name = next(n for n in (TRACK, *(f"{TRACK} {k}" for k in range(2, 999))) if n not in names)
    s = seq.add_track(s, seq.VIDEO)
    new = max((t for t in s.tracks if t.kind == seq.VIDEO), key=lambda t: t.id)
    s = replace(s, tracks=tuple(replace(t, name=name) if t.id == new.id else t for t in s.tracks))
    return seq.put(s, new.id, clips), new.id, len(clips)


def lines(s: seq.Sequence) -> list[Line]:
    """Every caption of the sequence that is on show, in order."""
    out = [Line(s.seconds(c.at), s.seconds(c.end), text_of(c)) for t in s.tracks if t.kind == seq.VIDEO and not t.hidden
           for c in t.clips if c.get("caption") and not c.off]
    return sorted((x for x in out if x.text), key=lambda x: (x.start, x.end))


# ---------------------------------------------------------------- from speech

_END = re.compile(r"(?<=[.!?…。！？])\s+|(?<=[,;:、，])\s+")


def short(said: Iterable[Line], most: int = 42) -> list[Line]:
    """Sentences as captions: at most two rows of `most` letters and LONGEST seconds each, parted where the sentence has a
    stop if it has one; the time goes by the letters."""
    out = []
    for x in said:
        text = " ".join(x.text.split())
        if not text:
            continue
        n = max(math.ceil(len(text) / (most * LINES)), math.ceil((x.end - x.start) / LONGEST), 1)
        parts = _parted(text, n, most * LINES)
        at, total = x.start, sum(len(p) for p in parts)
        for p in parts:
            end = at + (x.end - x.start) * len(p) / total
            out.append(Line(at, end, p))
            at = end
    for k, x in enumerate(out):  # long enough to be read, where there is room
        room = out[k + 1].start if k + 1 < len(out) else math.inf
        if x.end - x.start < SHORTEST:
            out[k] = replace(x, end=max(x.end, min(x.start + SHORTEST, room)))
    return out


def _parted(text: str, n: int, most: int) -> list[str]:
    """The text in about n parts, none over `most` letters."""
    if n <= 1 and len(text) <= most:
        return [text]
    middle = len(text) * (n // 2) / n if n > 1 else len(text) / 2
    stops = [m.start() for m in _END.finditer(text)]
    gaps = [m.start() for m in re.finditer(r"\s+", text)]
    ends = [k for k in stops if text[k - 1] not in ",;:、，"]
    near = [k for k in ends if abs(k - middle) < len(text) * 0.25] or [k for k in stops if abs(k - middle) < len(text) * 0.2] or gaps or [round(middle)]
    k = min(near, key=lambda k: abs(k - middle))
    if not 0 < k < len(text):
        return [text]
    left = max(1, n // 2)
    return _parted(text[:k].strip(), left, most) + _parted(text[k:].strip(), max(1, n - left), most)


def heard(samples: np.ndarray, language: str | None = None, progress=None) -> list[Line]:
    """What is said in 16 kHz mono samples, by the smart tool for speech."""
    from ..smart import speech
    _, said = speech.transcribe(np.asarray(samples, np.float32), language, progress)
    return [Line(x.start, x.end, x.text) for x in said]
