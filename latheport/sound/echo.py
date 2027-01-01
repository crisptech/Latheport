"""The sound editor's room echo reduction: the tail a room leaves after each sound brought down, the sound itself and
the first 30 ms after it (which help speech along) kept.

`reduce(tl, a, b, amount, scratch)`: timeline frames a..b with less echo, `amount` one of AMOUNTS. Returns what
spectral.change does: the part that changed and its new sound.

How: a room's echo at any moment is the sound of the moments before, faded. So at each time and pitch the power
heard 32 to 128 ms ago, faded as a room that falls 60 dB in DECAY_S would, is taken for the echo now, and denoise's
two-step gain brings the power down to what stands above it. The decay need not be the room's own: on speech in rooms
of 0.3 to 1.2 s one value did as well as the true ones (benchmarks/sound/echo.py). A held note is not the echo of
itself: where the power isn't falling as rooms make it fall, something still sounds, and the echo is taken for a
smaller part of it. Dry sound loses some of its own fading, so this is for sound that has an echo."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import denoise, model, spectral

DECAY_S = 0.8
SLOW_S = 2.5  # a sound that falls 60 dB in more than this isn't (only) a room's echo
FIRST_S, LAST_S = 0.032, 0.128  # how long ago the sound was that is echo now
AROUND = 1  # windows averaged over on each side
WIDE = 3  # and for how the power falls
OVER = 1.5


@dataclass(frozen=True)
class Amount:
    steady: float  # the part of a steady sound's echo that is let be
    floor_db: float = -24.0  # never brought down more than this


AMOUNTS = {"some": Amount(0.85), "more": Amount(0.5)}  # a held note goes down by 1 dB, and by 6


def gains(p: np.ndarray, hop_s: float, how: Amount) -> np.ndarray:
    """p: power (windows, 1, bins); the gain for all but the first lags(hop_s)[1] + 2 * AROUND windows and the last
    WIDE."""
    first, last = lags(hop_s)
    fade = 10 ** (-6 * hop_s / DECAY_S)
    smooth = denoise._around(np.maximum(p, 1e-20), WIDE, 1)  # from window WIDE on
    fall = np.log(smooth[last - WIDE:] / smooth[last - WIDE - first:-first])  # over `first` windows, from window `last`
    room = np.log(10) * -6 * hop_s * first / SLOW_S
    steady = np.clip((fall - room) / -room, 0, 1)
    p = p[:len(p) - WIDE]
    echo = np.full((len(p) - last, *p.shape[1:]), 1e-20)  # as if nothing were there before the sound starts
    for k in range(first, last + 1):
        np.maximum(echo, p[last - k:len(p) - k] * fade ** k, out=echo)
    echo *= 1 - how.steady * steady
    snr = p[last:] / echo
    g = np.maximum(denoise._around(snr, AROUND, 2) / OVER - 1, 0)
    g = g / (1 + g)
    own = denoise._around(g * g * snr[AROUND:-AROUND], AROUND, 1)
    return np.maximum(own / (1 + own), 10 ** (how.floor_db / 20)).astype(np.float32)


def lags(hop_s: float) -> tuple[int, int]:
    first = max(1, round(FIRST_S / hop_s))
    return first, max(first + WIDE, round(LAST_S / hop_s))


def reduce(tl: model.Timeline, a: int, b: int, amount: str, scratch: Path,
           progress: Callable[[float], None] | None = None) -> tuple[int, int, model.Source]:
    how = AMOUNTS[amount]
    size = denoise.window_size(tl.rate)
    hop_s = size / 4 / tl.rate
    context = lags(hop_s)[1] + 2 * AROUND

    def shape(f: np.ndarray, _ks) -> np.ndarray:
        p = (f.real ** 2 + f.imag ** 2).mean(axis=1, keepdims=True, dtype=np.float64)  # the sides stay in balance
        g = gains(p[:len(p) - context + 2 * AROUND + WIDE], hop_s, how)
        return np.broadcast_to(g, (len(g), *f.shape[1:]))
    return spectral.reshape(tl, a, b, size, context, shape, scratch, progress)
