"""What a sequence sounds like: its sound tracks as a session of the multitrack editor, whose mixer plays and exports it.

`Sounds` keeps what the clips need at the sequence's sound rate, in files in a scratch folder: a file's sound, decoded; the
same at another speed (the pitch stays from 25 % to 400 %, and goes along beyond that and where the speed changes over
time), backwards, or the mix of a nested sequence. It is made on threads of its own; `state` gives the session as far as it
is there, and `changed` is called when more of it is."""

from __future__ import annotations

import itertools
import math
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import numpy as np

from ..sound import model, resample, speed
from ..sound import session as ses
from . import sequence as seq

MARGIN = 10.0  # seconds made beyond both ends of what a clip needs at another speed, so a trim has them at once
STEP_DB = 0.5  # a level that changes: straight lines no higher than this
HALF = 2 ** -0.5


def two(src: model.Source, scratch: Path) -> model.Source:
    """More than two channels as two, after ITU-R BS.775 and 3 dB lower."""
    if src.channels <= 2:
        return src
    m = np.zeros((src.channels, 2), np.float32)
    m[0], m[1] = (HALF, 0), (0, HALF)
    if src.channels == 3 or src.channels > 4:
        m[2] = 0.5, 0.5
    rest = range(2, 4) if src.channels == 4 else range(4 if src.channels > 5 else 3, src.channels)  # the one at 3 of six: the bass
    for k, c in enumerate(rest):
        m[c, k % 2] = 0.5
    tl = model.Timeline(src)
    return model.record((tl.frames(i, min(i + speed.PULL, len(tl))) @ m for i in range(0, len(tl), speed.PULL)), len(tl), src.rate, 2, scratch)


def at_speed(tl: model.Timeline, a: int, b: int, k: float, rate: int, scratch: Path) -> model.Source:
    """Frames a to b played at `k` times the speed (below 0: from b back to a), at `rate`."""
    n = b - a
    if k < 0:
        back = (tl.frames(max(a, i - speed.PULL), i)[::-1] for i in range(b, a, -speed.PULL))
        tl, a, b = model.Timeline(model.record(back, n, tl.rate, tl.channels, scratch)), 0, n
    k = abs(k)
    if tl.rate != rate or not speed.SLOWEST <= k <= speed.FASTEST:
        piece = model.Timeline.of(tl.rate, tl.channels, tl.slice(a, b))
        if speed.SLOWEST <= k <= speed.FASTEST:
            tl, a, b = model.Timeline(resample.convert(piece, rate, scratch)), 0, 0
            b = len(tl)
        else:
            return resample.convert(piece, rate, scratch, really=Fraction(tl.rate) * Fraction(k).limit_denominator(1000))
    if k == 1:
        return model.record(speed._as_it_is(tl, a, b), b - a, rate, tl.channels, scratch)
    return speed.change(tl, a, b, k, 0.0, scratch)[2]


def along(tl: model.Timeline, where: Callable[[np.ndarray], np.ndarray], n: int, fastest: float, rate: int, scratch: Path) -> model.Source:
    """`n` frames at `rate`, frame i being the sound at second where(i): for a speed that changes. The pitch goes along."""
    own = max(8000, round(2 * rate / max(1.0, fastest)))  # twice what is needed, so the curve through four samples is close
    x = model.Timeline(resample.convert(tl, own, scratch))

    def blocks() -> Iterator[np.ndarray]:
        for i in range(0, n, 4096):
            p = where(np.arange(i, min(i + 4096, n))) * own
            lo = int(np.floor(p.min())) - 1
            got = resample.Reader(x).window(lo, int(np.floor(p.max())) + 3 - lo)
            j = np.floor(p).astype(int)
            t = (p - j)[:, None].astype(np.float32)
            j -= lo
            a, b, c, d = got[j - 1], got[j], got[j + 1], got[j + 2]
            yield (b + 0.5 * t * (c - a + t * (2 * a - 5 * b + 4 * c - d + t * (3 * (b - c) + d - a)))).astype(np.float32)
    return model.record(blocks(), n, rate, tl.channels, scratch)


class Sounds:
    def __init__(self, scratch: Path, changed: Callable[[], None] = lambda: None, threads: int = 2):
        self.scratch, self.changed = scratch, changed
        self.broken: dict[str, str] = {}
        self._raw: dict[tuple, model.Source] = {}  # (file, track): as it is, with at most two channels
        self._made: dict[tuple, list[tuple[float, float, float, model.Source]]] = {}  # at a rate and speed: pieces, see _piece
        self._mixes: dict[tuple, tuple[object, model.Source]] = {}  # nested sequences: what was mixed, and the mix
        self._busy: set[tuple] = set()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(threads, "video sound")
        self._closed = False

    def close(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=True, cancel_futures=True)
        for d in (self._raw, self._made, self._mixes):
            d.clear()

    @property
    def waiting(self) -> bool:
        return bool(self._busy)

    def _job(self, key: tuple, work: Callable[[], None]) -> None:
        """Does `work` once on a thread, then says so."""
        with self._lock:
            if key in self._busy or self._closed:
                return
            self._busy.add(key)

        def run() -> None:
            try:
                work()
            except Exception as e:  # noqa: BLE001 - a file without sound or that can't be read: silence, and the window says why
                self.broken[str(key[1])] = str(e) or type(e).__name__
            finally:
                with self._lock:
                    self._busy.discard(key)
                if not self._closed:
                    self.changed()
        self._pool.submit(run)

    def raw(self, path: str, track: int = 0) -> model.Source | None:
        """A file's sound track (0: the first, else its id) as it is, or None as long as it isn't there."""
        got = self._raw.get((path, track))
        if got is None and path not in self.broken:
            def work() -> None:
                self._raw[path, track] = two(model.open_source(path, self.scratch, 4, track=track or None), self.scratch)
            self._job(("raw", path, track), work)
        return got

    def ready(self, path: str, track: int = 0) -> model.Source | None:
        """The same when it has been read already."""
        return self._raw.get((path, track))

    def mix(self, p: seq.Project, s: seq.Sequence) -> model.Source | None:
        """The mix of a nested sequence (the last one as long as a newer one is being made)."""
        what = (s, tuple(p.find(i) for i in sorted(seq.inside(p, s.id))))
        key = (s.id, tuple(t.id for t in s.tracks))  # one camera of it is a mix of its own
        was = self._mixes.get(key)
        if was is not None and was[0] == what:
            return was[1]
        st, whole = self.state(p, s)
        if whole:
            def work() -> None:
                n = max(1, round(s.end * s.sound_rate / s.rate))
                self._mixes[key] = what, ses.mixdown(st, s.sound_rate, self.scratch, 0, n)
            self._job(("mix", s.id, key), work)
        return was[1] if was else None

    def _piece(self, c: seq.Clip, raw: model.Source, name: object, rate: int, fps: Fraction, u0: float, u1: float) -> tuple[float, model.Source] | None:
        """Sound at `rate` as the clip plays it that covers its content's seconds u0 to u1: (the content second it begins
        at, the sound), or None as long as it isn't there."""
        steady = not isinstance(c.speed, tuple)
        if c.speed == 1.0 and raw.rate == rate:
            return -c.start, raw
        key = (name, c.stream, rate, c.speed, c.start, fps if not steady else 0)
        long = len(raw) / raw.rate
        for a, b, begin, src in self._made.get(key, ()):
            if a <= u0 and u1 <= b:
                return begin, src

        def work() -> None:
            tl = model.Timeline(raw)
            if c.speed == 1.0:
                got = (-math.inf, math.inf, -c.start, resample.convert(tl, rate, self.scratch))
            elif steady:
                ends = sorted(min(max(c.start + u * c.speed, 0.0), long) for u in (u0 - MARGIN, u1 + MARGIN))
                a, b = round(ends[0] * raw.rate), round(ends[1] * raw.rate)
                if a >= b:
                    self._made.setdefault(key, []).append((u0, u1, 0.0, model.record((), 0, rate, raw.channels, self.scratch)))
                    return
                first = (a if c.speed > 0 else b) / raw.rate
                got = (u0 - MARGIN, u1 + MARGIN, (first - c.start) / c.speed, at_speed(tl, a, b, c.speed, rate, self.scratch))
            else:
                a = max(0.0, u0 - MARGIN)
                n = math.ceil((u1 + MARGIN - a) * rate)

                def where(i: np.ndarray) -> np.ndarray:
                    f = (a + i / rate) * float(fps)
                    grid = np.arange(math.floor(f[0]), math.floor(f[-1]) + 2)
                    return c.start + np.interp(f, grid, [seq._run(c.speed, g) for g in grid]) / float(fps)
                got = (a, u1 + MARGIN, a, along(tl, where, n, max(abs(k.value) for k in c.speed), rate, self.scratch))
            self._made.setdefault(key, []).append(got)
        self._job(("made", name, key, round(u0), round(u1)), work)
        return None

    def part(self, p: seq.Project, s: seq.Sequence, c: seq.Clip, before: int = 0, after: int = 0) -> tuple[ses.Part | None, bool]:
        """A clip as a part on a track, `before` and `after` frames longer for a transition, and whether all of it is there."""
        if c.kind == seq.SEQUENCE:
            inner = p.find(int(c.source))
            if inner is None or s.id == inner.id or s.id in seq.inside(p, inner.id):
                return None, True
            raw = self.mix(p, seq.camera(inner, c.get("camera")))
            name = ("mix", inner.id, id(raw))
        else:
            raw, name = self.raw(c.source, c.stream), c.source
        if raw is None:
            return None, c.source in self.broken
        before, after = min(before, c.before), min(after, max(0, c.beyond))
        c = c.part(c.at - before, c.end + after)
        r = s.sound_rate
        got = self._piece(c, raw, name, r, s.rate, float(c.skip / s.rate), float((c.skip + c.length) / s.rate))
        if got is None:
            return None, str(name) in self.broken
        begin, src = got
        a, b = round(c.at * r / s.rate), round(c.end * r / s.rate)
        # how far the sound is from the sequence: the same for both halves of a cut clip, so nothing is heard there
        d = round(float((c.skip - c.at) / s.rate * r) - begin * r)
        a, b = max(a, -d), min(b, len(src) - d)
        if a >= b or a < 0:
            a = max(a, 0)
            if a >= b:
                return None, True
        return ses.Part(a, tuple(_levels(c, s, src, a, b, d)), name=c.name), True

    def state(self, p: seq.Project, s: seq.Sequence) -> tuple[ses.State, bool]:
        """The sequence as a session, and whether all its sound is there."""
        tracks, whole = [], True
        for t in s.tracks:
            if t.kind != seq.SOUND:
                continue
            parts, pans = [], {}
            for c in t.clips:
                if c.off or c.kind not in (seq.FILE, seq.SEQUENCE):
                    continue
                left = next((j for j in t.joins if j.right == c.id), None)
                right = next((j for j in t.joins if j.left == c.id), None)
                x, there = self.part(p, s, c, left.before if left else 0, right.after if right else 0)
                whole &= there
                if x is None:
                    continue
                parts.append(x)
                if c.setting("pan") != 0:
                    _pans(c, s, pans)
            tracks.append(ses.Track(t.name, tuple(parts), t.level, t.pan / 100, t.hidden, t.solo, pan_curve=tuple(sorted(pans.items())), rack=t.rack, id=t.id))
        return ses.State(tuple(tracks)), whole


def _gain(db: float) -> float:
    return 0.0 if db <= seq.SETTINGS["level"].low else 10 ** (db / 20)


def _stops(c: seq.Clip, name: str, step: float) -> list[float]:
    """Frames of the sequence between which a setting runs in (nearly) a straight line."""
    v = c.setting(name)
    out = {float(c.at), float(c.end)}
    if isinstance(v, tuple):
        for a, b in zip(v, (*v[1:], None), strict=True):
            x = a.at - c.skip + c.at
            out.add(float(x))
            if b is None or a.how == seq.HOLD:
                continue
            n = max(1, min(2000, math.ceil(abs(b.value - a.value) / step)))
            if a.how != seq.LINEAR:
                n = max(n * 2, 8)
            out |= {x + (b.at - a.at) * k / n for k in range(1, n)}
    return sorted(f for f in out if c.at <= f <= c.end)


def _levels(c: seq.Clip, s: seq.Sequence, src: model.Source, a: int, b: int, d: int) -> Iterator[model.Clip]:
    """The sound at the sequence's samples a to b, from sample a + d of `src` on, with the clip's level."""
    v = c.setting("level")
    if not isinstance(v, tuple):
        yield model.Clip(src, a + d, b - a, _gain(v))
        return
    stops = _stops(c, "level", STEP_DB)
    for f, g in itertools.pairwise(stops):
        x, y = max(a, round(f * s.sound_rate / s.rate)), min(b, round(g * s.sound_rate / s.rate))
        if x < y:
            # just before the end: a held key changes there
            yield model.Clip(src, x + d, y - x, 1.0, ((_gain(c.value("level", f)), _gain(c.value("level", g - 1e-6))),))


def _pans(c: seq.Clip, s: seq.Sequence, into: dict[int, float]) -> None:
    stops = _stops(c, "pan", 5.0)
    for k, f in enumerate(stops):
        x = round(f * s.sound_rate / s.rate)
        if k:
            into[x - 1] = c.value("pan", f - 1e-6) / 100
        if k + 1 < len(stops):
            into[x] = c.value("pan", f) / 100
    first, last = round(c.at * s.sound_rate / s.rate), round(c.end * s.sound_rate / s.rate)
    into.setdefault(first - 1, 0.0)
    into.setdefault(last, 0.0)
