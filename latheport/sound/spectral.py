"""The sound editor by time and pitch: the spectral picture, and changes to a box of it (a cough, a phone ringing
under speech) that leave everything outside the box as it was.

- `picture(tl, start, per, columns, rows)`: the level in dB (0 = a full-scale sine) of each pitch row at each screen
  column, for what is on screen only: one or two FFTs a column, however long the sound is. Rows are on a
  logarithmic scale from LOW_HZ to half the rate, as pitch is heard.
- `change(tl, a, b, lo, hi, gain, scratch)`: frames a..b between lo and hi Hz times `gain`, or, with gain None,
  healed: each piece of the box is brought down to the level its surroundings have at that pitch just before and
  after the box, never up. Returns the part of the timeline that changed and its new sound (a Source).

How a change is made: overlapping frames (a Hann window twice, 75 % overlap) are transformed, the difference the
change makes is transformed back, and that difference is added to the sound. So a frame the box doesn't touch adds
exactly nothing: outside a..b and the width of one window, the samples are the same bits.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import model

LOW_HZ = 30.0
FLOOR_DB = -120.0
NEAR = 24  # frames of surroundings looked at on each side when healing
BLOCK = 256  # transforms at a time
THREADS = 8


def rows_hz(rows: int, rate: int) -> np.ndarray:
    """The pitch of each row's middle, from the bottom up."""
    top = rate / 2
    return LOW_HZ * (top / LOW_HZ) ** ((np.arange(rows) + 0.5) / rows)


def hz_at(y: float, rate: int) -> float:
    """The pitch at `y`, 0 at the bottom of a lane and 1 at its top."""
    return LOW_HZ * (rate / 2 / LOW_HZ) ** min(max(y, 0.0), 1.0)


def y_of(hz: float, rate: int) -> float:
    return float(np.log(max(hz, LOW_HZ) / LOW_HZ) / np.log(rate / 2 / LOW_HZ))


def window_size(rate: int, per: float) -> int:
    """Frames in a transform: about 85 ms seen from afar (fine in pitch), shorter zoomed in (fine in time)."""
    ms = 85 if per > rate / 2000 else 43 if per > rate / 8000 else 21
    return 1 << round(np.log2(rate * ms / 1000))


class Reader:
    """Windows of a timeline's samples by their first frame, quickly however many clips there are."""

    def __init__(self, tl: model.Timeline):
        self.tl = tl
        self.ends = np.cumsum([c.length for c in tl.clips], dtype=np.int64) if tl.clips else np.zeros(0, np.int64)

    def window(self, at: int, size: int) -> np.ndarray:
        """(size, channels) float32; silence before the start and past the end."""
        out = np.zeros((size, self.tl.channels), np.float32)
        n = len(self.ends) and int(self.ends[-1])
        a, b = max(at, 0), min(at + size, n)
        k = int(np.searchsorted(self.ends, a, "right"))
        while a < b:
            c = self.tl.clips[k]
            first = int(self.ends[k]) - c.length
            e = min(b, int(self.ends[k]))
            out[a - at:e - at] = c.samples(a - first, e - first)
            a, k = e, k + 1
        return out


def picture(tl: model.Timeline, start: float, per: float, columns: int, rows: int,
            stop: Callable[[], bool] = lambda: False) -> np.ndarray | None:
    """(channels, rows, columns) float32 dB, row 0 at the top; columns past the end hold FLOOR_DB. None when `stop`
    says the picture is no longer wanted."""
    size = window_size(tl.rate, per)
    win = np.hanning(size + 1)[:-1].astype(np.float32)
    win *= 2 / win.sum()  # a full-scale sine reads 1
    looks = 2 if per > size else 1  # seen from afar, two looks a column and the louder one
    at = (start + (np.arange(columns * looks) + 0.5) * per / looks).astype(np.int64) - size // 2
    hz = rows_hz(rows, tl.rate)[::-1] * size / tl.rate  # in transform bins
    lo = np.floor(hz).astype(int)
    part = (hz - lo).astype(np.float32)
    # a row that spans several bins (high pitches) shows the loudest of them
    edge = np.append(hz * (hz[0] / hz[1]) ** 0.5, hz[-1] * (hz[1] / hz[0]) ** 0.5) if rows > 1 else np.array([size / 2, 0])
    top = np.minimum(np.floor(edge[:-1]).astype(int), size // 2)
    bottom = np.ceil(edge[1:]).astype(int)
    wide = np.flatnonzero(top - bottom >= 1)
    out = np.full((tl.channels, rows, columns * looks), FLOOR_DB, np.float32)
    reader, n = Reader(tl), len(tl)

    def work(i: int) -> None:
        if stop():
            return
        ks = range(i, min(i + BLOCK, len(at)))
        x = np.stack([reader.window(int(at[k]), size) for k in ks])  # (k, size, channels)
        x *= win[None, :, None]
        m = np.abs(np.fft.rfft(x.transpose(0, 2, 1), axis=2)).astype(np.float32)  # (k, channels, bins)
        v = m[:, :, np.minimum(lo, size // 2)] * (1 - part) + m[:, :, np.minimum(lo + 1, size // 2)] * part
        for r in wide:
            v[:, :, r] = m[:, :, bottom[r]:top[r] + 1].max(axis=2)
        db = 20 * np.log10(np.maximum(v, 10 ** (FLOOR_DB / 20)))
        out[:, :, i:i + len(ks)] = db.transpose(1, 2, 0)

    with ThreadPoolExecutor(THREADS) as pool:
        list(pool.map(work, range(0, len(at), BLOCK)))
    if stop():
        return None
    if looks == 2:
        out = np.maximum(out[:, :, ::2], out[:, :, 1::2])
    past = (start + np.arange(columns) * per) >= n
    out[:, :, past] = FLOOR_DB
    return out


def _in_order(work: Callable[[int], np.ndarray], count: int) -> Iterator[np.ndarray]:
    """work(0), work(1)... made on THREADS threads and given in order, with few waiting (flat memory)."""
    with ThreadPoolExecutor(THREADS) as pool:
        waiting: deque[Future[np.ndarray]] = deque()
        try:
            for i in range(count):
                waiting.append(pool.submit(work, i))
                if len(waiting) >= THREADS + 2:
                    yield waiting.popleft().result()
            while waiting:
                yield waiting.popleft().result()
        finally:
            for f in waiting:
                f.cancel()


def _level(reader: Reader, first: int, count: int, size: int, hop: int, win: np.ndarray) -> np.ndarray:
    """Mean power (channels, bins) of `count` windows from frame `first` on, smoothed over 3 pitches."""
    x = np.stack([reader.window(first + k * hop, size) for k in range(count)]) * win[None, :, None]
    p = (np.abs(np.fft.rfft(x, axis=1)) ** 2).mean(axis=0).T.astype(np.float64)
    q = np.pad(p, ((0, 0), (1, 1)), "edge")
    return (q[:, :-2] + q[:, 1:-1] + q[:, 2:]) / 3


def reshape(tl: model.Timeline, a: int, b: int, size: int, more: int, gains: Callable[[np.ndarray, np.ndarray], np.ndarray],
            scratch: Path, progress: Callable[[float], None] | None = None,
            used: slice = slice(None)) -> tuple[int, int, model.Source]:
    """Frames a..b with every transform of `size` frames multiplied by gains(f, at): f is (windows + 2 * more, channels,
    bins), the `used` bins of a run of windows with `more` extra on each side to look at, and at the middle frame of
    each window proper; the answer is (windows, channels, bins) or fits it. Returns (first, last, sound): what to put
    in place of timeline frames first..last, a..b and 5 ms on each side over which the change comes and goes."""
    n, rate = len(tl), tl.rate
    hop, ramp = size // 4, round(rate * 0.005)
    first, last = max(0, a - ramp), min(n, b + ramp)
    win = np.hanning(size + 1)[:-1].astype(np.float32)
    reader = Reader(tl)
    start = first - size + hop  # the first window that reaches `first`
    count = -(-(last - start) // hop)

    def work(i: int) -> np.ndarray:
        """What windows i * BLOCK... add to the sound."""
        ks = np.arange(i * BLOCK, min((i + 1) * BLOCK, count))
        lo, hi = int(ks[0]) - more, int(ks[-1]) + 1 + more
        run = reader.window(start + lo * hop, (hi - lo - 1) * hop + size)
        x = np.lib.stride_tricks.sliding_window_view(run, size, axis=0)[::hop] * win  # (windows, channels, size)
        f = np.fft.rfft(x, axis=2)[:, :, used]
        g = gains(f, start + ks * hop + size // 2)
        full = np.zeros((len(ks), tl.channels, size // 2 + 1), np.complex64)
        full[:, :, used] = f[more:len(f) - more] * (g - 1)
        y = np.fft.irfft(full, size, axis=2).astype(np.float32) * (win / 1.5)  # Hann twice at 75 % adds up to 1.5
        out = np.zeros((len(ks) * hop + size - hop, tl.channels), np.float32)
        for k in range(len(ks)):
            out[k * hop:k * hop + size] += y[k].T
        return out

    def blocks() -> Iterator[np.ndarray]:
        at, tail = start, np.zeros((size - hop, tl.channels), np.float32)
        for d in _in_order(work, -(-count // BLOCK)):
            d[:size - hop] += tail
            keep, tail = d[:-(size - hop)], d[-(size - hop):].copy()
            for piece in (keep, tail) if at + len(keep) + len(tail) >= last and at + len(keep) < last else (keep,):
                s, e = max(at, first), min(at + len(piece), last)
                if s < e:
                    t = np.arange(s, e)
                    fade = np.clip(np.minimum((t - a + ramp + 1) / (ramp + 1), (b + ramp - t) / (ramp + 1)), 0, 1)
                    yield tl.frames(s, e) + piece[s - at:e - at] * fade.astype(np.float32)[:, None]
                at += len(piece)

    return first, last, model.record(blocks(), last - first, rate, tl.channels, scratch, progress)


def change(tl: model.Timeline, a: int, b: int, lo: float, hi: float, gain: float | None, scratch: Path,
           progress: Callable[[float], None] | None = None) -> tuple[int, int, model.Source]:
    """See the top of this file. Returns what `reshape` does."""
    n, rate = len(tl), tl.rate
    a, b = max(0, a), min(n, b)
    if a >= b or not 0 <= lo < hi:
        raise ValueError("an empty box")
    size = 1 << round(np.log2(rate * 0.043))
    hop = size // 4
    bins = np.arange(size // 2 + 1) * rate / size
    # the box's edges in pitch fade over one transform bin
    inside = np.clip(np.minimum(bins - lo, hi - bins) / (rate / size) + 1, 0, 1).astype(np.float32)
    used = np.flatnonzero(inside)
    used = slice(used[0], used[-1] + 1) if len(used) else slice(0, 1)
    inside = inside[used]
    if gain is not None:
        g = 1 + (np.float32(gain) - 1) * inside
        return reshape(tl, a, b, size, 0, lambda f, at: g, scratch, progress, used)
    win = np.hanning(size + 1)[:-1].astype(np.float32)
    reader = Reader(tl)
    near = [min(NEAR, max(0, (room - size) // hop + 1)) for room in (a, n - b)]
    before = _level(reader, a - size - (near[0] - 1) * hop, near[0], size, hop, win)[:, used] if near[0] else None
    after = _level(reader, b, near[1], size, hop, win)[:, used] if near[1] else None
    if before is None and after is None:
        raise ValueError("there is no sound around the box to match")
    before, after = (after if before is None else before), (before if after is None else after)

    def heal(f: np.ndarray, at: np.ndarray) -> np.ndarray:
        p = (f.real ** 2 + f.imag ** 2).astype(np.float64)
        p = (p[:-2] + p[1:-1] + p[2:]) / 3
        q = np.pad(p, ((0, 0), (0, 0), (1, 1)), "edge")
        p = (q[:, :, :-2] + q[:, :, 1:-1] + q[:, :, 2:]) / 3
        w = np.clip((at - a) / (b - a), 0, 1)[:, None, None]
        over = p / np.maximum(before * (1 - w) + after * w, 1e-20)
        # as loud as around it, give or take the wobble of noise: left alone; clearly louder: brought down
        t = np.clip((over - 1.6) / 1.4, 0, 1)
        g = np.sqrt((1 - t) + t / np.maximum(over, 1.6))
        return 1 + (g - 1).astype(np.float32) * inside

    return reshape(tl, a, b, size, 1, heal, scratch, progress, used)
