"""The sound editor's noise reduction from a noise print: a stretch with nothing but the noise (tape hiss, a fan, a
room) is measured, and that noise is brought down under everything else.

- `noise_print(tl, a, b)`: the noise's mean power at each pitch, per channel.
- `reduce(tl, a, b, print, amount, scratch)`: timeline frames a..b with the noise `amount` dB lower. Returns what
  spectral.change does: the part that changed and its new sound.

How: overlapping transforms (a Hann window twice, 75 % overlap). At each time and pitch the sound's own share is
estimated twice. First from the power averaged over the neighbouring times and pitches, which keeps noise from
flickering through as chirps ("musical noise"); then from the sound that first estimate leaves, so quiet detail
beside loud detail comes back. Each share gives a Wiener gain, never under the floor `amount` asks for: what is left
of the noise is the same noise, quieter.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import model, spectral

AROUND = 2  # windows looked at on each side
OVER = 3.0  # the noise is taken this much stronger than its mean, as it swings above it


@dataclass(frozen=True)
class Print:
    """Mean noise power, (channels, bins), of windows of `size` frames at `rate`."""
    rate: int
    size: int
    power: np.ndarray


def window_size(rate: int) -> int:
    return 1 << round(np.log2(rate * 0.043))


def noise_print(tl: model.Timeline, a: int, b: int) -> Print:
    size = window_size(tl.rate)
    a, b = max(0, a), min(len(tl), b)
    if b - a < 4 * size:
        raise ValueError(f"select at least {4 * size / tl.rate:.1f} s with only the noise")
    count = (b - a - size) // (size // 2) + 1
    ats = a + (np.arange(min(count, 2000)) * (b - a - size) / max(1, min(count, 2000) - 1)).astype(np.int64)
    win = np.hanning(size + 1)[:-1].astype(np.float32)
    reader = spectral.Reader(tl)
    total = np.zeros((tl.channels, size // 2 + 1))
    for i in range(0, len(ats), 128):
        x = np.stack([reader.window(int(at), size) for at in ats[i:i + 128]]) * win[None, :, None]
        total += (np.abs(np.fft.rfft(x.transpose(0, 2, 1), axis=2)) ** 2).sum(axis=0)
    return Print(tl.rate, size, total / len(ats))


def _around(p: np.ndarray, times: int, pitches: int) -> np.ndarray:
    """p (windows, channels, bins) averaged over +-times windows (those windows are used up) and +-pitches bins.
    Added up afresh for each: a running total would lose the quiet values beside a very loud one."""
    n, bins = len(p) - 2 * times, p.shape[2]
    out = p[:n].copy()
    for k in range(1, 2 * times + 1):
        out += p[k:k + n]
    q = np.pad(out, ((0, 0), (0, 0), (pitches, pitches)), "edge")
    out = q[:, :, :bins].copy()
    for k in range(1, 2 * pitches + 1):
        out += q[:, :, k:k + bins]
    return out / ((2 * times + 1) * (2 * pitches + 1))


def gains(f: np.ndarray, noise: np.ndarray, floor: float) -> np.ndarray:
    """f: transforms (windows + 4 * AROUND, channels, bins); the gain for all but the first and last 2 * AROUND."""
    snr = (f.real ** 2 + f.imag ** 2).astype(np.float64) / noise
    first = np.maximum(_around(snr, AROUND, 2) / OVER - 1, 0)
    g = first / (1 + first)
    own = _around(g * g * snr[AROUND:-AROUND], AROUND, 1)
    return np.maximum(own / (1 + own), floor).astype(np.float32)


def reduce(tl: model.Timeline, a: int, b: int, noise: Print, amount: float, scratch: Path,
           progress: Callable[[float], None] | None = None) -> tuple[int, int, model.Source]:
    if noise.rate != tl.rate or len(noise.power) != tl.channels:
        raise ValueError("the noise print is from a sound with another rate or channel count")
    floor = 10 ** (-abs(amount) / 20)
    power = np.maximum(noise.power, 1e-20)[None]
    return spectral.reshape(tl, a, b, noise.size, 2 * AROUND, lambda f, ks: gains(f, power, floor), scratch, progress)
