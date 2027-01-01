"""Sound at another sample rate, exactly in step and without aliasing.

Blocks of the sound are filtered and resampled in one go in the frequency domain: a block's spectrum times the
filter's, cut to the new rate's half (or zeros added), is the spectrum of the block at the new rate. The filter is a
linear-phase Kaiser-windowed sinc: flat to 95 % of the lower rate's half, 140 dB down at it. Blocks overlap by more than the filter's
length, so what comes out is one long convolution, whatever the block size."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from fractions import Fraction
from pathlib import Path

import numpy as np

from . import model
from .spectral import Reader, _in_order

FLAT = 0.95  # of the lower rate's half: 20.95 kHz at 44.1 kHz
DOWN_DB = 140.0
BLOCK = 1 << 16  # frames filtered at a time, about
MOST = 48000  # of the ratio's denominator: a measured rate is met to a part in a thousand million


def length(n: int, old: int | Fraction, new: int | Fraction) -> int:
    """How many frames `n` frames at `old` Hz are at `new` Hz."""
    return int(-(-n * new // old))


def low_pass(old: float, new: float) -> np.ndarray:
    """The filter at the old rate, an odd number of taps (float64), 1 at 0 Hz."""
    low = min(old, new) / old  # the lower rate's half, as a part of the old one's
    wide = np.pi * low * (1 - FLAT)
    half = int(np.ceil((DOWN_DB - 8) / (2.285 * wide) / 2))
    k = np.arange(-half, half + 1)
    cut = low * (1 + FLAT) / 2
    h = cut * np.sinc(cut * k) * np.kaiser(2 * half + 1, 0.1102 * (DOWN_DB - 8.7))
    return h / h.sum()


def convert(tl: model.Timeline, rate: int, scratch: Path, progress: Callable[[float], None] | None = None,
            really: Fraction | None = None) -> model.Source:
    """The whole timeline at `rate` Hz, as a source in `scratch`; see `pieces`."""
    total, blocks = pieces(tl, rate, really)
    return model.record(blocks, total, rate, tl.channels, scratch, progress)


def pieces(tl: model.Timeline, rate: int, really: Fraction | None = None) -> tuple[int, Iterator[np.ndarray]]:
    """(how many frames, the frames in blocks) of the whole timeline at `rate` Hz. `really`: the rate it was recorded
    at when the device's clock ran a little fast or slow, or that it shall be played at."""
    ratio = (rate / (really or Fraction(tl.rate))).limit_denominator(MOST)
    down, up = ratio.denominator, ratio.numerator
    total = length(len(tl), down, up)
    reader = Reader(tl)
    if down == up:
        return total, (reader.window(i, min(BLOCK, total - i)) for i in range(0, total, BLOCK))
    h = low_pass(1.0, up / down)
    half = len(h) // 2
    pad = -(-(half + 1) // down)  # in steps of `down` frames in, `up` frames out
    steps = max(1, BLOCK // down)
    size_in, size_out = (steps + 2 * pad) * down, (steps + 2 * pad) * up
    around = np.zeros(size_in)
    around[:half + 1], around[-half:] = h[half:], h[:half]  # zero phase: the middle tap first
    both = min(size_in, size_out) // 2 + 1
    f = np.fft.rfft(around)[:both, None].real * (size_out / size_in)
    if size_in != size_out and min(size_in, size_out) % 2 == 0:
        f[-1] = 0  # the lower rate's half itself belongs to no one

    def work(k: int) -> np.ndarray:
        x = reader.window((k * steps - pad) * down, size_in).astype(np.float64)
        y = np.fft.irfft(np.fft.rfft(x, axis=0)[:both] * f, size_out, axis=0)
        at = k * steps * up
        return y[pad * up:pad * up + min(steps * up, total - at)].astype(np.float32)

    count = -(-total // (steps * up))
    return total, _in_order(work, count)
