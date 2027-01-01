"""The rack's filters run by reelport's compiled loops: the same sound as eq.py and dynamics.py (which say what each
number is, and are used where reelport isn't), about 20 times faster.

Each takes (frames, channels) float64 samples and changes them in place, keeping its memory between calls."""

from __future__ import annotations

import functools
import math
from typing import Any

import numpy as np

from . import dynamics, eq


@functools.lru_cache(maxsize=1)
def library() -> Any:
    """reelport, or None where it (or a version with these loops) can't be loaded."""
    try:
        import reelport
        reelport.lib()
    except Exception:  # noqa: BLE001 - not Windows, no DLL, an older one: the numpy filters do it
        return None
    return reelport if hasattr(reelport, "rack_limit") else None


def _factor(ms: float, rate: int) -> float:
    return 0.0 if ms <= 0 else math.exp(-1.0 / (ms / 1000.0 * rate))


class EQ:
    def __init__(self, rate: int, bands: list[eq.Band]):
        self.rate, self.bands = rate, list(bands)
        self.coef = np.zeros((len(bands), 5))
        self.state = np.zeros(0)
        for k, band in enumerate(bands):
            self.set_band(k, band)

    def set_band(self, k: int, band: eq.Band) -> None:
        self.bands[k] = band
        b, a = eq.coefficients(band.kind, self.rate, band.freq, band.gain_db, band.q, band.bw, band.slope)
        self.coef[k] = (*b, *a[1:]) if band.enabled else (1.0, 0.0, 0.0, 0.0, 0.0)

    def process(self, x: np.ndarray) -> np.ndarray:
        need = 2 * x.shape[1] * len(self.bands)
        if len(self.state) != need:
            self.state = np.zeros(need)
        if need:
            library().rack_biquads(x, self.coef, self.state)
        return x


class Compressor:
    def __init__(self, rate: int, threshold_db: float, ratio: float, knee_db: float, attack_ms: float,
                 release_ms: float, makeup_db: float):
        self.rate, self.threshold_db, self.ratio, self.knee_db = rate, threshold_db, ratio, knee_db
        self.attack_ms, self.release_ms, self.makeup_db = attack_ms, release_ms, makeup_db
        self.state = np.zeros(0)

    def process(self, x: np.ndarray) -> np.ndarray:
        if len(self.state) != 2 * x.shape[1]:
            self.state = np.zeros(2 * x.shape[1])
        library().rack_compress(x, np.array([
            self.threshold_db, 1.0 / self.ratio, self.knee_db, _factor(self.attack_ms, self.rate),
            _factor(self.release_ms, self.rate), self.makeup_db, 1.0, 0.0]), self.state)
        return x


class Limiter:
    def __init__(self, rate: int, ceiling_db: float, lookahead_ms: float, release_ms: float):
        self.rate, self.ceiling_db, self.release_ms = rate, ceiling_db, release_ms
        self.latency = max(0, round(lookahead_ms / 1000.0 * rate))
        self.state = np.zeros(0)

    def process(self, x: np.ndarray) -> np.ndarray:
        need = 1 + self.latency * (2 + x.shape[1])
        if len(self.state) != need:
            self.state = np.zeros(need)
        library().rack_limit(x, self.ceiling_db, _factor(self.release_ms, self.rate), self.latency, self.state)
        return x


class Gate(dynamics.Gate):
    """dynamics.Gate with its per-sample loop run by reelport: the numbers come from `numbers()` there and the loop adds
    up the same sums in the same order, so the samples, the mask and the memory are the same. A float64 C-contiguous
    array is gated in place and returned (as the other units here do); anything else is gated as a float64 copy and
    comes back as `x`'s own type, as dynamics.Gate gives it."""

    def reset(self) -> None:
        self._state = np.array([0.0, 0.0, 0.0, 10.0 ** (self.range_db / 20.0)])

    def process(self, x: Any, return_mask: bool = False) -> Any:
        x = dynamics._check(x)
        direct = x.dtype == np.float64 and x.flags.c_contiguous and x.flags.writeable
        y = x if direct else np.array(x, np.float64, order="C")
        mask = np.zeros(y.shape[0], np.uint8) if return_mask else None
        if y.shape[0]:
            library().rack_gate(y, np.array(self.numbers(), np.float64), self._state, mask)
        y = y if direct else dynamics._back(y, x)
        return (y, mask.astype(bool)) if return_mask else y


def equaliser(rate: int, bands: list[eq.Band]) -> EQ | eq.ParametricEQ:
    return EQ(rate, bands) if library() else eq.ParametricEQ(rate, bands)


def compressor(rate: int, *settings: float) -> Compressor | dynamics.Compressor:
    return (Compressor if library() else dynamics.Compressor)(rate, *settings)


def limiter(rate: int, *settings: float) -> Limiter | dynamics.Limiter:
    return (Limiter if library() else dynamics.Limiter)(rate, *settings)


def gate(rate: int, *settings: float, **named: float) -> Gate | dynamics.Gate:
    lib = library()
    return (Gate if lib is not None and hasattr(lib, "rack_gate") else dynamics.Gate)(rate, *settings, **named)
