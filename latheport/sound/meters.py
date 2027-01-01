"""The sound editor's loudness readings for a timeline of any length, memory flat: integrated loudness, maximum
momentary and short-term loudness, loudness range, true peak and sample peak (ITU-R BS.1770-5, EBU Tech 3341 and
3342), numpy only.

`measure` cuts the sound into pieces and measures them on threads, as loudness.integrated does (K-weighting is
loudness.py's, so the integrated figure is the same). Each piece also reads the 3 s before it (and the filter's
pre-roll before that), so every 400 ms and 3 s window that ends inside the piece is whole there, however many pieces
it straddles; a piece reports the maxima of its windows (every sample position, so a burst between two 100 ms steps
is not missed), the block and short-term powers listed every 100 ms (a few numbers a second, joined in order for the
gates and the loudness range), and its peaks. The true peak is BS.1770-5 annex 2's 4x oversampling with its 48 tap
filter; a piece reads the 11 frames before it, so the filter sees the sound across the join. `of_timeline` runs the
effects rack first when one is on (the rack is read in order, so one thread reads and the others measure). `Live` is
the same measuring a chunk at a time, for a level meter while playing.
"""

from __future__ import annotations

import os
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from . import loudness
from . import rack as fxrack

SHORT_S = 3.0
RANGE_GATE = -20.0  # Tech 3342: relative gate for the loudness range, LU under the mean
PIECE = 1 << 20  # frames per piece
MAX_THREADS = 8
TAIL = 11  # frames the 12 tap phases of the true peak filter look back

# BS.1770-5 annex 2: the 48 tap interpolating filter as the document's table (phase 0, 1, 2, 3 across), read row by
# row; rows 7 to 12 mirror rows 6 to 1
_ROWS = (
    (0.0017089843750, -0.0291748046875, -0.0189208984375, -0.0083007812500),
    (0.0109863281250, 0.0292968750000, 0.0330810546875, 0.0148925781250),
    (-0.0196533203125, -0.0517578125000, -0.0582275390625, -0.0266113281250),
    (0.0332031250000, 0.0891113281250, 0.1015625000000, 0.0476074218750),
    (-0.0594482421875, -0.1665039062500, -0.2003173828125, -0.1022949218750),
    (0.1373291015625, 0.4650878906250, 0.7797851562500, 0.9721679687500),
)
TRUE_PEAK_FIR = np.array(_ROWS + tuple(r[::-1] for r in _ROWS[::-1])).reshape(-1)
PHASES = TRUE_PEAK_FIR.reshape(12, 4)
REACH = float(np.abs(PHASES).sum(axis=0).max())  # no sample of height 1 gives a 4x value over this


@dataclass(frozen=True)
class Readings:
    """What a sound reads; None where it can't be given (silence, or shorter than the window)."""
    integrated: float | None  # LUFS
    momentary_max: float | None  # LUFS, 400 ms
    short_term_max: float | None  # LUFS, 3 s
    range_lu: float | None  # LU
    true_peak: float | None  # dBTP
    sample_peak: float | None  # dBFS


def _db(peak: float) -> float | None:
    return float(20 * np.log10(peak)) if peak > 0 else None


def _lufs(power):
    return loudness.lufs(power)


def _finite(v) -> float | None:
    v = float(v)
    return v if np.isfinite(v) else None


def _peak_amplitude(z: np.ndarray) -> float:
    """Largest 4x oversampled value for the frames after the first TAIL rows of z (rows, channels), float64."""
    best = 0.0
    for c in range(z.shape[1]):
        col = np.ascontiguousarray(z[:, c])
        for phase in range(4):
            y = np.convolve(col, PHASES[:, phase], "valid")
            best = max(best, float(y.max()), float(-y.min()))
    return best


@dataclass
class _Part:
    momentary: float  # largest 400 ms window sum, -1 when the piece has none
    short: float
    blocks: np.ndarray  # mean power of the 400 ms blocks ending in the piece, every 100 ms
    shorts: np.ndarray  # the same for 3 s
    sample: float
    true: float


class _Plan:
    """What a measurement of n frames needs, and how one piece of it is measured and the pieces put together."""

    def __init__(self, n: int, rate: int, channels: int):
        self.n, self.rate, self.channels = n, rate, channels
        self.size, self.step = round(loudness.BLOCK_S * rate), round(loudness.STEP_S * rate)
        self.long = round(SHORT_S * rate)
        self.h = loudness.response(rate)
        self.pre = len(self.h) - 1
        self.w = loudness.weights(channels)
        self.used = self.w > 0
        self.history = self.long + self.pre  # frames a piece may read before its own start

    def piece(self, read: Callable[[int, int], np.ndarray], p0: int, p1: int) -> _Part:
        size, long, pre = self.size, self.long, self.pre
        lo = max(0, p0 - long)
        a = max(0, lo - pre)
        x = read(a, p1)
        # peaks of p0..p1, the true peak with the 11 frames before and (at the end) after
        sample = float(max(x[p0 - a:].max(), -x[p0 - a:].min()))
        q = max(0, p0 - TAIL)
        z = x[q - a:].astype(np.float64)
        z = np.concatenate([np.zeros((TAIL - (p0 - q), z.shape[1])), z,
                            np.zeros((TAIL if p1 == self.n else 0, z.shape[1]))])
        true = _peak_amplitude(z)
        momentary, short = -1.0, -1.0
        blocks = shorts = np.zeros(0)
        if self.n >= size:
            if self.used.any():
                xs = x[:, self.used]
                if lo - pre < 0:
                    xs = np.concatenate([np.zeros((pre - lo, xs.shape[1]), xs.dtype), xs])
                y = loudness.kweight(xs, self.h)[pre:]
                power = (y * y) @ self.w[self.used]
            else:  # only the LFE: nothing is heard
                power = np.zeros(p1 - lo)
            cum = np.concatenate([[0.0], np.cumsum(power)])  # cum[j]: power of lo..lo+j
            momentary, blocks = self._windows(cum, lo, p0, p1, size)
            if self.n >= long:
                short, shorts = self._windows(cum, lo, p0, p1, long)
        return _Part(momentary, short, blocks, shorts, sample, true)

    def _windows(self, cum: np.ndarray, lo: int, p0: int, p1: int, length: int) -> tuple[float, np.ndarray]:
        """(largest sum over every window of `length` ending in p0+1..p1, mean power of those on the 100 ms grid)."""
        top = -1.0
        first = max(p0 + 1, length)
        if first <= p1:
            sums = cum[first - lo:p1 - lo + 1] - cum[first - lo - length:p1 - lo + 1 - length]
            top = float(sums.max())
        k0 = max(0, -(-(p0 + 1 - length) // self.step))
        k1 = (p1 - length) // self.step
        if k1 < k0:
            return top, np.zeros(0)
        ends = np.arange(k0, k1 + 1, dtype=np.int64) * self.step + length - lo
        return top, (cum[ends] - cum[ends - length]) / length

    def join(self, parts: list[_Part]) -> Readings:
        sample = max((p.sample for p in parts), default=0.0)
        true = max([sample] + [p.true for p in parts])  # the filter can read a peak that is on a sample low
        out = {"true_peak": _db(true), "sample_peak": _db(sample)}
        top = max((p.momentary for p in parts), default=-1.0)
        out["momentary_max"] = _finite(_lufs(top / self.size)) if top >= 0 else None
        top = max((p.short for p in parts), default=-1.0)
        out["short_term_max"] = _finite(_lufs(top / self.long)) if top >= 0 else None
        out["integrated"] = self._integrated(np.concatenate([p.blocks for p in parts]) if parts else np.zeros(0))
        out["range_lu"] = self._range(np.concatenate([p.shorts for p in parts]) if parts else np.zeros(0))
        return Readings(**out)

    @staticmethod
    def _integrated(block: np.ndarray) -> float | None:
        block = np.maximum(block, 0.0)
        keep = block[_lufs(block) > loudness.ABSOLUTE_GATE]
        if not len(keep):
            return None
        keep = keep[_lufs(keep) > _lufs(keep.mean()) + loudness.RELATIVE_GATE]
        return _finite(_lufs(keep.mean())) if len(keep) else None

    @staticmethod
    def _range(short: np.ndarray) -> float | None:
        short = np.maximum(short, 0.0)
        s = short[_lufs(short) >= loudness.ABSOLUTE_GATE]
        if not len(s):
            return None
        s = np.sort(_lufs(s[_lufs(s) >= _lufs(s.mean()) + RANGE_GATE]))
        lo, hi = int(np.floor((len(s) - 1) * 0.10 + 1.5)) - 1, int(np.floor((len(s) - 1) * 0.95 + 1.5)) - 1
        return float(s[hi] - s[lo])


def _threads(threads: int | None) -> int:
    return max(1, min(MAX_THREADS, threads or (os.cpu_count() or 4) * 3 // 4))


def measure(read: Callable[[int, int], np.ndarray], n: int, rate: int, channels: int, threads: int | None = None,
            progress: Callable[[float], None] | None = None) -> Readings:
    """The readings of n frames that read(a, b) gives as float32 (b - a, channels) for 0 <= a <= b <= n."""
    plan = _Plan(n, rate, channels)
    if n <= 0:
        return plan.join([])
    pieces = [(p0, min(p0 + PIECE, n)) for p0 in range(0, n, PIECE)]
    lock, done = threading.Lock(), [0]

    def one(span: tuple[int, int]) -> _Part:
        part = plan.piece(read, *span)
        with lock:
            done[0] += 1
            if progress:
                progress(done[0] / len(pieces))
        return part

    count = _threads(threads)
    if count == 1:
        return plan.join([one(s) for s in pieces])
    with ThreadPoolExecutor(count) as pool:
        return plan.join(list(pool.map(one, pieces)))


def of_timeline(tl, a: int = 0, b: int | None = None, rack: fxrack.Rack = (), threads: int | None = None,
                progress: Callable[[float], None] | None = None) -> Readings:
    """Readings of timeline frames a..b, after the effects rack when one is on (fades, level changes and cuts in)."""
    tl = tl.snapshot()
    a = max(0, min(a, len(tl)))
    b = len(tl) if b is None else max(a, min(b, len(tl)))
    n = b - a
    if not fxrack.active(rack):
        return measure(lambda s, e: tl.frames(a + s, a + e), n, tl.rate, tl.channels, threads, progress)
    plan = _Plan(n, tl.rate, tl.channels)
    if n <= 0:
        return plan.join([])
    count = _threads(threads)
    total = -(-n // PIECE)
    parts: list[_Part] = []
    flying: deque[Future] = deque()
    carry: list[np.ndarray] = []  # frames of the piece being filled
    have = 0
    p0 = 0
    history = np.zeros((0, tl.channels), np.float32)  # the last `plan.history` frames before the piece

    def land(limit: int) -> None:
        while len(flying) > limit:
            parts.append(flying.popleft().result())
            if progress:
                progress(len(parts) / total)

    def cut(pool: ThreadPoolExecutor) -> None:
        nonlocal carry, have, p0, history
        seg = np.concatenate(carry)
        full = np.concatenate([history, seg])
        start = p0 - len(history)

        def read(s: int, e: int, full=full, start=start) -> np.ndarray:
            return full[s - start:e - start]
        land(count)  # at most count + 1 pieces in memory
        flying.append(pool.submit(plan.piece, read, p0, p0 + len(seg)))
        history = full[-plan.history:].copy()
        p0 += len(seg)
        carry, have = [], 0

    with ThreadPoolExecutor(count) as pool:
        try:
            for y in fxrack.stream(tl, a, b, rack):
                while len(y):
                    take = min(PIECE - have, len(y), n - p0 - have)
                    if take <= 0:
                        break
                    carry.append(y[:take])
                    have += take
                    y = y[take:]
                    if have == PIECE:
                        cut(pool)
            if have:
                cut(pool)
            land(0)
        finally:
            for f in flying:
                f.cancel()
    if p0 < n:  # the rack gave less than it was asked for
        raise RuntimeError(f"the rack gave {p0} of {n} frames")
    return plan.join(parts)


class Live:
    """A level meter's measuring, fed the sound as it plays: `push(frames)` takes float32 chunks of any size in order.
    After each push, `peaks` is each channel's sample peak in dBFS over that chunk (-inf for silence); `momentary`
    (400 ms) and `short_term` (3 s) are LUFS at the end of the last chunk, None until a whole window has played or
    while it is silent; `true_peak_max` is the largest true peak since `reset()` in dBTP, None while nothing was
    heard. The same K-weighting and windows as `measure`, so they agree where a window ends."""

    def __init__(self, rate: int, channels: int):
        self.rate, self.channels = rate, channels
        self._plan = _Plan(0, rate, channels)
        self._h = self._plan.h[:len(self._plan.h) // 2]  # past half its tail is under 1e-9: a smaller FFT
        self._spectra: dict[int, np.ndarray] = {}
        self.reset()

    def reset(self) -> None:
        p = self._plan
        self.peaks: tuple[float, ...] = (float("-inf"),) * self.channels
        self._hist = np.zeros((len(self._h) - 1, int(p.used.sum())))  # K-weighting's input before the chunk
        self._tail = np.zeros((TAIL, self.channels))
        self._true = self._sample = 0.0
        self._ring = np.zeros(2 * p.long)  # power of the last frames at ring[end - fill:end]
        self._end = self._fill = 0

    @property
    def momentary(self) -> float | None:
        return self._level(self._plan.size)

    @property
    def short_term(self) -> float | None:
        return self._level(self._plan.long)

    @property
    def true_peak_max(self) -> float | None:
        return _db(max(self._true, self._sample))

    def _level(self, length: int) -> float | None:
        if self._fill < length:
            return None
        total = float(self._ring[self._end - length:self._end].sum())
        return _finite(_lufs(max(total, 0.0) / length)) if total > 0 else None

    def _spectrum(self, nfft: int) -> np.ndarray:
        if nfft not in self._spectra:
            self._spectra[nfft] = np.fft.rfft(self._h, nfft)[:, None]
        return self._spectra[nfft]

    def push(self, frames: np.ndarray) -> None:
        x = np.asarray(frames, np.float32)
        if x.ndim == 1:
            x = x[:, None]
        c = len(x)
        if not c:
            return
        p = self._plan
        top = [max(x[:, ch].max(), -x[:, ch].min()) for ch in range(x.shape[1])]  # per column: much faster than axis=0
        self._sample = max([self._sample] + [float(v) for v in top])
        self.peaks = tuple(float(20 * np.log10(v)) if v > 0 else float("-inf") for v in top)
        z = np.concatenate([self._tail, x.astype(np.float64)])
        # a 4x value can't pass the largest sum of one phase's taps times the largest sample: skip the filter if so
        if max(top + [float(np.abs(self._tail).max())]) * REACH > self._true:
            self._true = max(self._true, _peak_amplitude(z))
        self._tail = z[-TAIL:]
        pre = len(self._h) - 1
        if p.used.any():
            k = np.concatenate([self._hist, x[:, p.used].astype(np.float64)])
            self._hist = k[len(k) - pre:] if pre else k[:0]
            nfft = 1 << (len(k) - 1).bit_length()
            y = np.fft.irfft(np.fft.rfft(k, nfft, axis=0) * self._spectrum(nfft), nfft, axis=0)[pre:pre + c]
            power = (y * y) @ p.w[p.used]
        else:
            power = np.zeros(c)
        self._store(power)

    def _store(self, power: np.ndarray) -> None:
        long = self._plan.long
        if len(power) >= long:
            self._ring[:long] = power[-long:]
            self._end, self._fill = long, long
            return
        if self._end + len(power) > len(self._ring):  # make room: the newest `long` frames move to the front
            keep = min(self._fill, long)
            self._ring[:keep] = self._ring[self._end - keep:self._end]
            self._end = keep
        self._ring[self._end:self._end + len(power)] = power
        self._end += len(power)
        self._fill = min(self._fill + len(power), long)
