"""The sound editor's effects rack: an equaliser, a compressor, a limiter and the rest (effects.py) after the edits,
heard while playing and written by Save.

- A `Rack` is a tuple of settings (`EQ`, `Compress`, `Limit`...: an `Effect` each), each frozen, so a rack is a value: the window builds
  a new one on every change and hands it to playback, which picks it up at its next chunk.
- A `Chain` is a rack's working filters. `update(rack)` changes their settings in place, keeping the state (the
  biquads' memory, the compressor's gain), so moving a knob while playing never clicks. An effect that is off is
  skipped and starts clean when it comes back on.
- `stream(tl, a, b, rack)` gives the rack's output for timeline frames a..b in chunks. The filters remember the past,
  so it starts `Chain.preroll()` frames before `a` (the time their memory takes to fade below a ten-millionth, read
  off the poles and time constants) and drops that part; and the limiter looks ahead, so the stream reads
  `latency` frames past `b` (silence past the end) and drops the first `latency` frames of output. Played from any
  point, the sound is then the same as a render of the whole file, to 1e-6.
- The rack runs on the timeline's output, not inside the clips: a cut through a filtered passage keeps the filter
  running across the join, as it would on tape.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field

import numpy as np

from . import eq, fast

CHUNK = 1 << 16  # frames per step when rendering (playback uses its own, smaller chunks)
SETTLE = math.log(1e7)  # time constants for a memory to fade below 1e-7
MAX_PREROLL_S = 30.0


class Effect:
    """Settings of one effect, a frozen dataclass with at least `on`. What it can do with them:"""
    on: bool

    def unit(self, rate: int):
        """The working filter: process(x) takes (frames, channels) float64, which it may change, and gives as many;
        `latency` is by how many frames it is late (0 when it has none)."""
        raise NotImplementedError

    def tune(self, unit, was: Effect, rate: int) -> bool:
        """Gives a working unit these settings in place of `was`, keeping its memory; False: it can't."""
        return False

    def settle(self, rate: int) -> float:
        """How many frames its memory lasts."""
        return 0.0


def _usable(rate: int, band: eq.Band) -> eq.Band:
    """A band whose frequency is moved under half the rate (a 16 kHz shelf on an 8 kHz file can't be made)."""
    top = rate / 2 * 0.95
    return band if band.freq < top else eq.Band(band.kind, top, band.gain_db, band.q, band.bw, band.slope, band.enabled)


def _frames(rate: int, ms: float) -> float:
    return SETTLE * ms / 1000.0 * rate


def filters(rate: int, bands: tuple[eq.Band, ...]):
    return fast.equaliser(rate, [_usable(rate, b) for b in bands])


def settling(rate: int, bands: tuple[eq.Band, ...]) -> float:
    """Frames the filters' memory lasts."""
    n = 0.0
    for band in bands:
        band = _usable(rate, band)
        _, a = eq.coefficients(band.kind, rate, band.freq, band.gain_db, band.q, band.bw, band.slope)
        r = float(np.max(np.abs(np.roots(a))))  # the slowest pole: its memory shrinks by r a sample
        n += MAX_PREROLL_S * rate if r >= 1.0 else SETTLE / -math.log(max(r, 1e-300))
    return n


def retune(unit, was: tuple[eq.Band, ...], bands: tuple[eq.Band, ...], rate: int) -> bool:
    if len(was) != len(bands):
        return False
    for k, band in enumerate(bands):
        if band != was[k]:
            unit.set_band(k, _usable(rate, band))
    return True


@dataclass(frozen=True)
class EQ(Effect):
    bands: tuple[eq.Band, ...] = field(default_factory=lambda: (
        eq.Band("lowshelf", 100.0, 0.0), eq.Band("peaking", 400.0, 0.0, q=1.0),
        eq.Band("peaking", 2500.0, 0.0, q=1.0), eq.Band("highshelf", 8000.0, 0.0)))
    on: bool = True

    def unit(self, rate):
        return filters(rate, self.bands)

    def tune(self, unit, was, rate):
        return retune(unit, was.bands, self.bands, rate)

    def settle(self, rate):
        return settling(rate, self.bands)


@dataclass(frozen=True)
class Compress(Effect):
    threshold_db: float = -18.0
    ratio: float = 4.0
    knee_db: float = 6.0
    attack_ms: float = 10.0
    release_ms: float = 100.0
    makeup_db: float = 0.0
    on: bool = True

    def unit(self, rate):
        return fast.compressor(rate, self.threshold_db, self.ratio, self.knee_db, self.attack_ms, self.release_ms,
                               self.makeup_db)

    def tune(self, unit, was, rate):
        for name in ("threshold_db", "ratio", "knee_db", "attack_ms", "release_ms", "makeup_db"):
            setattr(unit, name, getattr(self, name))
        return True

    def settle(self, rate):
        return _frames(rate, self.attack_ms + self.release_ms)


@dataclass(frozen=True)
class Limit(Effect):
    ceiling_db: float = -1.0
    lookahead_ms: float = 2.0
    release_ms: float = 50.0
    on: bool = True

    def unit(self, rate):
        return fast.limiter(rate, self.ceiling_db, self.lookahead_ms, self.release_ms)

    def tune(self, unit, was, rate):
        unit.ceiling_db, unit.release_ms = self.ceiling_db, self.release_ms
        return self.lookahead_ms == was.lookahead_ms  # a new delay: a new limiter

    def settle(self, rate):
        return 2 * round(self.lookahead_ms / 1000.0 * rate) + 1 + _frames(rate, self.release_ms)


Rack = tuple[Effect, ...]
KINDS: dict[str, type[Effect]] = {"eq": EQ, "compressor": Compress, "limiter": Limit}  # effects.py adds its own


def to_data(rack: Rack) -> list[dict]:
    """The rack as plain data for a file: its effects in order, {"kind", every setting}."""
    names = {v: k for k, v in KINDS.items()}
    return [{"kind": names[type(fx)], **asdict(fx)} for fx in rack]


# how far each number may go in a file, which can come from anywhere (a delay of a year would take all memory)
LIMITS = {"threshold_db": (-120, 0), "ratio": (1, 100), "knee_db": (0, 60), "attack_ms": (0, 5000), "release_ms": (0, 10000),
          "makeup_db": (-60, 60), "ceiling_db": (-60, 0), "lookahead_ms": (0, 100), "range_db": (-200, 0), "hold_ms": (0, 10000),
          "freq": (1, 100000), "time_ms": (0, 5000), "feedback": (0, 99), "level_db": (-120, 24), "high_hz": (20, 100000),
          "decay_s": (0.05, 30), "damping": (0, 100), "before_ms": (0, 1000), "gain_db": (-120, 60), "balance": (-100, 100),
          "width": (0, 400), "q": (0.01, 1000), "bw": (0.01, 20), "slope": (0.01, 20)}
MOST = 32  # effects in a rack, bands in an equaliser


def _checked(row: dict) -> dict:
    for name, v in row.items():
        if name in LIMITS and v is not None:
            low, high = LIMITS[name]
            if isinstance(v, bool) or not low <= v <= high:
                raise ValueError(f"an effect's {name} can't be {v}")
    return row


def from_data(rows: list[dict]) -> Rack:
    """The rack `to_data` wrote. KeyError, TypeError or ValueError when it isn't one."""
    out = []
    if len(rows) > MOST:
        raise ValueError("a rack can't hold so many effects")
    for row in rows:
        row = dict(row)
        kind = KINDS[row.pop("kind")]
        if "bands" in row:
            if len(row["bands"]) > MOST:
                raise ValueError("an equaliser can't hold so many bands")
            row["bands"] = tuple(eq.Band(**_checked(b)) for b in row["bands"])
            if any(b.kind not in eq.KINDS for b in row["bands"]):
                raise ValueError("an equaliser's band is of no known kind")
        if "gains" in row:
            row["gains"] = tuple(_checked({"gain_db": g})["gain_db"] for g in row["gains"])
            if len(row["gains"]) != len(kind().gains):
                raise ValueError("a graphic equaliser has ten bands")
        if not all(isinstance(row.get(n, True), bool) for n in ("on", "ping_pong", "swap", "turn_left", "turn_right")):
            raise TypeError("a switch is on or off")
        out.append(kind(**{k: tuple(v) if isinstance(v, list) else v for k, v in _checked(row).items()}))
    return tuple(out)


def active(rack: Rack) -> bool:
    return any(fx.on for fx in rack)


class Chain:
    """A rack's filters, with their memory."""

    def __init__(self, rate: int, rack: Rack = ()):
        self.rate = rate
        self.rack: Rack = ()
        self._units: list = []
        self.update(rack)

    def update(self, rack: Rack) -> None:
        """Takes the new settings, keeping the memory of every effect that was there and stays on, also
        when others are put in, taken out or moved around it."""
        working: dict[type, list] = {}  # the first equaliser now stays the first one before, and so on
        for fx, unit in zip(self.rack, self._units, strict=True):
            working.setdefault(type(fx), []).append((fx, unit))
        units = []
        for fx in rack:
            was, unit = working[type(fx)].pop(0) if working.get(type(fx)) else (None, None)
            if not fx.on:
                unit = None
            elif unit is None or fx != was and not fx.tune(unit, was, self.rate):
                unit = fx.unit(self.rate)
            units.append(unit)
        self.rack, self._units = rack, units

    @property
    def latency(self) -> int:
        return sum(getattr(u, "latency", 0) for u in self._units)

    def preroll(self) -> int:
        """Frames to run before the first one wanted, so the filters' memory is as if they had run from the start."""
        n = sum(fx.settle(self.rate) for fx in self.rack if fx.on)
        return int(min(math.ceil(n), MAX_PREROLL_S * self.rate))

    def process(self, x: np.ndarray) -> np.ndarray:
        """(frames, channels) float32 in, the same out, delayed by `latency` frames. A sample that isn't a number
        (a damaged float file) counts as silence: in a filter's memory it would silence everything after it."""
        if not any(u is not None for u in self._units):
            return x
        y = np.array(x, np.float64, order="C")
        if not np.isfinite(y).all():
            y[~np.isfinite(y)] = 0.0
        for u in self._units:
            if u is not None:
                y = u.process(y)
        return y.astype(np.float32)


def stream(tl, a: int, b: int, rack: Rack, chunk: int = CHUNK,
           live: Callable[[], Rack] | None = None) -> Iterator[np.ndarray]:
    """Timeline frames a..b through `rack`, as float32 chunks of at most `chunk` frames. `live`, when given, is asked
    for the current rack before every chunk (playback: a knob moved is heard at once)."""
    if not active(rack) and live is None:
        for i in range(a, b, chunk):
            yield tl.frames(i, min(i + chunk, b))
        return
    chain = Chain(tl.rate, rack)
    lat = chain.latency
    pos = max(0, a - chain.preroll())
    drop = a - pos + lat
    n = len(tl)
    while pos < b + lat:
        if live is not None:
            now = live()
            if now is not chain.rack:
                chain.update(now)
        j = min(pos + chunk, b + lat)
        x = tl.frames(pos, min(j, n)) if pos < n else np.zeros((0, tl.channels), np.float32)
        if len(x) < j - pos:
            x = np.concatenate([x, np.zeros((j - pos - len(x), tl.channels), np.float32)])
        y = chain.process(x)
        pos = j
        if drop >= len(y):
            drop -= len(y)
            continue
        y = y[drop:]
        drop = 0
        yield y
