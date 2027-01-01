"""The multitrack model: tracks of placed parts, buses and a master, mixed to stereo.

- A `State` is one frozen value: every track, part, volume, curve, rack and bus. An edit makes a new one, so Undo
  keeps the old ones and playback can look at the newest without locks. Sources are never written.
- A `Part` is a piece of a timeline (its clips) at a place on a track, with its own fades. Where two parts on a track
  overlap they cross-fade at equal power. A part put inside another covers it; three never sound at once on a track.
- Sound flows: parts -> track's rack -> its volume and pan (a fixed value times a curve) -> its bus or the master;
  a bus has a rack and a volume and goes to the master; the master has a rack and a volume. Everything is stereo.
- `Mixer(view, length)` gives the mix in order, a block at a time. `view()` is asked for the state before every
  block, so a fader moved while playing is heard at the next one, gliding over it without a click. Racks run through
  rack.stream, which starts early enough for the filters' memory and takes out the limiter's delay: tracks stay in step
  whatever their effects, and a mix played from the middle is the mix rendered from the start.
- `save` and `load`: a session as a JSON file (described at `save`), for anyone to read.
"""

from __future__ import annotations

import bisect
import itertools
import json
import math
import os
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from . import effects, model  # noqa: F401 - effects puts its kinds in rack.KINDS
from . import rack as fxrack

SILENT_DB = -60.0  # a fader at its bottom is silence, not -60 dB
JOIN_S = 0.005  # a recorded take's crossfade with what it is put into
Points = tuple[tuple[int, float], ...]  # (frame, value), in order of frame
THREADS = 8
_ids = itertools.count(1)


def new_id() -> int:
    return next(_ids)


@dataclass(frozen=True)
class Part:
    at: int
    clips: tuple[model.Clip, ...]
    gain_db: float = 0.0
    fade_in: int = 0  # frames
    fade_out: int = 0
    name: str = ""
    id: int = field(default_factory=new_id)
    length: int = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "length", sum(c.length for c in self.clips))

    @property
    def end(self) -> int:
        return self.at + self.length

    def sub(self, a: int, b: int) -> Part:
        """The piece at frames a..b of the track, where it is; a fade stays only at an end that is still there."""
        s, e = max(a, self.at), min(b, self.end)
        if (s, e) == (self.at, self.end):
            return self
        clips = model.Timeline.of(*_kind(self.clips), self.clips).slice(s - self.at, e - self.at)
        return Part(s, clips, self.gain_db, min(self.fade_in, e - s) if s == self.at else 0,
                    min(self.fade_out, e - s) if e == self.end else 0, self.name)


@dataclass(frozen=True)
class Track:
    name: str
    parts: tuple[Part, ...] = ()
    volume_db: float = 0.0
    pan: float = 0.0  # -1 left .. 1 right
    mute: bool = False
    solo: bool = False
    volume_curve: Points = ()  # dB, added to volume_db
    pan_curve: Points = ()  # added to pan
    rack: fxrack.Rack = ()
    bus: int = 0  # a bus's id; 0 is the master
    id: int = field(default_factory=new_id)


@dataclass(frozen=True)
class Bus:
    name: str
    volume_db: float = 0.0
    mute: bool = False
    rack: fxrack.Rack = ()
    id: int = field(default_factory=new_id)


@dataclass(frozen=True)
class State:
    tracks: tuple[Track, ...] = ()
    buses: tuple[Bus, ...] = ()
    master_db: float = 0.0
    master_rack: fxrack.Rack = ()

    def __len__(self) -> int:
        return max((p.end for t in self.tracks for p in t.parts), default=0)

    def track(self, tid: int) -> Track | None:
        return next((t for t in self.tracks if t.id == tid), None)

    def bus(self, bid: int) -> Bus | None:
        return next((b for b in self.buses if b.id == bid), None)

    def heard(self, t: Track) -> bool:
        """Solo wins over the others; mute wins over solo."""
        return not t.mute and (t.solo or not any(o.solo for o in self.tracks))


def _kind(clips: tuple[model.Clip, ...]) -> tuple[int, int]:
    return clips[0].source.rate, clips[0].source.channels


def without(parts: Iterable[Part], a: int, b: int, over: int = 0) -> tuple[Part, ...]:
    """The parts with nothing sounding in frames a..b, but for `over` frames at either side (for a crossfade)."""
    out = []
    for p in parts:
        if p.end <= a or p.at >= b:
            out.append(p)
            continue
        if p.at < a:
            out.append(p.sub(p.at, min(p.end, a + over)))
        if p.end > b:
            out.append(p.sub(max(p.at, b - over), p.end))
    return tuple(out)


def tidy(parts: Iterable[Part], top: Part | None = None) -> tuple[Part, ...]:
    """Parts in order with at most two sounding at once. `top` (one of them) covers what it lies within or over."""
    out = []
    for p in parts:
        if top is None or p.id == top.id:
            out.append(p)
        elif p.at >= top.at and p.end <= top.end:
            continue  # wholly under it
        elif p.at < top.at and p.end > top.end:
            out += [p.sub(p.at, top.at), p.sub(top.end, p.end)]
        else:
            out.append(p)
    out = sorted((p for p in out if p.length), key=lambda p: (p.at, p.end))
    for k in range(len(out) - 2):
        if out[k].end > out[k + 2].at:
            out[k] = out[k].sub(out[k].at, max(out[k + 2].at, out[k].at))
    return tuple(p for p in out if p.length)


class Session:
    """A multitrack session: the state, and what Undo and Redo go through."""

    def __init__(self, rate: int, state: State | None = None):
        self.rate = rate
        self.state = state or State()
        self._undo: list[State] = []
        self._redo: list[State] = []
        self._drag: object = None  # what is being dragged: its changes are one step

    def __len__(self) -> int:
        return len(self.state)

    def _set(self, state: State, drag: object = None) -> None:
        if state != self.state:
            if drag is None or drag != self._drag:
                self._undo.append(self.state)
            self._drag = drag
            self._redo.clear()
            self.state = state

    def settle(self) -> None:
        """The drag is over: the next change is a step of its own."""
        self._drag = None

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> None:
        self.settle()
        if self._undo:
            self._redo.append(self.state)
            self.state = self._undo.pop()

    def redo(self) -> None:
        self.settle()
        if self._redo:
            self._undo.append(self.state)
            self.state = self._redo.pop()

    # ---- tracks and buses

    def add_track(self, name: str = "") -> Track:
        t = Track(name or f"Track {len(self.state.tracks) + 1}")
        self._set(replace(self.state, tracks=(*self.state.tracks, t)))
        return t

    def add_bus(self, name: str = "", drag: object = None) -> Bus:
        b = Bus(name or f"Bus {len(self.state.buses) + 1}")
        self._set(replace(self.state, buses=(*self.state.buses, b)), drag)
        return b

    def remove_track(self, tid: int) -> None:
        self._set(replace(self.state, tracks=tuple(t for t in self.state.tracks if t.id != tid)))

    def remove_bus(self, bid: int) -> None:
        """Its tracks go to the master."""
        self._set(replace(self.state, buses=tuple(b for b in self.state.buses if b.id != bid),
                          tracks=tuple(replace(t, bus=0) if t.bus == bid else t for t in self.state.tracks)))

    def change_track(self, tid: int, drag: object = None, **changes) -> None:
        """`drag`: names a control being dragged; its changes until `settle` are one step for Undo."""
        self._set(replace(self.state, tracks=tuple(replace(t, **changes) if t.id == tid else t
                                                   for t in self.state.tracks)), drag)

    def change_bus(self, bid: int, drag: object = None, **changes) -> None:
        self._set(replace(self.state, buses=tuple(replace(b, **changes) if b.id == bid else b
                                                  for b in self.state.buses)), drag)

    def change_master(self, drag: object = None, **changes) -> None:
        self._set(replace(self.state, **changes), drag)

    # ---- parts

    def find(self, pid: int) -> tuple[Track, Part] | None:
        return next(((t, p) for t in self.state.tracks for p in t.parts if p.id == pid), None)

    def place(self, tid: int, at: int, clips: tuple[model.Clip, ...], name: str = "") -> Part:
        """Puts sound on a track at a frame. It must be at the session's rate, with one or two channels."""
        if not clips or any(c.source.rate != self.rate for c in clips):
            raise ValueError(f"the session is at {self.rate} Hz")
        if any(c.source.channels not in (1, 2) for c in clips):
            raise ValueError("a track takes sound with one or two channels")
        if len({c.source.channels for c in clips}) > 1:
            raise ValueError("the pieces have different channel counts")
        p = Part(max(0, at), clips, name=name)
        self._put(p, tid, {})
        return p

    def punch(self, tid: int, at: int, clips: tuple[model.Clip, ...], name: str = "") -> Part:
        """Puts sound on a track in place of what is there, joined to what is before and after by a short
        crossfade."""
        p = Part(max(0, at), clips, name=name)
        t = self.state.track(tid)
        over = min(round(JOIN_S * self.rate), p.length // 3)
        self._parts(t, [*without(t.parts, p.at, p.end, over), p])
        return p

    def _put(self, p: Part, tid: int, gone: dict[int, None]) -> None:
        """Puts p on track tid, on top, and takes the parts in `gone` away, as one edit."""
        tracks = []
        for t in self.state.tracks:
            parts = tuple(q for q in t.parts if q.id not in gone)
            if t.id == tid:
                parts = tidy((*parts, p), p)
            tracks.append(replace(t, parts=parts) if parts != t.parts else t)
        self._set(replace(self.state, tracks=tuple(tracks)))

    def move(self, pid: int, at: int, tid: int | None = None) -> None:
        """Moves a part to a frame, maybe on another track; it covers what it lands on."""
        t, p = self._found(pid)
        self._put(replace_part(p, at=max(0, at)), t.id if tid is None else tid, {pid: None})

    def _found(self, pid: int) -> tuple[Track, Part]:
        found = self.find(pid)
        if found is None:
            raise KeyError(pid)
        return found

    def split(self, pid: int, at: int) -> None:
        """Cuts a part in two at a frame of the session. The sound stays the same."""
        t, p = self._found(pid)
        if p.at < at < p.end:
            self._parts(t, [x for q in t.parts for x in ((p.sub(p.at, at), p.sub(at, p.end)) if q.id == pid else (q,))])

    def trim(self, pid: int, a: int, b: int) -> None:
        """Keeps frames a..b (of the session) of a part, where they are."""
        t, p = self._found(pid)
        a, b = max(a, p.at), min(b, p.end)
        if a < b:
            self._parts(t, [p.sub(a, b) if q.id == pid else q for q in t.parts])

    def remove(self, pid: int) -> None:
        t, _ = self._found(pid)
        self._parts(t, [q for q in t.parts if q.id != pid])

    def change_part(self, pid: int, **changes) -> None:
        """gain_db, fade_in, fade_out, name or clips."""
        t, p = self._found(pid)
        q = replace_part(p, **changes)
        fade_in = min(max(q.fade_in, 0), q.length)
        q = replace_part(q, fade_in=fade_in, fade_out=min(max(q.fade_out, 0), q.length - fade_in))
        self._parts(t, [q if x.id == pid else x for x in t.parts])

    def remake(self, pid: int, clips: tuple[model.Clip, ...]) -> None:
        """Puts other sound in a part, from where it starts; its fades take the same share of it. It covers what it
        now reaches."""
        t, p = self._found(pid)
        q = replace_part(p, clips=clips)
        by = q.length / p.length
        self._put(replace_part(q, fade_in=int(p.fade_in * by), fade_out=int(p.fade_out * by)), t.id, {pid: None})

    def _parts(self, t: Track, parts: list[Part]) -> None:
        self.change_track(t.id, parts=tidy(parts))


def replace_part(p: Part, **changes) -> Part:
    """dataclasses.replace for a Part, the same part (its id kept)."""
    d = {"at": p.at, "clips": p.clips, "gain_db": p.gain_db, "fade_in": p.fade_in, "fade_out": p.fade_out,
         "name": p.name, "id": p.id, **changes}
    return Part(**d)


# ---- the mix

def gain(db: float | np.ndarray) -> np.ndarray:
    return np.where(np.asarray(db) <= SILENT_DB, 0.0, 10 ** (np.asarray(db, np.float64) / 20))


def curve(points: Points, at: np.ndarray) -> np.ndarray:
    """The curve's value at frames `at`: straight lines between its points, level before the first and after the
    last; 0 without points."""
    if not points:
        return np.zeros(len(at))
    return np.interp(at, [f for f, _ in points], [v for _, v in points])


def panned(pan: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Left and right gains: equal power, 1 and 1 in the middle."""
    th = (np.clip(pan, -1, 1) + 1) * np.pi / 4
    return np.cos(th) * math.sqrt(2), np.sin(th) * math.sqrt(2)


class _Parts:
    """A track's parts as something rack.stream can read. `track()` gives the track as it is now."""
    channels = 2

    def __init__(self, track: Callable[[], Track | None], rate: int, n: int):
        self.track, self.rate, self.n = track, rate, n

    def __len__(self) -> int:
        return self.n

    def frames(self, a: int, b: int) -> np.ndarray:
        out = np.zeros((b - a, 2), np.float32)
        t = self.track()
        if t is None:
            return out
        parts = t.parts
        k = max(0, bisect.bisect_right(parts, a, key=lambda p: p.at) - 2)  # at most two sound at once
        for i in range(k, len(parts)):
            p = parts[i]
            if p.at >= b:
                break
            s, e = max(a, p.at), min(b, p.end)
            if s < e:
                out[s - a:e - a] += self._part(p, s, e, parts[i - 1] if i else None,
                                               parts[i + 1] if i + 1 < len(parts) else None)
        return out

    @staticmethod
    def _part(p: Part, s: int, e: int, before: Part | None, after: Part | None) -> np.ndarray:
        pieces, at = [], p.at
        for c in p.clips:
            x, y = max(s, at), min(e, at + c.length)
            if x < y:
                pieces.append(c.samples(x - at, y - at))
            at += c.length
            if at >= e:
                break
        x = pieces[0] if len(pieces) == 1 else np.concatenate(pieces)
        g: np.ndarray | None = None
        at = None
        # each end: a cross-fade where a neighbour overlaps, else the part's own fade
        cross_in = min(before.end, p.end) - p.at if before is not None else 0
        cross_out = p.end - max(after.at, p.at) if after is not None else 0
        for cross, own, edge, sign in ((cross_in, p.fade_in, p.at, 1), (cross_out, p.fade_out, p.end, -1)):
            n = cross if cross > 0 else own
            if n <= 0 or (s >= edge + n if sign > 0 else e <= edge - n):
                continue
            if at is None:
                at = np.arange(s, e, dtype=np.float64) + 0.5
            f = np.clip((at - edge) * sign / n, 0, 1)
            f = np.sin(f * np.pi / 2) if cross > 0 else f
            g = f if g is None else g * f
        level = float(gain(p.gain_db))
        if g is not None:
            x = x * (g * level).astype(np.float32)[:, None]
        elif level != 1.0:
            x = x * np.float32(level)
        return x if x.shape[1] == 2 else np.repeat(x, 2, axis=1)


class _Glide:
    """Fixed values that may change between blocks: each block goes from the last one's value to its own."""

    def __init__(self) -> None:
        self.last: float | None = None

    def over(self, value: float, n: int) -> np.ndarray | float:
        last, self.last = self.last, value
        if last is None or last == value:
            return value
        return last + (value - last) * (np.arange(1, n + 1) / n)


class _Sum:
    """Feeds added up in order, as something rack.stream can read: frames must be asked for one after the other."""
    channels = 2

    def __init__(self, rate: int, n: int, pull: Callable[[int, int], np.ndarray]):
        self.rate, self.n, self.pull = rate, n, pull

    def __len__(self) -> int:
        return self.n

    def frames(self, a: int, b: int) -> np.ndarray:
        return self.pull(a, b)


class _Strip:
    """One rack and fader: a track's, a bus's or the master's, asked for its output in order."""

    def __init__(self, source, rack: Callable[[], fxrack.Rack], fader: Callable[[], tuple[float, float, Points, Points]]):
        self.source, self.rack, self.fader = source, rack, fader
        self.chunks: Iterator[np.ndarray] | None = None
        self.held = np.zeros((0, 2), np.float32)
        self.level, self.side = _Glide(), _Glide()

    def pull(self, a: int, b: int) -> np.ndarray:
        if self.chunks is None:
            # to the end and past it, so a tail of effects can be asked for too
            self.chunks = fxrack.stream(self.source, a, 1 << 62, self.rack(), b - a, live=self.rack)
        have = [self.held]
        n = len(self.held)
        while n < b - a:
            have.append(next(self.chunks))
            n += len(have[-1])
        x = np.concatenate(have) if len(have) > 1 else self.held
        x, self.held = x[:b - a], x[b - a:]
        db, pan, db_curve, pan_curve = self.fader()
        level, side = self.level.over(float(gain(db)), b - a), self.side.over(pan, b - a)
        if not db_curve and not pan_curve and isinstance(level, float) and isinstance(side, (int, float)):
            if level == 0.0:
                return np.zeros_like(x)
            if side == 0:
                return x if level == 1.0 else x * np.float32(level)
        at = np.arange(a, b)
        if db_curve:
            level = level * gain(curve(db_curve, at))
        left, right = panned(np.broadcast_to(side + curve(pan_curve, at), b - a))
        return x * np.stack([level * left, level * right], axis=1).astype(np.float32)


class Mixer:
    """The mix of `view()` (a State, asked for before every block) in order from any frame. Has rate, channels, a
    length and frames(a, b) like a timeline, but only forwards: each call starts where the last one ended."""
    channels = 2

    def __init__(self, view: Callable[[], State], rate: int, threads: int = THREADS):
        self.view, self.rate = view, rate
        self.state = view()
        self.n = len(self.state)
        self.at: int | None = None
        self.pool = ThreadPoolExecutor(threads, "mix") if threads > 1 else None
        self.tracks: dict[int, _Strip] = {}
        self.buses: dict[int, _Strip] = {}
        self.ready: dict[int, np.ndarray] = {}
        self.master = _Strip(_Sum(rate, self.n, lambda a, b: self._into(0, a, b)), lambda: self.state.master_rack,
                             lambda: (self.state.master_db, 0.0, (), ()))

    def __len__(self) -> int:
        return self.n

    def close(self) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)
            self.pool = None

    def _track(self, tid: int) -> _Strip:
        def now() -> Track | None:
            return self.state.track(tid)

        def rack() -> fxrack.Rack:
            return t.rack if (t := now()) is not None else ()

        def fader() -> tuple[float, float, Points, Points]:
            t = now()
            if t is None or not self.state.heard(t):
                return -math.inf, 0.0, (), ()
            return t.volume_db, t.pan, t.volume_curve, t.pan_curve
        return _Strip(_Parts(now, self.rate, 1 << 62), rack, fader)

    def _bus(self, bid: int) -> _Strip:
        def fader() -> tuple[float, float, Points, Points]:
            b = self.state.bus(bid)
            return (-math.inf if b is None or b.mute else b.volume_db), 0.0, (), ()
        return _Strip(_Sum(self.rate, self.n, lambda a, b: self._into(bid, a, b)),
                      lambda: b.rack if (b := self.state.bus(bid)) is not None else (), fader)

    def _into(self, bid: int, a: int, b: int) -> np.ndarray:
        """What goes into a bus (0: the master) at frames a..b."""
        jobs = []
        for t in self.state.tracks:
            if t.bus == bid and (t.id in self.tracks or t.parts):
                jobs.append(self.tracks.setdefault(t.id, self._track(t.id)))
        if self.pool is not None and len(jobs) > 1:
            sounds = list(self.pool.map(lambda s: s.pull(a, b), jobs))
        else:
            sounds = [s.pull(a, b) for s in jobs]
        if bid == 0:
            sounds += [self.buses.setdefault(g.id, self._bus(g.id)).pull(a, b) for g in self.state.buses]
        out = np.zeros((b - a, 2), np.float32)
        for x in sounds:
            out += x
        return out

    def frames(self, a: int, b: int) -> np.ndarray:
        if self.at is not None and a != self.at:
            raise ValueError("a mix is read forwards")
        self.state = self.view()
        self.at = b
        return self.master.pull(a, b)


def mixdown(state: State, rate: int, scratch: Path, a: int = 0, b: int | None = None,
            progress: Callable[[float], None] | None = None, threads: int = THREADS) -> model.Source:
    """The mix of frames a..b as a new source."""
    b = len(state) if b is None else b
    m = Mixer(lambda: state, rate, threads)
    try:
        blocks = (m.frames(i, min(i + fxrack.CHUNK, b)) for i in range(a, b, fxrack.CHUNK))
        return model.record(blocks, b - a, rate, 2, scratch, progress)
    finally:
        m.close()


# ---- the file

def _beside(s: model.Source, folder: Path) -> Path:
    """A sound that exists only in the editor's scratch folder, as a 32-bit float WAV in `folder`: the one an earlier save
    wrote, or a new one, written whole before it gets its name (a full disk must not leave half a sound to be taken for it)."""
    size = 44 + len(s) * s.channels * 4
    name, k = Path(s.path).stem, 0
    while (file := folder / f"{name}{f' ({k})' if k else ''}.wav").exists():
        if file.stat().st_size == size:
            return file
        k += 1
    part = folder / f"{name}.{os.getpid()}.part"
    try:
        model.save_wav(model.Timeline(s), part, -32)
        os.replace(part, file)
    finally:
        part.unlink(missing_ok=True)
    return file


def save(session: Session, path: Path, scratch: Path) -> None:
    """Writes the session as JSON (UTF-8):

    - "latheport_session": 1 (the format's number), "rate": frames a second; every place and length is in frames;
    - "sounds": the files used: {"file": the path, relative to the session file where it can be, "rate", "channels",
      "frames"}. Sound that exists only in the editor's `scratch` folder (made by an effect or recorded) is first
      written beside the session, in "<name> sounds", as 32-bit float WAV;
    - "tracks": {"name", "volume_db", "pan", "mute", "solo", "bus": a bus's number counted from 0 or null for the
      master, "volume_curve" and "pan_curve": [[frame, value], ...], "rack": effects in order, each with its "kind",
      "parts": [{"at", "gain_db", "fade_in", "fade_out", "name", "clips": [{"sound": number in "sounds", "start",
      "length", "gain", "ramps": [[from, to], ...]}]}]};
    - "buses": {"name", "volume_db", "mute", "rack"}; "master": {"volume_db", "rack"}.

    The file is written beside its name and then put in place, so a failure leaves the old one."""
    path = Path(path)
    sounds: dict[int, int] = {}
    rows: list[dict] = []

    def sound(s: model.Source) -> int:
        if id(s) not in sounds:
            file = s.path
            if scratch.resolve() in Path(file).resolve().parents:
                folder = path.with_name(path.stem + " sounds")
                folder.mkdir(exist_ok=True)
                file = _beside(s, folder)
            try:
                shown = Path(os.path.relpath(file, path.parent)).as_posix()
            except ValueError:  # another drive
                shown = str(file)
            sounds[id(s)] = len(rows)
            rows.append({"file": shown, "rate": s.rate, "channels": s.channels, "frames": len(s)})
        return sounds[id(s)]

    st = session.state
    number = {b.id: k for k, b in enumerate(st.buses)}
    tracks = [{"name": t.name, "volume_db": t.volume_db, "pan": t.pan, "mute": t.mute, "solo": t.solo,
               "bus": number.get(t.bus), "volume_curve": t.volume_curve, "pan_curve": t.pan_curve,
               "rack": fxrack.to_data(t.rack),
               "parts": [{"at": p.at, "gain_db": p.gain_db, "fade_in": p.fade_in, "fade_out": p.fade_out,
                          "name": p.name,
                          "clips": [{"sound": sound(c.source), "start": c.start, "length": c.length, "gain": c.gain,
                                     "ramps": c.ramps} for c in p.clips]} for p in t.parts]} for t in st.tracks]
    data = {"latheport_session": 1, "rate": session.rate, "sounds": rows, "tracks": tracks,
            "buses": [{"name": b.name, "volume_db": b.volume_db, "mute": b.mute, "rack": fxrack.to_data(b.rack)}
                      for b in st.buses],
            "master": {"volume_db": st.master_db, "rack": fxrack.to_data(st.master_rack)}}
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    try:
        part.write_text(json.dumps(data, indent=1, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def load(path: Path, scratch: Path, progress: Callable[[float], None] | None = None) -> Session:
    """Opens a session file. Raises ValueError, saying why, when it isn't one, when a sound is missing, or when a
    sound is no longer the one it was made with."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        version = data["latheport_session"]
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"{path.name} isn't a Latheport session") from e
    if version != 1:
        raise ValueError(f"{path.name} was made by a newer Latheport")
    try:
        files = [path.parent / s["file"] for s in data["sounds"]]
        missing = [f.name for f in files if not f.is_file()]
        if missing:
            raise ValueError("missing: " + ", ".join(missing))
        sources = []
        for k, (f, s) in enumerate(zip(files, data["sounds"], strict=True)):
            src = model.open_source(f, scratch)
            if (src.rate, src.channels) != (s["rate"], s["channels"]) or len(src) < s["frames"]:
                raise ValueError(f"{f.name} is another sound now")
            sources.append(src)
            if progress:
                progress((k + 1) / len(files))
        buses = tuple(Bus(b["name"], float(b["volume_db"]), bool(b["mute"]), fxrack.from_data(b["rack"])) for b in data["buses"])
        tracks = []
        for t in data["tracks"]:
            parts = []
            for p in t["parts"]:
                clips = []
                for c in p["clips"]:
                    src = sources[c["sound"]]
                    start, length = int(c["start"]), int(c["length"])
                    if start < 0 or length <= 0 or start + length > len(src) or c["sound"] < 0:
                        raise ValueError("a part goes past the end of its sound")
                    clips.append(model.Clip(src, start, length, float(c["gain"]),
                                            tuple((float(g0), float(g1)) for g0, g1 in c["ramps"])))
                parts.append(Part(int(p["at"]), tuple(clips), float(p["gain_db"]), int(p["fade_in"]),
                                  int(p["fade_out"]), str(p["name"])))
            bus = buses[t["bus"]].id if t["bus"] is not None else 0
            tracks.append(Track(str(t["name"]), tidy(parts), float(t["volume_db"]), float(t["pan"]), bool(t["mute"]),
                                bool(t["solo"]), _points(t["volume_curve"]), _points(t["pan_curve"]),
                                fxrack.from_data(t["rack"]), bus))
        m = data["master"]
        return Session(int(data["rate"]), State(tuple(tracks), buses, float(m["volume_db"]), fxrack.from_data(m["rack"])))
    except (KeyError, TypeError, IndexError, AttributeError) as e:
        raise ValueError(f"{path.name} is damaged") from e


def _points(rows: list) -> Points:
    return tuple(sorted((int(f), float(v)) for f, v in rows))
