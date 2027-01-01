"""Integrated loudness (ITU-R BS.1770-5, EBU R 128) of the sound editor's timeline, numpy only.

K-weighting is the document's two biquads (tables 1 and 2, 48 kHz; other rates map the same analog filters back
through the bilinear transform), applied as their impulse response cut where it has died away (below 1e-12) by
FFT convolution. The timeline is measured in pieces on several threads: each piece reads the frames before it that
the filter still hears (silence before the start), and reports the running sum of K-weighted power at the edges of
the 400 ms blocks inside it (blocks start every 100 ms), so the result is that of one pass over the whole region.
Gating: absolute -70 LUFS, relative -10 LU. Channel weights: 1.0, with 1.41 for surround channels and the LFE left
out (the usual order for 1 to 6 channels).
"""

from __future__ import annotations

import functools
import math
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import numpy as np

# BS.1770-5 table 1 (stage 1, head-model shelf) and table 2 (stage 2, high-pass), 48 kHz: (b0, b1, b2), (1, a1, a2)
SHELF_48K = ((1.53512485958697, -2.69169618940638, 1.19839281085285), (1.0, -1.69065929318241, 0.73248077421585))
HIGHPASS_48K = ((1.0, -2.0, 1.0), (1.0, -1.99004745483398, 0.99007225036621))
ABSOLUTE_GATE = -70.0
RELATIVE_GATE = -10.0
BLOCK_S, STEP_S = 0.4, 0.1
PIECE = 1 << 20  # frames per piece


def weights(channels: int) -> np.ndarray:
    """Channel weights in the usual order: mono is the centre; 5.1 is L R C LFE Ls Rs."""
    roles = {1: "C", 2: "LR", 3: "LRC", 4: "LRSS", 5: "LRCSS", 6: "LRCESS"}.get(channels, "C" * channels)
    return np.array([0.0 if r == "E" else 1.41 if r == "S" else 1.0 for r in roles])


@functools.lru_cache(maxsize=16)
def coefficients(rate: int) -> tuple:
    """((b, a) shelf, (b, a) high-pass) for this rate; 48000 gives the document's numbers unchanged."""
    if rate == 48000:
        return SHELF_48K, HIGHPASS_48K

    def remap(b, a):
        c0, c1 = 2.0 * 48000, 2.0 * rate
        # z^-1 = (c - s) / (c + s): the analog filter the 48 kHz biquad came from (inverse bilinear transform)
        basis = (np.array([1.0, 2 * c0, c0 * c0]), np.array([-1.0, 0.0, c0 * c0]), np.array([1.0, -2 * c0, c0 * c0]))
        num = sum(k * v for k, v in zip(b, basis, strict=True))
        den = sum(k * v for k, v in zip(a, basis, strict=True))

        def forward(poly):  # s = c1 (1 - z^-1) / (1 + z^-1), times (1 + z^-1)^2; poly in descending powers of s
            out = np.zeros(3)
            for k, coef in enumerate(poly[::-1]):
                term = np.array([1.0])
                for _ in range(k):
                    term = np.convolve(term, [1.0, -1.0])
                for _ in range(2 - k):
                    term = np.convolve(term, [1.0, 1.0])
                out += coef * c1 ** k * term
            return out
        nb, na = forward(num), forward(den)
        return tuple(nb / na[0]), tuple(na / na[0])
    return remap(*SHELF_48K), remap(*HIGHPASS_48K)


@functools.lru_cache(maxsize=16)
def response(rate: int) -> np.ndarray:
    """Both K-weighting stages as one impulse response, cut where its tail is below 1e-12."""
    (b1, a1), (b2, a2) = coefficients(rate)
    b, a = np.convolve(b1, b2), np.convolve(a1, a2)
    n = 8192 * max(1, -(-rate // 48000))
    y = np.zeros(n)
    for i in range(n):
        acc = b[i] if i < len(b) else 0.0
        for k in range(1, min(i, 4) + 1):
            acc -= a[k] * y[i - k]
        y[i] = acc
    return y


def kweight(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    """Each column of x (n, channels) convolved with h, from silence, the first n outputs (overlap-save FFT)."""
    taps = len(h)
    nfft = 4 * taps
    hop = nfft - taps + 1
    spectrum = np.fft.rfft(h, nfft)
    n = len(x)
    out = np.empty((n, x.shape[1]))
    for c in range(x.shape[1]):
        col = np.concatenate([np.zeros(taps - 1), x[:, c].astype(np.float64), np.zeros(hop)])
        for s in range(0, n, hop):
            y = np.fft.irfft(np.fft.rfft(col[s:s + nfft], nfft) * spectrum, nfft)
            out[s:s + hop, c] = y[taps - 1:taps - 1 + min(hop, n - s)]
    return out


def lufs(power: float | np.ndarray):
    with np.errstate(divide="ignore", invalid="ignore"):
        return -0.691 + 10 * np.log10(power)


def integrated(read: Callable[[int, int], np.ndarray], n: int, rate: int, channels: int, threads: int | None = None,
               progress: Callable[[float], None] | None = None) -> float:
    """Integrated loudness in LUFS of n frames that read(a, b) gives as float32 (b - a, channels) for 0 <= a <= b <= n;
    -inf when nothing is over the gate (or the sound is shorter than one 400 ms block)."""
    size, step = round(BLOCK_S * rate), round(STEP_S * rate)
    if n < size:
        return float("-inf")
    h = response(rate)
    w = weights(channels)
    used = w > 0
    pre = len(h) - 1
    count = (n - size) // step + 1
    starts = np.arange(count, dtype=np.int64) * step
    edges = np.unique(np.concatenate([starts, starts + size]))  # where the running sum is needed
    pieces = list(range(0, n, PIECE))
    done = [0]

    def piece(p0: int) -> tuple[float, np.ndarray, np.ndarray]:
        p1 = min(p0 + PIECE, n)
        a = max(0, p0 - pre)
        x = read(a, p1)[:, used]
        if p0 - pre < 0:
            x = np.concatenate([np.zeros((pre - p0, x.shape[1]), x.dtype), x])
        y = kweight(x, h)[pre:]
        power = (y * y) @ w[used]
        cum = np.concatenate([[0.0], np.cumsum(power)])
        lo, hi = np.searchsorted(edges, p0, "left"), np.searchsorted(edges, p1, "right")
        here = edges[lo:hi]  # edges at p0..p1: the sum over p0..edge
        done[0] += 1
        if progress:
            progress(done[0] / len(pieces))
        return float(cum[-1]), here, cum[here - p0]

    threads = threads or max(1, min(12, (os.cpu_count() or 4) * 3 // 4))
    with ThreadPoolExecutor(threads) as pool:
        results = list(pool.map(piece, pieces))
    total = np.zeros(len(edges))
    offset = 0.0
    seen = np.zeros(len(edges), bool)
    for sum_piece, here, part in results:
        idx = np.searchsorted(edges, here)
        fresh = ~seen[idx]  # an edge on a piece boundary is reported twice: the first (its own piece's end) wins
        total[idx[fresh]] = offset + part[fresh]
        seen[idx[fresh]] = True
        offset += sum_piece
    at = {int(e): i for i, e in enumerate(edges)}
    block = np.array([total[at[int(s) + size]] - total[at[int(s)]] for s in starts]) / size
    block = np.maximum(block, 0.0)
    keep = block[lufs(block) > ABSOLUTE_GATE]
    if not len(keep):
        return float("-inf")
    keep = keep[lufs(keep) > lufs(keep.mean()) + RELATIVE_GATE]
    return float(lufs(keep.mean())) if len(keep) else float("-inf")


def of_timeline(tl, a: int = 0, b: int | None = None, threads: int | None = None,
                progress: Callable[[float], None] | None = None) -> float:
    """Integrated loudness of timeline frames a..b (fades, level changes and cuts included)."""
    b = len(tl) if b is None else b
    return integrated(lambda s, e: tl.frames(a + s, a + e), max(0, b - a), tl.rate, tl.channels, threads, progress)


def gain_to(measured: float, target: float) -> float:
    """The gain that moves `measured` LUFS to `target` LUFS (1.0 when nothing was measured)."""
    return 1.0 if not math.isfinite(measured) else 10 ** ((target - measured) / 20)
