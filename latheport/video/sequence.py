"""The video editor's model: a project of sequences, each of video and sound tracks with clips on them.

- A `Project` is one frozen value. An edit makes a new one, so Undo keeps the old ones and playback looks at the newest
  without locks. Files are never written.
- Times on a sequence are whole frames at its rate (a Fraction), so nothing drifts and every cut is exact to the frame.
- A `Clip` shows `length` frames from `at` on. It looks into its source through `skip`, the frames of content before its
  first one: trimming the front, slipping and cutting only move that window, and keyframes, which are counted in content
  frames, stay on what they were set on.
- Every setting (place, size, opacity, colour, level ...) is a `Setting` in SETTINGS and a value on the clip: a number, or
  `Key`s with the way each goes on to the next.
- Clips on a track never overlap. A `Join` is the transition over the cut after a clip: it runs `before` frames before the
  cut and `after` frames after it, from content the clips hide there (or their first and last picture, held).
"""

from __future__ import annotations

import bisect
import itertools
import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from fractions import Fraction
from functools import lru_cache
from typing import Any

_ids = itertools.count(1)


def new_id() -> int:
    return next(_ids)


def ids_after(n: int) -> None:
    """New ids are above `n` from now on (a project that was read brings its own)."""
    global _ids
    _ids = itertools.count(max(n + 1, next(_ids)))


# ---- values that change over time

LINEAR, HOLD = "linear", "hold"
EASES: dict[str, tuple[float, float, float, float]] = {
    "ease": (0.42, 0.0, 0.58, 1.0), "ease-in": (0.42, 0.0, 1.0, 1.0), "ease-out": (0.0, 0.0, 0.58, 1.0)}


@dataclass(frozen=True, slots=True)
class Key:
    at: int  # content frames
    value: float
    how: str | tuple[float, float, float, float] = LINEAR  # to the next key: LINEAR, HOLD, a name in EASES or a Bezier's handles


Value = float | tuple[Key, ...]


def _bezier(h: tuple[float, float, float, float], x: float) -> float:
    """The height of the curve from (0, 0) to (1, 1) with handles (x1, y1) and (x2, y2) where it is `x` along."""
    x1, y1, x2, y2 = h
    lo, hi, t = 0.0, 1.0, x
    for _ in range(40):
        got = 3 * (1 - t) ** 2 * t * x1 + 3 * (1 - t) * t * t * x2 + t ** 3
        if abs(got - x) < 1e-9:
            break
        lo, hi = (t, hi) if got < x else (lo, t)
        t = (lo + hi) / 2
    return 3 * (1 - t) ** 2 * t * y1 + 3 * (1 - t) * t * t * y2 + t ** 3


def value_at(v: Value, frame: float) -> float:
    if not isinstance(v, tuple):
        return v
    i = bisect.bisect_right(v, frame, key=lambda k: k.at)
    if i == 0:
        return v[0].value
    a = v[i - 1]
    if i == len(v) or a.how == HOLD:
        return a.value
    b = v[i]
    k = (frame - a.at) / (b.at - a.at)
    if a.how != LINEAR:
        k = _bezier(EASES[a.how] if isinstance(a.how, str) else a.how, k)
    return a.value + (b.value - a.value) * k


def with_key(v: Value, frame: int, value: float, how: str | tuple = LINEAR) -> tuple[Key, ...]:
    """`v` with a key at `frame` (in place of one there, whose way on it keeps)."""
    keys = v if isinstance(v, tuple) else ()
    was = next((k for k in keys if k.at == frame), None)
    return tuple(sorted([k for k in keys if k.at != frame] + [Key(frame, value, was.how if was else how)], key=lambda k: k.at))


def without_key(v: Value, frame: int) -> Value:
    if not isinstance(v, tuple):
        return v
    left = tuple(k for k in v if k.at != frame)
    return left or value_at(v, frame)


@dataclass(frozen=True, slots=True)
class Setting:
    text: str
    group: str
    default: float
    low: float
    high: float
    unit: str = ""


SETTINGS: dict[str, Setting] = {
    "x": Setting("Across", "Place", 0.0, -20000, 20000, "px"),
    "y": Setting("Down", "Place", 0.0, -20000, 20000, "px"),
    "scale": Setting("Size", "Place", 100.0, 0, 2000, "%"),
    "stretch": Setting("Width", "Place", 100.0, 1, 1000, "%"),
    "turn": Setting("Turn", "Place", 0.0, -36000, 36000, "°"),
    "anchor_x": Setting("Pivot across", "Place", 50.0, -200, 300, "%"),
    "anchor_y": Setting("Pivot down", "Place", 50.0, -200, 300, "%"),
    "opacity": Setting("Opacity", "Place", 100.0, 0, 100, "%"),
    "left": Setting("Cut off left", "Crop", 0.0, 0, 100, "%"),
    "top": Setting("Cut off top", "Crop", 0.0, 0, 100, "%"),
    "right": Setting("Cut off right", "Crop", 0.0, 0, 100, "%"),
    "bottom": Setting("Cut off bottom", "Crop", 0.0, 0, 100, "%"),
    "soft": Setting("Soft edge", "Crop", 0.0, 0, 1000, "px"),
    "exposure": Setting("Exposure", "Colour", 0.0, -5, 5, "stops"),
    "contrast": Setting("Contrast", "Colour", 0.0, -100, 100),
    "highlights": Setting("Highlights", "Colour", 0.0, -100, 100),
    "shadows": Setting("Shadows", "Colour", 0.0, -100, 100),
    "warmth": Setting("Warmth", "Colour", 0.0, -100, 100),
    "tint": Setting("Tint", "Colour", 0.0, -100, 100),
    "saturation": Setting("Saturation", "Colour", 100.0, 0, 300, "%"),
    "vibrance": Setting("Vibrance", "Colour", 0.0, -100, 100),
    "lift_hue": Setting("Dark parts, hue", "Wheels", 0.0, 0, 360, "°"),
    "lift_much": Setting("Dark parts, colour", "Wheels", 0.0, 0, 100),
    "lift": Setting("Dark parts", "Wheels", 0.0, -100, 100),
    "gamma_hue": Setting("Middle, hue", "Wheels", 0.0, 0, 360, "°"),
    "gamma_much": Setting("Middle, colour", "Wheels", 0.0, 0, 100),
    "gamma": Setting("Middle", "Wheels", 0.0, -100, 100),
    "gain_hue": Setting("Bright parts, hue", "Wheels", 0.0, 0, 360, "°"),
    "gain_much": Setting("Bright parts, colour", "Wheels", 0.0, 0, 100),
    "gain": Setting("Bright parts", "Wheels", 0.0, -100, 100),
    "look_much": Setting("Look", "Colour", 100.0, 0, 100, "%"),
    "only_near": Setting("As alike", "Colour range", 15.0, 0, 100),
    "only_soft": Setting("Soft edge", "Colour range", 10.0, 0, 100),
    "clean": Setting("Noise taken out", "Noise", 0.0, 0, 100),
    "steady": Setting("How steady", "Steady", 50.0, 0, 100, "%"),
    # in hundredths of how strong the screen's own colour is: at 100 a grey is
    "key_near": Setting("Taken out", "Green screen", 20.0, 0, 100, "%"),
    "key_far": Setting("Kept", "Green screen", 90.0, 0, 100, "%"),
    "key_spill": Setting("Tint taken out", "Green screen", 100.0, 0, 100, "%"),
    "mask_x": Setting("Mask, across", "Mask", 50.0, -200, 300, "%"),
    "mask_y": Setting("Mask, down", "Mask", 50.0, -200, 300, "%"),
    "mask_w": Setting("Mask, width", "Mask", 50.0, 0.1, 400, "%"),
    "mask_h": Setting("Mask, height", "Mask", 50.0, 0.1, 400, "%"),
    "mask_turn": Setting("Mask, turn", "Mask", 0.0, -36000, 36000, "°"),
    "mask_soft": Setting("Mask, soft edge", "Mask", 10.0, 0, 100, "%"),
    "level": Setting("Level", "Sound", 0.0, -60, 12, "dB"),
    "pan": Setting("Pan", "Sound", 0.0, -100, 100),
}

# ---- clips

VIDEO, SOUND = "video", "sound"
FILE, STILL, TITLE, COLOUR, SEQUENCE, ADJUST = "file", "still", "title", "colour", "sequence", "adjust"
KINDS = (FILE, STILL, TITLE, COLOUR, SEQUENCE, ADJUST)
ENDLESS = (STILL, TITLE, COLOUR, ADJUST)  # they have no end of their own


@dataclass(frozen=True)
class Clip:
    at: int
    length: int
    kind: str = FILE
    source: str = ""  # a file, or a sequence's id
    skip: int = 0
    start: float = 0.0  # seconds of the source where content frame 0 is
    speed: Value = 1.0  # source time against the sequence's; below 0: backwards
    total: int = 0  # content frames there are (0: without end)
    name: str = ""
    group: int = 0  # clips with one number are picked and moved together (a file's picture and its sound)
    settings: tuple[tuple[str, Value], ...] = ()
    blend: str = "normal"
    look: str = ""  # a LUT file
    curves: tuple[tuple[str, tuple[tuple[float, float], ...]], ...] = ()  # "rgb", "red", ...: points 0 to 1
    key: tuple[float, float, float] | None = None  # the colour taken out
    mask: str = ""  # "", "ellipse" or "rectangle"
    mask_turned: bool = False
    data: tuple[tuple[str, object], ...] = ()  # a title's text and shapes, a plain colour
    off: bool = False
    stream: int = 0  # which of the file's sound tracks
    id: int = field(default_factory=new_id)

    @property
    def end(self) -> int:
        return self.at + self.length

    def value(self, name: str, frame: float) -> float:
        """The setting at a frame of the sequence."""
        v = self.setting(name)
        return value_at(v, frame - self.at + self.skip) if isinstance(v, tuple) else v

    def setting(self, name: str) -> Value:
        for n, v in self.settings:
            if n == name:
                return v
        return SETTINGS[name].default

    def with_setting(self, name: str, v: Value) -> Clip:
        s = SETTINGS[name]
        if isinstance(v, tuple):
            v = tuple(replace(k, value=min(max(k.value, s.low), s.high)) for k in v)
        else:
            v = min(max(float(v), s.low), s.high)
        rest = [p for p in self.settings if p[0] != name]
        return replace(self, settings=tuple(sorted(rest if v == s.default else [*rest, (name, v)], key=lambda p: p[0])))

    def get(self, name: str, default: object = None) -> object:
        return next((v for n, v in self.data if n == name), default)

    def with_data(self, **changes: object) -> Clip:
        d = dict(self.data) | changes
        return replace(self, data=tuple(sorted((k, v) for k, v in d.items() if v is not None)))

    def source_time(self, frame: float, rate: Fraction) -> float:
        """The source's second on show at a frame of the sequence."""
        c = frame - self.at + self.skip
        if not isinstance(self.speed, tuple):
            return self.start + float(c * self.speed / rate)
        return self.start + _run(self.speed, c) / float(rate)

    @property
    def before(self) -> int:
        """Frames of content hidden before its first one."""
        return 1 << 40 if self.kind in ENDLESS else self.skip

    @property
    def beyond(self) -> int:
        """Frames of content hidden after its last one."""
        return 1 << 40 if self.kind in ENDLESS or not self.total else self.total - self.skip - self.length

    def part(self, a: int, b: int) -> Clip:
        """The same clip showing only the sequence's frames a to b."""
        return replace(self, at=a, length=b - a, skip=self.skip + a - self.at)


@lru_cache(maxsize=256)
def _ramp(speed: tuple[Key, ...]) -> tuple[float, ...]:
    """Content played from frame 0 to each whole frame from the first key to the last."""
    a, b = speed[0].at, speed[-1].at
    out, total = [a * speed[0].value], a * speed[0].value
    for f in range(a, b):
        total += value_at(speed, f + 0.5)
        out.append(total)
    return tuple(out)


def _run(speed: tuple[Key, ...], c: float) -> float:
    """How much content has played by content frame `c`, with a speed that changes."""
    a, b = speed[0].at, speed[-1].at
    if c <= a:
        return c * speed[0].value
    t = _ramp(speed)
    if c >= b:
        return t[-1] + (c - b) * speed[-1].value
    i = int(c - a)
    return t[i] + (t[i + 1] - t[i]) * (c - a - i)


@dataclass(frozen=True)
class Join:
    """A transition over the cut at the end of clip `left`, the start of clip `right`."""
    left: int
    right: int
    before: int
    after: int
    kind: str = "dissolve"  # one of reelport.stage.CHANGES
    angle: float = 0.0  # degrees
    soft: float = 0.1

    @property
    def length(self) -> int:
        return self.before + self.after


@dataclass(frozen=True)
class Track:
    kind: str = VIDEO
    name: str = ""
    clips: tuple[Clip, ...] = ()  # in order, never over one another
    joins: tuple[Join, ...] = ()
    hidden: bool = False  # or muted
    solo: bool = False
    locked: bool = False
    level: float = 0.0  # dB
    pan: float = 0.0
    id: int = field(default_factory=new_id)
    rack: tuple[Any, ...] = ()  # the effects its sound goes through (sound/rack.py)

    @property
    def end(self) -> int:
        return self.clips[-1].end if self.clips else 0

    def at(self, frame: int) -> Clip | None:
        i = bisect.bisect_right(self.clips, frame, key=lambda c: c.at) - 1
        return self.clips[i] if i >= 0 and frame < self.clips[i].end else None

    def find(self, cid: int) -> Clip | None:
        return next((c for c in self.clips if c.id == cid), None)

    def join_at(self, frame: int) -> tuple[Join, Clip, Clip, float] | None:
        """The transition running at `frame`, its clips, and how far it is (0 to 1, in the middle of the frame)."""
        for j in self.joins:
            a, b = self.find(j.left), self.find(j.right)
            if a and b and a.end - j.before <= frame < a.end + j.after:
                return j, a, b, (frame - a.end + j.before + 0.5) / j.length
        return None


@dataclass(frozen=True)
class Marker:
    at: int
    text: str = ""
    colour: str = "#E0A030"


@dataclass(frozen=True)
class Sequence:
    name: str = "Sequence 1"
    width: int = 1920
    height: int = 1080
    rate: Fraction = Fraction(30)
    tracks: tuple[Track, ...] = ()  # the first video track is the lowest picture
    markers: tuple[Marker, ...] = ()
    sound_rate: int = 48000
    id: int = field(default_factory=new_id)

    @property
    def end(self) -> int:
        return max((t.end for t in self.tracks), default=0)

    def track(self, tid: int) -> Track | None:
        return next((t for t in self.tracks if t.id == tid), None)

    def find(self, cid: int) -> tuple[Track, Clip] | None:
        for t in self.tracks:
            c = t.find(cid)
            if c:
                return t, c
        return None

    def clips(self) -> Iterator[tuple[Track, Clip]]:
        return ((t, c) for t in self.tracks for c in t.clips)

    def seconds(self, frame: float) -> float:
        return float(frame / self.rate)

    def frame(self, seconds: float) -> int:
        return round(seconds * self.rate)


@dataclass(frozen=True)
class Project:
    sequences: tuple[Sequence, ...] = ()
    active: int = 0  # a sequence's id
    files: tuple[str, ...] = ()  # everything brought in, used or not

    @property
    def sequence(self) -> Sequence:
        return self.find(self.active) or self.sequences[0]

    def find(self, sid: int) -> Sequence | None:
        return next((s for s in self.sequences if s.id == sid), None)

    def with_sequence(self, s: Sequence) -> Project:
        if self.find(s.id) is None:
            return replace(self, sequences=(*self.sequences, s))
        return replace(self, sequences=tuple(s if x.id == s.id else x for x in self.sequences))


class CantDo(ValueError):
    """An edit that isn't possible, in words for the person who asked."""


# ---- edits: each gives a new Sequence

def _tidy(t: Track, clips: Iterable[Clip], joins: Iterable[Join] | None = None) -> Track:
    """The track with these clips, and the joins that still lie over a cut, no longer than what they cover."""
    clips = tuple(sorted((c for c in clips if c.length > 0), key=lambda c: c.at))
    for a, b in itertools.pairwise(clips):
        if a.end > b.at:
            raise CantDo("There is already something there.")
    where = {c.id: c for c in clips}
    kept = []
    for j in t.joins if joins is None else joins:
        a, b = where.get(j.left), where.get(j.right)
        if a and b and a.end == b.at:
            j = replace(j, before=min(j.before, a.length), after=min(j.after, b.length))
            if j.length > 0:
                kept.append(j)
    return replace(t, clips=clips, joins=tuple(kept))


def _put(s: Sequence, *tracks: Track) -> Sequence:
    new = {t.id: t for t in tracks}
    return replace(s, tracks=tuple(new.get(t.id, t) for t in s.tracks))


def cleared(t: Track, a: int, b: int) -> Track:
    """The track with nothing from a to b: what reaches into it is cut off there, what covers it is cut in two."""
    out, joins = [], list(t.joins)
    for c in t.clips:
        if c.end <= a or c.at >= b:
            out.append(c)
            continue
        if c.at < a:
            out.append(c.part(c.at, a))
        if c.end > b:
            right = c.part(b, c.end)
            if c.at < a:
                right = replace(right, id=new_id())
                joins = [replace(j, left=right.id) if j.left == c.id else j for j in joins]
            out.append(right)
    return _tidy(t, out, joins)


def put(s: Sequence, tid: int, clips: Iterable[Clip]) -> Sequence:
    """Puts clips on a track, over what is there."""
    t = _editable(s, tid)
    for c in clips:
        t = cleared(t, c.at, c.end)
        t = _tidy(t, (*t.clips, c))
    return _put(s, t)


def _editable(s: Sequence, tid: int) -> Track:
    t = s.track(tid)
    if t is None:
        raise CantDo("There is no such track.")
    if t.locked:
        raise CantDo(f"{t.name or 'This track'} is locked.")
    return t


def open_up(s: Sequence, at: int, by: int) -> Sequence:
    """Moves everything from `at` on later on every track that isn't locked; a clip there is cut in two."""
    if not by:
        return s
    tracks = []
    for t in s.tracks:
        if t.locked:
            continue
        t = _cut(t, at)
        tracks.append(_tidy(t, (replace(c, at=c.at + by) if c.at >= at else c for c in t.clips)))
    s = _put(s, *tracks)
    return replace(s, markers=tuple(replace(m, at=m.at + by) if m.at >= at else m for m in s.markers))


def insert(s: Sequence, tid: int, clips: Iterable[Clip]) -> Sequence:
    """Puts clips on a track and moves what comes after out of the way, on every track."""
    clips = list(clips)
    _editable(s, tid)
    a = min(c.at for c in clips)
    return put(open_up(s, a, max(c.end for c in clips) - a), tid, clips)


def _cut(t: Track, frame: int) -> Track:
    c = t.at(frame)
    if c is None or c.at == frame:
        return t
    right = replace(c.part(frame, c.end), id=new_id())
    joins = [replace(j, left=right.id) if j.left == c.id else j for j in t.joins]
    return _tidy(t, [*(x for x in t.clips if x.id != c.id), c.part(c.at, frame), right], joins)


def cut(s: Sequence, frame: int, only: Iterable[int] = ()) -> Sequence:
    """Cuts at `frame` the clips there: those in `only`, or all that aren't on locked tracks."""
    only = set(only)
    tracks, groups = [], {}
    for t in s.tracks:
        c = t.at(frame)
        if t.locked or c is None or c.at == frame or only and c.id not in only:
            continue
        t = _cut(t, frame)
        if c.group:  # the right halves belong together from now on, apart from the left ones
            g = groups.setdefault(c.group, new_id())
            t = replace(t, clips=tuple(replace(x, group=g) if x.at == frame and x.group == c.group else x for x in t.clips))
        tracks.append(t)
    return _put(s, *tracks)


def camera(s: Sequence, tid: object) -> Sequence:
    """A sequence as one of its cameras shows it (or as its microphone hears it): that track alone. All of it for a track
    that isn't there."""
    one = tuple(replace(t, hidden=False) for t in s.tracks if t.id == tid)
    return replace(s, tracks=one) if one else s


def together(s: Sequence, ids: Iterable[int]) -> set[int]:
    """These clips and those grouped with them."""
    ids = set(ids)
    groups = {c.group for _, c in s.clips() if c.id in ids and c.group}
    return ids | {c.id for _, c in s.clips() if c.group in groups}


def remove(s: Sequence, ids: Iterable[int], close: bool = False) -> Sequence:
    """Takes clips away; `close`: and what comes after them moves up, where that leaves every track in step."""
    ids = set(ids)
    gone = [(c.at, c.end) for t, c in s.clips() if c.id in ids and not t.locked]
    if not gone:
        return s
    s = _put(s, *(_tidy(t, (c for c in t.clips if c.id not in ids)) for t in s.tracks if not t.locked))
    if not close:
        return s
    spans: list[list[int]] = []
    for a, b in sorted(gone):
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    for a, b in reversed(spans):
        s = close_gap(s, a, b)
    return s


def close_gap(s: Sequence, a: int, b: int) -> Sequence:
    """Moves what comes after b up to a on every track that isn't locked: as far as every one of them is empty there."""
    free = b - a
    for t in s.tracks:
        if t.locked:
            continue
        for c in t.clips:
            if c.at < b and c.end > a:
                free = 0 if c.at <= a < c.end and c.end >= b else min(free, b - max(c.end, a) if c.end < b else 0)
    if free <= 0:
        return s
    a = b - free
    s = _put(s, *(_tidy(t, (replace(c, at=c.at - free) if c.at >= b else c for c in t.clips)) for t in s.tracks if not t.locked))
    return replace(s, markers=tuple(replace(m, at=m.at - free) if m.at >= b else m for m in s.markers if not a <= m.at < b))


def move(s: Sequence, ids: Iterable[int], by: int, down: int = 0, over: bool = True) -> Sequence:
    """Moves clips `by` frames, and `down` so many tracks of their kind (up is below 0 in the list's order); over what is
    there, or (not `over`) only where there is room."""
    ids = set(ids)
    picked = [(t, c) for t, c in s.clips() if c.id in ids]
    if any(t.locked for t, _ in picked):
        raise CantDo("A locked track can't be changed.")
    if not picked:
        return s
    by = max(by, -min(c.at for _, c in picked))
    same = {k: [t.id for t in s.tracks if t.kind == k] for k in (VIDEO, SOUND)}
    lands = {}
    for t, c in picked:
        row = same[t.kind].index(t.id) + down
        if not 0 <= row < len(same[t.kind]):
            raise CantDo("There is no track there.")
        lands.setdefault(same[t.kind][row], []).append(replace(c, at=c.at + by))
    joins = {tid: [j for t in s.tracks for j in t.joins if j.left in ids and j.right in ids] for tid in lands}
    s = _put(s, *(_tidy(t, (c for c in t.clips if c.id not in ids)) for t in s.tracks))
    for tid, clips in lands.items():
        t = _editable(s, tid)
        for c in clips:
            t = cleared(t, c.at, c.end) if over else t
        s = _put(s, _tidy(t, (*t.clips, *clips), (*t.joins, *joins[tid])))
    return s


def trim(s: Sequence, cid: int, left: bool, by: int, ripple: bool = False) -> tuple[Sequence, int]:
    """Moves a clip's first (or last) frame by so many frames, as far as its content and its neighbours allow, and says how
    far that was. `ripple`: what comes after moves along on every track."""
    t, c = s.find(cid) or _none()
    _editable(s, t.id)
    i = t.clips.index(c)
    if left:
        low = -c.before
        if not ripple:
            low = max(low, (t.clips[i - 1].end if i else 0) - c.at)
        by = min(max(by, low), c.length - 1)
        new = c.part(c.at + by, c.end)
        if not ripple:
            return _swap(s, t, c, new), by
        s = _swap(s, t, c, replace(new, at=c.at)) if by > 0 else open_up(s, c.end, -by)
        s = close_gap(s, c.end - by, c.end) if by > 0 else _swap(s, s.track(t.id), c, replace(new, at=c.at))
        return _joined(s, t), by
    high = c.beyond
    if not ripple and i + 1 < len(t.clips):
        high = min(high, t.clips[i + 1].at - c.end)
    by = max(min(by, high), 1 - c.length)
    new = c.part(c.at, c.end + by)
    if ripple and by > 0:
        s = open_up(s, c.end, by)
        return _joined(_swap(s, s.track(t.id), c, new), t), by
    s = _swap(s, t, c, new)
    return (_joined(close_gap(s, c.end + by, c.end), t) if ripple else s), by


def _none():
    raise CantDo("That clip isn't there any more.")


def _swap(s: Sequence, t: Track, old: Clip, new: Clip) -> Sequence:
    return _put(s, _tidy(t, (new if c.id == old.id else c for c in t.clips)))


def _joined(s: Sequence, was: Track) -> Sequence:
    """With the transitions the track had, where clips that moved one after the other touch again."""
    t = s.track(was.id)
    return _put(s, _tidy(t, t.clips, was.joins))


def roll(s: Sequence, left: int, by: int) -> tuple[Sequence, int]:
    """Moves the cut after clip `left`: it gets longer by what the next one loses."""
    t, a = s.find(left) or _none()
    _editable(s, t.id)
    i = t.clips.index(a)
    if i + 1 == len(t.clips) or t.clips[i + 1].at != a.end:
        raise CantDo("There is no cut there.")
    b = t.clips[i + 1]
    by = min(max(by, 1 - a.length, -b.before), a.beyond, b.length - 1)
    new = {a.id: a.part(a.at, a.end + by), b.id: b.part(b.at + by, b.end)}
    return _put(s, _tidy(t, (new.get(c.id, c) for c in t.clips))), by


def slip(s: Sequence, cid: int, by: int) -> tuple[Sequence, int]:
    """Shows content from `by` frames later (earlier) in the same place."""
    t, c = s.find(cid) or _none()
    _editable(s, t.id)
    by = min(max(by, -c.before), c.beyond)
    return _swap(s, t, c, replace(c, skip=c.skip + by)), by


def slide(s: Sequence, cid: int, by: int) -> tuple[Sequence, int]:
    """Moves a clip between its neighbours, which get longer and shorter around it."""
    t, c = s.find(cid) or _none()
    _editable(s, t.id)
    i = t.clips.index(c)
    a = t.clips[i - 1] if i and t.clips[i - 1].end == c.at else None
    b = t.clips[i + 1] if i + 1 < len(t.clips) and t.clips[i + 1].at == c.end else None
    low = 1 - a.length if a else (t.clips[i - 1].end if i else 0) - c.at
    high = b.length - 1 if b else (t.clips[i + 1].at - c.end if i + 1 < len(t.clips) else 1 << 40)
    by = min(max(by, low, -b.before if b else low), high, a.beyond if a else high)
    new = {c.id: replace(c, at=c.at + by)}
    if a:
        new[a.id] = a.part(a.at, a.end + by)
    if b:
        new[b.id] = b.part(b.at + by, b.end)
    return _put(s, _tidy(t, (new.get(x.id, x) for x in t.clips))), by


def change(s: Sequence, ids: Iterable[int], how: Callable[[Clip], Clip]) -> Sequence:
    """Changes clips' settings (nothing that says where they are)."""
    ids = set(ids)
    return _put(s, *(replace(t, clips=tuple(how(c) if c.id in ids else c for c in t.clips)) for t in s.tracks
                     if not t.locked and any(c.id in ids for c in t.clips)))


def set_speed(s: Sequence, cid: int, speed: float, ripple: bool = False) -> Sequence:
    """Plays the same content at another speed, so the clip gets longer or shorter (no farther than the next one, unless
    `ripple` moves that along). Below 0: backwards."""
    t, c = s.find(cid) or _none()
    _editable(s, t.id)
    if not 0.01 <= abs(speed) <= 100:
        raise CantDo("A speed is 1 % to 10000 %.")
    if isinstance(c.speed, tuple):
        raise CantDo("This clip's speed changes over time. Take its keyframes out first.")
    k = abs(c.speed / speed)
    length, total = max(1, round(c.length * k)), math.floor(c.total * k + 1e-9)
    skip, start = round(c.skip * k), c.start
    if speed * c.speed < 0:  # the other way round: content frame 0 is now the last picture
        start = c.start + float((c.total - 1) * c.speed / s.rate) if c.total else c.start
        skip = round((c.total - c.skip - c.length) * k) if c.total else 0
    if c.total:
        total = max(total, 1)
        skip = min(skip, total - 1)
        length = min(length, total - skip)
    new = replace(c, speed=float(speed), length=length, skip=max(skip, 0), start=start, total=total,
                  settings=tuple((n, _respaced(v, k, c.total if speed * c.speed < 0 else 0)) for n, v in c.settings))
    was = t
    if ripple and length > c.length:
        s = open_up(s, c.end, length - c.length)
        t = s.track(t.id)
    elif not ripple:
        i = t.clips.index(c)
        if i + 1 < len(t.clips):
            new = replace(new, length=min(length, t.clips[i + 1].at - c.at))
    s = _swap(s, t, c, new)
    return _joined(close_gap(s, new.end, c.end) if new.end < c.end else s, was) if ripple else s


def _respaced(v: Value, k: float, total: int) -> Value:
    """Keys on the pictures they were on, when content takes k times as long and (with a `total`) runs the other way."""
    if not isinstance(v, tuple):
        return v
    if total:
        hows = [x.how for x in v[:-1]][::-1] + [LINEAR]  # what led from one key to the next now leads back
        other = {"ease-in": "ease-out", "ease-out": "ease-in"}
        v = tuple(Key(total - 1 - x.at, x.value, (1 - h[2], 1 - h[3], 1 - h[0], 1 - h[1]) if isinstance(h, tuple) else other.get(h, h))
                  for x, h in zip(reversed(v), hows, strict=True))
    return tuple({round(x.at * k): replace(x, at=round(x.at * k)) for x in v}.values())


def join(s: Sequence, left: int, kind: str = "dissolve", length: int = 0, angle: float = 0.0) -> Sequence:
    """Puts a transition over the cut after clip `left` (length 0: one second), half on each side."""
    t, a = s.find(left) or _none()
    _editable(s, t.id)
    b = next((c for c in t.clips if c.at == a.end), None)
    if b is None:
        raise CantDo("A transition goes between two clips that touch.")
    n = length or round(s.rate)
    j = Join(a.id, b.id, min(n // 2, a.length), min(n - n // 2, b.length), kind, angle)
    return _put(s, _tidy(t, t.clips, [*(x for x in t.joins if x.left != a.id), j]))


def resize_join(s: Sequence, left: int, before: int, after: int) -> Sequence:
    """The transition after clip `left`, with this many frames on each side of the cut."""
    t, a = s.find(left) or _none()
    _editable(s, t.id)
    return _put(s, _tidy(t, t.clips, [replace(j, before=before, after=after) if j.left == a.id else j for j in t.joins]))


def unjoin(s: Sequence, left: int) -> Sequence:
    return _put(s, *(replace(t, joins=tuple(j for j in t.joins if j.left != left)) for t in s.tracks
                     if not t.locked and any(j.left == left for j in t.joins)))


def add_track(s: Sequence, kind: str) -> Sequence:
    n = sum(t.kind == kind for t in s.tracks) + 1
    t = Track(kind, f"{'Video' if kind == VIDEO else 'Sound'} {n}")
    video = [x for x in s.tracks if x.kind == VIDEO]
    sound = [x for x in s.tracks if x.kind == SOUND]
    (video if kind == VIDEO else sound).append(t)
    return replace(s, tracks=(*video, *sound))


def remove_track(s: Sequence, tid: int) -> Sequence:
    t = _editable(s, tid)
    if sum(x.kind == t.kind for x in s.tracks) == 1:
        raise CantDo(f"This is the only {t.kind} track.")
    return replace(s, tracks=tuple(x for x in s.tracks if x.id != tid))


def new_sequence(name: str = "Sequence 1", width: int = 1920, height: int = 1080, rate: Fraction = Fraction(30)) -> Sequence:
    s = Sequence(name, width, height, rate)
    for kind in (VIDEO, VIDEO, SOUND, SOUND):
        s = add_track(s, kind)
    return s


def cuts(s: Sequence) -> list[int]:
    """Every frame where something begins or ends, and the markers: what a drag snaps to."""
    return sorted({0, *(f for _, c in s.clips() for f in (c.at, c.end)), *(m.at for m in s.markers)})


def inside(p: Project, sid: int, seen: frozenset[int] = frozenset()) -> set[int]:
    """The sequences in a sequence, however deep."""
    out: set[int] = set()
    s = p.find(sid)
    for _, c in s.clips() if s and sid not in seen else ():
        if c.kind == SEQUENCE:
            out |= {int(c.source)} | inside(p, int(c.source), seen | {sid})
    return out


# ---- fades: keys on the opacity or the level at a clip's ends

def _fading(t: Track) -> tuple[str, float]:
    return ("opacity", 0.0) if t.kind == VIDEO else ("level", SETTINGS["level"].low)


def fades(t: Track, c: Clip) -> tuple[int, int] | None:
    """How many frames a clip fades in and out, or None when its opacity (or level) changes in some other way."""
    name, none = _fading(t)
    v = c.setting(name)
    if not isinstance(v, tuple):
        return 0, 0
    a, b = c.skip, c.skip + c.length
    keys = list(v)
    n = m = 0
    if len(keys) >= 2 and keys[0].value == none and keys[0].at == a:
        n = keys[1].at - a
        keys = keys[1:]
    if len(keys) >= 2 and keys[-1].value == none and keys[-1].at == b:
        m = b - keys[-2].at
        keys = keys[:-1]
    return (n, m) if len({k.value for k in keys}) == 1 and keys[0].value != none and len(keys) <= 2 else None


def fade(s: Sequence, cid: int, first: int | None = None, last: int | None = None) -> Sequence:
    """Fades a clip in over its first frames, out over its last ones (None: as it does now)."""
    t, c = s.find(cid) or _none()
    _editable(s, t.id)
    was = fades(t, c)
    name, none = _fading(t)
    if was is None:
        raise CantDo(f"Its {SETTINGS[name].text.lower()} has keyframes of its own.")
    n = min(max(was[0] if first is None else first, 0), c.length - (was[1] if last is None else 0))
    m = min(max(was[1] if last is None else last, 0), c.length - n)
    v = c.setting(name)
    level = next(k.value for k in v if k.value != none) if isinstance(v, tuple) else v
    if level == none:
        raise CantDo("It can't be seen or heard as it is.")
    a, b = c.skip, c.skip + c.length
    keys = {a: none} if n else {}
    if n or m:
        keys |= {a + n: level, b - m: level}
    if m:
        keys[b] = none
    new = tuple(Key(f, x) for f, x in sorted(keys.items())) if keys else level
    return change(s, [cid], lambda x: x.with_setting(name, new))
