"""The rack's other effects (rack.py has the equaliser, compressor and limiter and what an effect is): graphic
equaliser, noise gate, de-esser, delay, reverb and stereo tools. Each keeps its memory between blocks, so blocks of
any sizes give the same sound."""

from __future__ import annotations

import functools
import math
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from . import eq, fast
from .rack import KINDS, SETTLE, Effect, _frames, filters, retune, settling

CENTRES = tuple(31.25 * 2 ** k for k in range(10))  # the graphic equaliser's octaves
OCTAVE_Q = math.sqrt(2)


@functools.lru_cache(maxsize=64)
def graphic_bands(gains: tuple[float, ...], rate: int) -> tuple[eq.Band, ...]:
    """Filters whose sum passes through the sliders. Neighbouring filters reach into each other's octave (all sliders
    at +6 would give +10), so what each one gets is solved for rather than taken from its slider."""
    want = np.array(gains, np.float64)
    shown = [k for k, hz in enumerate(CENTRES) if hz < rate / 2 * 0.95]
    hz = np.array([CENTRES[k] for k in shown])

    def response(g: np.ndarray) -> np.ndarray:
        out = np.zeros((len(hz), len(hz)))
        for k, (f, db) in enumerate(zip(hz, g, strict=True)):
            h = eq.frequency_response(*eq.coefficients("peaking", rate, f, db, OCTAVE_Q), hz, rate)
            out[:, k] = 20 * np.log10(np.abs(h))
        return out
    unit = response(np.ones(len(hz)) * 6) / 6  # dB at each centre for a dB of each filter
    got = np.linalg.solve(unit, want[shown])
    for _ in range(4):
        got += np.linalg.solve(unit, want[shown] - response(got).sum(axis=1))
        got = np.clip(got, -30, 30)
    full = dict(zip(shown, got.tolist(), strict=True))
    return tuple(eq.Band("peaking", CENTRES[k], full.get(k, 0.0), q=OCTAVE_Q) for k in range(len(CENTRES)))


@dataclass(frozen=True)
class Graphic(Effect):
    gains: tuple[float, ...] = (0.0,) * len(CENTRES)
    on: bool = True

    def unit(self, rate):
        return filters(rate, graphic_bands(self.gains, rate))

    def tune(self, unit, was, rate):
        return retune(unit, graphic_bands(was.gains, rate), graphic_bands(self.gains, rate), rate)

    def settle(self, rate):
        return settling(rate, graphic_bands(self.gains, rate))


@dataclass(frozen=True)
class Gate(Effect):
    """Silence (or `range_db` quieter) wherever nothing rises above the threshold."""
    threshold_db: float = -50.0
    range_db: float = -80.0
    attack_ms: float = 1.0
    hold_ms: float = 50.0
    release_ms: float = 100.0
    on: bool = True

    def unit(self, rate):
        return fast.gate(rate, self.threshold_db, attack_ms=self.attack_ms, hold_ms=self.hold_ms,
                         release_ms=self.release_ms, range_db=self.range_db)

    def tune(self, unit, was, rate):
        for name in ("threshold_db", "range_db", "attack_ms", "hold_ms", "release_ms"):
            setattr(unit, name, getattr(self, name))
        return True

    def settle(self, rate):
        return _frames(rate, self.attack_ms + self.release_ms + 10) + self.hold_ms / 1000 * rate


def high_pass(freq: float, rate: int) -> np.ndarray:
    """A linear-phase filter for what is above `freq`, 60 dB down an eighth of it below; its middle tap is its
    delay."""
    freq = min(freq, rate * 0.45)
    half = math.ceil(3.6 * rate / (freq / 8) / 2)  # a Kaiser window's length for 60 dB over that width
    k = np.arange(-half, half + 1)
    cut = 2 * freq * (1 - 1 / 16) / rate
    low = cut * np.sinc(cut * k) * np.kaiser(2 * half + 1, 5.65)
    h = -low / low.sum()
    h[half] += 1  # everything, less what is low
    return h


class _DeEsser:
    """The sound above `freq` is compressed and put back with the rest, which is never touched. The split is linear
    phase, so what isn't compressed adds up to the sound again, half the filter late."""

    def __init__(self, rate: int, fx: DeEss):
        self.h = high_pass(fx.freq, rate)
        self.latency = len(self.h) // 2
        self.comp = fast.compressor(rate, fx.threshold_db, 10.0, 6.0, 1.0, 50.0, 0.0)
        self.past = np.zeros((0, 0))
        self.spectra: dict[int, np.ndarray] = {}

    def process(self, x):
        n = len(x)
        back = 2 * self.latency
        if self.past.shape[1] != x.shape[1]:
            self.past = np.zeros((back, x.shape[1]))
        x = np.concatenate([self.past, x])
        self.past = x[n:].copy()
        size = fast_length(len(x))
        if size not in self.spectra:
            self.spectra = {size: np.fft.rfft(self.h, size)[:, None]}
        high = np.fft.irfft(np.fft.rfft(x, size, axis=0) * self.spectra[size], size, axis=0)[back:back + n]
        low = x[self.latency:self.latency + n] - high
        return low + self.comp.process(np.ascontiguousarray(high))


@dataclass(frozen=True)
class DeEss(Effect):
    freq: float = 6000.0
    threshold_db: float = -30.0
    on: bool = True

    def unit(self, rate):
        return _DeEsser(rate, self)

    def tune(self, unit, was, rate):
        unit.comp.threshold_db = self.threshold_db
        return self.freq == was.freq

    def settle(self, rate):
        return len(high_pass(self.freq, rate)) + _frames(rate, 51)


class _Delay:
    def __init__(self, rate: int, fx: Delay):
        self.rate = rate
        self.n = max(1, round(fx.time_ms / 1000 * rate))
        self.tone = filters(rate, fx.tone())
        self.fx = fx
        self.line = np.zeros((self.n, 0))
        self.at = 0

    def process(self, x):
        if self.line.shape[1] != x.shape[1]:
            self.line, self.at = np.zeros((self.n, x.shape[1])), 0
        level, back = 10 ** (self.fx.level_db / 20), self.fx.feedback / 100
        cross = self.fx.ping_pong and x.shape[1] == 2
        i = 0
        while i < len(x):  # at most what the line holds at a time, so an echo is there before it is needed
            m = min(len(x) - i, self.n - self.at)
            echo = self.line[self.at:self.at + m].copy()
            dry = x[i:i + m]
            again = self.tone.process(echo.copy()) * back
            if cross:  # in at the left, then from side to side
                again = again[:, ::-1] + np.stack([dry.mean(axis=1), np.zeros(m)], 1)
            else:
                again = again + dry
            self.line[self.at:self.at + m] = again
            x[i:i + m] = dry + echo * level
            i += m
            self.at = (self.at + m) % self.n
        return x


@dataclass(frozen=True)
class Delay(Effect):
    """Echoes, each quieter (`feedback` per cent) and duller (`high_hz`) than the last."""
    time_ms: float = 350.0
    feedback: float = 35.0
    level_db: float = -9.0
    high_hz: float = 6000.0
    ping_pong: bool = False
    on: bool = True

    def tone(self) -> tuple[eq.Band, ...]:
        return (eq.Band("lowpass", self.high_hz, q=math.sqrt(0.5)),)

    def unit(self, rate):
        return _Delay(rate, self)

    def tune(self, unit, was, rate):
        unit.fx = self
        return self.time_ms == was.time_ms and retune(unit.tone, was.tone(), self.tone(), rate)

    def settle(self, rate):
        back = min(max(self.feedback / 100, 1e-3), 0.99)
        return (SETTLE / -math.log(back) + 1) * (self.time_ms / 1000 * rate) + settling(rate, self.tone())


BANDS_HZ = (125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)


def _fades(hz: np.ndarray) -> np.ndarray:
    """(bands, bins): how much of each octave a frequency is, adding up to 1."""
    at = np.clip(np.log2(np.maximum(hz, 1.0) / BANDS_HZ[0]), 0, len(BANDS_HZ) - 1)
    return np.maximum(0.0, 1 - np.abs(at - np.arange(len(BANDS_HZ))[:, None]))


@functools.lru_cache(maxsize=8)
def room(rate: int, channels: int, decay_s: float, damping: float, before_ms: float) -> np.ndarray:
    """A room's answer to a click, (frames, channels): noise that fades by 60 dB in `decay_s`, its high notes faster
    (`damping` per cent of the way to a fifth of the time), starting with a few separate reflections. Made the same
    every time; the sides differ, as two ears hear a room. Its energy is 1, so `level_db` means the same for any
    room."""
    n = int(decay_s * 1.2 * rate)
    size = 1 << (n - 1).bit_length()
    t = np.arange(n) / rate
    rng = np.random.default_rng(20)
    fades = _fades(np.fft.rfftfreq(size, 1 / rate))
    build = 1 - np.exp(-t / 0.012)  # the first reflections are few
    out = np.zeros((n, channels))
    for c in range(channels):
        spec = np.fft.rfft(rng.standard_normal(size))
        for k, hz in enumerate(BANDS_HZ):
            high = min(max(math.log2(hz / 1000) / 4, 0.0), 1.0)
            fall = decay_s * (1 - damping / 100 * high * 0.8)
            out[:, c] += np.fft.irfft(spec * fades[k], size)[:n] * np.exp(-math.log(1000) * t / fall)
        out[:, c] *= build
        first = (np.sort(rng.uniform(0.004, 0.06, 9)) * rate).astype(int)
        first = first[first < n]
        out[first, c] += rng.choice([-1, 1], len(first)) * np.exp(-first / rate / 0.03) * 3
    out[-(n // 12):] *= np.linspace(1, 0, n // 12)[:, None]
    out /= np.sqrt((out ** 2).sum(axis=0))
    return np.concatenate([np.zeros((round(before_ms / 1000 * rate), channels)), out])


class _Reverb:
    """x through the room: each block's whole answer is added to what is still to come, so nothing is late."""

    def __init__(self, rate: int, fx: Reverb):
        self.rate, self.fx = rate, fx
        self.tail = np.zeros((0, 0))
        self.spectra: OrderedDict[int, np.ndarray] = OrderedDict()

    def process(self, x):
        n, ch = x.shape
        fx = self.fx
        h = room(self.rate, ch, fx.decay_s, fx.damping, fx.before_ms)
        if self.tail.shape != (len(h) - 1, ch):
            self.tail = np.zeros((len(h) - 1, ch))
        size = fast_length(n + len(h) - 1)
        if size not in self.spectra:
            self.spectra[size] = np.fft.rfft(h, size, axis=0)
            if len(self.spectra) > 2:
                self.spectra.popitem(last=False)
        y = np.fft.irfft(np.fft.rfft(x, size, axis=0) * self.spectra[size], size, axis=0)[:n + len(h) - 1]
        y[:len(h) - 1] += self.tail
        self.tail = y[n:].copy()
        return x + y[:n] * 10 ** (fx.level_db / 20)


def fast_length(n: int) -> int:
    """The next length whose only factors are 2, 3 and 5."""
    best = 1 << (n - 1).bit_length()
    for five in (1, 5, 25):
        for three in (1, 3, 9, 27):
            m = five * three
            best = min(best, m << max(0, (-(-n // m) - 1).bit_length()))
    return best


@dataclass(frozen=True)
class Reverb(Effect):
    decay_s: float = 1.5
    level_db: float = -14.0
    damping: float = 60.0
    before_ms: float = 15.0
    on: bool = True

    def unit(self, rate):
        return _Reverb(rate, self)

    def tune(self, unit, was, rate):
        if (self.decay_s, self.damping, self.before_ms) != (was.decay_s, was.damping, was.before_ms):
            return False
        unit.fx = self
        return True

    def settle(self, rate):
        return self.decay_s * 1.2 * rate + self.before_ms / 1000 * rate + 1


class _Stereo:
    def __init__(self, fx: Stereo):
        self.fx = fx

    def process(self, x):
        fx = self.fx
        level = 10 ** (fx.gain_db / 20)
        if x.shape[1] != 2:
            return x * level
        left, right = (1.0, 0.0), (0.0, 1.0)
        if fx.turn_left:
            left = (-1.0, 0.0)
        if fx.turn_right:
            right = (0.0, -1.0)
        m = np.array([left, right])
        if fx.swap:
            m = m[::-1]
        w = fx.width / 100
        m = np.array([[(1 + w) / 2, (1 - w) / 2], [(1 - w) / 2, (1 + w) / 2]]) @ m
        b = fx.balance / 100
        return x @ (m * [[min(1.0, 1 - b)], [min(1.0, 1 + b)]]).T * level


@dataclass(frozen=True)
class Stereo(Effect):
    """Level, balance and width (0 mono, 200 twice as wide), sides swapped or turned upside down. Sound with other
    than two channels gets the level only."""
    gain_db: float = 0.0
    balance: float = 0.0
    width: float = 100.0
    swap: bool = False
    turn_left: bool = False
    turn_right: bool = False
    on: bool = True

    def unit(self, rate):
        return _Stereo(self)

    def tune(self, unit, was, rate):
        unit.fx = self
        return True


KINDS.update({"graphic": Graphic, "gate": Gate, "deesser": DeEss, "delay": Delay, "reverb": Reverb, "stereo": Stereo})
