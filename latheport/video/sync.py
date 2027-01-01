"""Where recordings of one event lie against each other, by their sound: first by how the loudness rises and falls (100
times a second, over everything), then to the sample with eight seconds both have."""

from __future__ import annotations

import math

import numpy as np

from ..sound import model

SLOW, FAST = 100, 8000  # values a second
PIECE = 1 << 20
STANDS = 6.0  # the same for the fine look, which a likeness in rhythm alone does not pass
SURE = 6.0  # how far above the rest the best place must stand, in their spread


def _mono(src: model.Source, a: int, b: int) -> np.ndarray:
    return model.Timeline(src).frames(a, b).mean(1)


def _rises(src: model.Source) -> np.ndarray:
    """How much louder it gets, 100 times a second."""
    step = src.rate / SLOW
    n = int(len(src) / step)
    if n < 2:
        return np.zeros(n)
    out = np.empty(n)
    per = max(1, int(PIECE / step))
    for i in range(0, n, per):
        j = min(i + per, n)
        edges = np.round(np.arange(i, j + 1) * step).astype(int)
        x = _mono(src, edges[0], edges[-1])
        out[i:j] = np.add.reduceat(np.square(x, dtype=np.float64), edges[:-1] - edges[0]) / np.diff(edges)
    quiet = max(1e-9, float(np.median(out)) * 0.01)
    up = np.diff(np.log(out + quiet), prepend=math.log(out[0] + quiet))
    return np.clip(up, 0, None)


def _across(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, int]:
    """Cross-correlation: entry k is for b starting (k - first) values after a."""
    n = 1 << math.ceil(math.log2(len(a) + len(b)))
    x = np.fft.irfft(np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n)), n)
    return np.concatenate([x[-(len(b) - 1):] if len(b) > 1 else x[:0], x[:len(a)]]), len(b) - 1


def offset(a: model.Source, b: model.Source) -> tuple[float, float]:
    """(seconds b began after a, how sure that is: below SURE it is a guess)."""
    x, y = _rises(a), _rises(b)
    if len(x) < SLOW or len(y) < SLOW or not x.any() or not y.any():
        return 0.0, 0.0
    c, first = _across(x - x.mean(), y - y.mean())
    k = np.arange(len(c)) - first
    both = np.minimum(len(x), k + len(y)) - np.maximum(0, k)  # values both have there
    c = np.where(both >= min(2 * SLOW, len(x), len(y)), c / np.sqrt(np.maximum(both, 1)), 0.0)
    best = int(c.argmax())
    rest = np.delete(c, slice(max(0, best - SLOW // 4), best + SLOW // 4))
    sure = float(c[best] / max(rest.std(), 1e-12)) if len(rest) else 0.0
    d = int(k[best]) / SLOW
    if sure < SURE:
        return d, sure
    at, stands = _finer(a, b, d)
    if sure < 2 * SURE and stands < STANDS:  # the rhythm fits, the sound itself doesn't
        return d, 0.0
    return at, sure


def _finer(a: model.Source, b: model.Source, d: float) -> tuple[float, float]:
    """The offset to the sample, around one that is right within a few hundredths of a second, and how far it stands out."""
    lo, hi = max(0.0, d), min(len(a) / a.rate, d + len(b) / b.rate)
    wide = 0.05
    long = min(8.0, hi - lo - 2 * wide)
    if long < 0.5:
        return d, 0.0
    # the liveliest of a few places
    tries = np.linspace(lo + wide, hi - wide - long, 8)
    at = max(tries, key=lambda t: float(np.square(_mono(a, round(t * a.rate), round((t + min(long, 1.0)) * a.rate))).mean()))
    n = int(long * FAST)

    def read(src: model.Source, t: float, n: int) -> np.ndarray:
        i = (t + np.arange(n) / FAST) * src.rate
        x = _mono(src, max(0, int(i[0]) - 4), min(len(src), int(i[-1]) + 5))
        k = max(1, round(src.rate / FAST))
        smooth = np.convolve(x, np.ones(k) / k, "same")  # so nothing above half of 8,000 folds back
        return np.interp(i - max(0, int(i[0]) - 4), np.arange(len(x)), smooth)
    x, y = read(a, at - wide, n + 2 * round(wide * FAST)), read(b, at - d, n)
    m = 1 << math.ceil(math.log2(len(x) + len(y)))
    f = np.fft.rfft(x - x.mean(), m) * np.conj(np.fft.rfft(y - y.mean(), m))
    f /= np.abs(f) + 1e-3 * np.abs(f).max()  # every pitch counts alike: a room's echo blurs less
    c = np.fft.irfft(f, m)[:2 * round(wide * FAST) + 1]
    k = int(c.argmax())
    part = 0.0
    if 0 < k < len(c) - 1:
        p, q, r = c[k - 1:k + 2]
        part = 0.5 * (p - r) / (p - 2 * q + r) if p - 2 * q + r else 0.0
    rest = np.delete(c, slice(max(0, k - 8), k + 9))
    return d + (k + part) / FAST - wide, float(c[k] / max(np.abs(rest).std(), 1e-12))
