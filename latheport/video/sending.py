"""A clip's sound on its way to the sound editor and back.

What goes over is the part the clip shows and up to SPARE seconds on each side (so its ends can still be moved), as a WAV of
its own. What comes back is a new file beside the project; the clip then plays that file, and everything else about it (its
place, speed, levels and keyframes) stays."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Container
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

from ..sound import model
from . import sequence as seq

SPARE = 2.0  # seconds


def rebased(c: seq.Clip, d: int, rate: Fraction) -> seq.Clip:
    """The same clip with its content counted from frame `d` on: every frame shows and sounds as it did."""
    def keys(v: seq.Value) -> seq.Value:
        return tuple(replace(k, at=k.at - d) for k in v) if isinstance(v, tuple) else v
    new = replace(c, skip=c.skip - d, total=max(c.total - d, 0), speed=keys(c.speed), settings=tuple((n, keys(v)) for n, v in c.settings))
    return new if d == 0 else replace(new, start=c.start + c.source_time(c.at - c.skip + d, rate) - new.source_time(new.at - new.skip, rate))


@dataclass(frozen=True)
class Part:
    """What was sent: the clip as it was, the content frame its part begins at, and the part in seconds of the file."""
    clip: seq.Clip
    rate: Fraction
    first: int
    a: float
    b: float

    @property
    def last(self) -> int:
        """One past the last content frame of the part."""
        c, spare = self.clip, round(SPARE * self.rate)
        return c.skip + c.length + (min(c.beyond, spare) if c.total else spare)


def part_of(c: seq.Clip, rate: Fraction, seconds: float) -> Part:
    """The part of a file `seconds` long that goes over with a clip."""
    p = Part(c, rate, max(0, c.skip - round(SPARE * rate)), 0.0, 0.0)
    times = [c.source_time(c.at - c.skip + f, rate) for f in range(p.first, p.last + 1)]  # a speed that changes can turn round
    a, b = max(0.0, min(times)), min(seconds, max(times))
    if b <= a:
        raise seq.CantDo("There is no sound in this clip.")
    return replace(p, a=a, b=b)


def send(c: seq.Clip, rate: Fraction, src: model.Source, out: Path, progress: Callable[[float], None] | None = None) -> Part:
    """Writes the clip's part of its file's sound as a WAV (32-bit float)."""
    p = part_of(c, rate, len(src) / src.rate)
    a, b = math.floor(p.a * src.rate), min(len(src), math.ceil(p.b * src.rate))
    model.save_wav(model.Timeline.of(src.rate, src.channels, model.Timeline(src).slice(a, b)), out, -32, progress)
    return replace(p, a=a / src.rate, b=b / src.rate)


def back(c: seq.Clip, p: Part, path: str, seconds: float, given: Container[str] = ()) -> seq.Clip:
    """The clip (as it is by now) playing the sound that came back, `seconds` long. `given`: the files this part came back as
    before."""
    if c.source == p.clip.source and (c.stream, c.start, c.speed) == (p.clip.stream, p.clip.start, p.clip.speed):
        if c.skip < p.first or c.skip + c.length > p.last:
            raise seq.CantDo("The clip is longer now than what went to the sound editor. Open its sound there again.")
        c = rebased(c, p.first, p.rate)
        c = replace(c, start=c.start - p.a)
    elif c.source not in given:
        raise seq.CantDo("The clip plays another sound by now. Open its sound in the editor again.")
    c = replace(c, total=p.last - p.first)
    if abs(seconds - (p.b - p.a)) * p.rate >= 1 and not isinstance(c.speed, tuple) and c.speed > 0:
        c = replace(c, total=math.floor((seconds - c.start) * float(p.rate) / c.speed + 1e-6))  # it was made shorter or longer
        if c.total <= c.skip:
            raise seq.CantDo("Nothing is left of the part the clip plays.")
        c = replace(c, length=min(c.length, c.total - c.skip))
    return replace(c, source=path, stream=0)


def named(name: str) -> str:
    """The name as one a file can have."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:80] or "Sound"


def new_file(project: Path, name: str) -> Path:
    """A name that isn't taken, in "<project> sounds" beside the project."""
    folder = project.with_name(f"{project.stem} sounds")
    folder.mkdir(exist_ok=True)
    name, n = named(name), 1
    while (out := folder / f"{name} {n}.wav").exists():
        n += 1
    return out
