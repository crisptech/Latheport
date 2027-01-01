"""Equaliser for the sound editor's effects rack: Audio EQ Cookbook biquads and a 10-band parametric EQ. numpy only.

    coefficients(kind, rate, f0, gain_db=0, q=None, bw=None, slope=None) -> (b, a)   normalised, a[0] == 1
    frequency_response(b, a, freqs, rate) -> complex array
    Biquad(b, a)                    stateful filter, process(x) with x shaped (frames, channels)
    ParametricEQ(rate, bands)       up to 10 Band(...) in series, process(x), response(freqs)

Where each number comes from (all from the W3C note "Audio EQ Cookbook", Robert Bristow-Johnson, read 2026-12-15):
  * A = 10^(dBgain/40), w0 = 2 pi f0 / fs, alpha = sin(w0)/(2Q) or the bandwidth form or the shelf slope form,
    and the coefficient table for peaking, low shelf, high shelf, low pass, high pass, band pass (both),
    notch and all pass, exactly as the note lists them.
  * Filtering is transposed direct form II (state z1, z2 per channel). A block of any length gives the same samples
    as one long call: the state is kept between calls.
  * Speed: a biquad is a 2 state linear system, so a block of L = 128 samples is exactly
    y = T x + G s (T the impulse response as a Toeplitz matrix, G the free response of the state) and
    s' = A^L s + B x. Whole blocks go through two matrix products and a short loop over blocks carrying the
    2 value state; the rest (fewer than L samples) goes through the plain per sample recursion. This is the same
    arithmetic as the recursion, only regrouped, so it needs no approximation and no extra library.
"""
import functools
from dataclasses import dataclass

import numpy as np

KINDS = ("peaking", "lowshelf", "highshelf", "lowpass", "highpass", "bandpass", "bandpass_skirt", "notch",
         "allpass")
MAX_BANDS = 10
BLOCK = 128
DEFAULT_Q = 0.7071067811865476


def _alpha(w0, q, bw, slope, a_lin):
    s = np.sin(w0)
    given = [v is not None for v in (q, bw, slope)]
    if sum(given) > 1:
        raise ValueError("give only one of q, bw, slope")
    if bw is not None:
        return s * np.sinh(np.log(2.0) / 2.0 * bw * w0 / s)
    if slope is not None:
        if a_lin is None:
            raise ValueError("slope is for shelving filters only")
        return s / 2.0 * np.sqrt((a_lin + 1.0 / a_lin) * (1.0 / slope - 1.0) + 2.0)
    return s / (2.0 * (DEFAULT_Q if q is None else q))


def coefficients(kind, rate, f0, gain_db=0.0, q=None, bw=None, slope=None):
    """Cookbook biquad as (b, a), each a length 3 float64 array with a[0] == 1."""
    if kind not in KINDS:
        raise ValueError(f"unknown filter kind {kind!r}")
    if not 0 < f0 < rate / 2:
        raise ValueError("f0 must be above 0 and below half the sample rate")
    shelf = kind in ("lowshelf", "highshelf")
    a_lin = 10.0 ** (gain_db / 40.0) if kind in ("peaking", "lowshelf", "highshelf") else None
    w0 = 2.0 * np.pi * f0 / rate
    cw, sw = np.cos(w0), np.sin(w0)
    al = _alpha(w0, q, bw, slope, a_lin if shelf else None)
    if kind == "peaking":
        b = (1 + al * a_lin, -2 * cw, 1 - al * a_lin)
        a = (1 + al / a_lin, -2 * cw, 1 - al / a_lin)
    elif kind == "lowshelf":
        r = 2 * np.sqrt(a_lin) * al
        b = (a_lin * ((a_lin + 1) - (a_lin - 1) * cw + r), 2 * a_lin * ((a_lin - 1) - (a_lin + 1) * cw),
             a_lin * ((a_lin + 1) - (a_lin - 1) * cw - r))
        a = ((a_lin + 1) + (a_lin - 1) * cw + r, -2 * ((a_lin - 1) + (a_lin + 1) * cw),
             (a_lin + 1) + (a_lin - 1) * cw - r)
    elif kind == "highshelf":
        r = 2 * np.sqrt(a_lin) * al
        b = (a_lin * ((a_lin + 1) + (a_lin - 1) * cw + r), -2 * a_lin * ((a_lin - 1) + (a_lin + 1) * cw),
             a_lin * ((a_lin + 1) + (a_lin - 1) * cw - r))
        a = ((a_lin + 1) - (a_lin - 1) * cw + r, 2 * ((a_lin - 1) - (a_lin + 1) * cw),
             (a_lin + 1) - (a_lin - 1) * cw - r)
    else:
        a = (1 + al, -2 * cw, 1 - al)
        if kind == "lowpass":
            b = ((1 - cw) / 2, 1 - cw, (1 - cw) / 2)
        elif kind == "highpass":
            b = ((1 + cw) / 2, -(1 + cw), (1 + cw) / 2)
        elif kind == "bandpass_skirt":
            b = (sw / 2, 0.0, -sw / 2)
        elif kind == "bandpass":
            b = (al, 0.0, -al)
        elif kind == "notch":
            b = (1.0, -2 * cw, 1.0)
        else:  # allpass
            b = (1 - al, -2 * cw, 1 + al)
    b = np.array(b, dtype=np.float64) / a[0]
    a = np.array(a, dtype=np.float64) / a[0]
    return b, a


def frequency_response(b, a, freqs, rate):
    """H(e^jw) of the biquad at these frequencies (Hz)."""
    w = 2.0 * np.pi * np.asarray(freqs, dtype=np.float64) / rate
    z1 = np.exp(-1j * w)
    z2 = z1 * z1
    return (b[0] + b[1] * z1 + b[2] * z2) / (a[0] + a[1] * z1 + a[2] * z2)


@functools.lru_cache(maxsize=256)
def _block_matrices(b0, b1, b2, a1, a2):
    """T (L,L), G (L,2), Bm (2,L), M (2,2) for transposed direct form II: s' = A s + B x, y = s[0] + b0 x."""
    amat = np.array([[-a1, 1.0], [-a2, 0.0]])
    bvec = np.array([b1 - a1 * b0, b2 - a2 * b0])
    powers = [np.eye(2)]
    for _ in range(BLOCK):
        powers.append(amat @ powers[-1])
    g = np.array([p[0] for p in powers[:BLOCK]])          # C A^i
    h = np.empty(BLOCK)
    h[0] = b0
    h[1:] = g[:BLOCK - 1] @ bvec                          # C A^(k-1) B
    idx = np.subtract.outer(np.arange(BLOCK), np.arange(BLOCK))
    t = np.where(idx >= 0, h[np.clip(idx, 0, None)], 0.0)
    bm = np.stack([powers[BLOCK - 1 - j] @ bvec for j in range(BLOCK)], axis=1)
    return t, g, bm, powers[BLOCK]


class Biquad:
    """One biquad with its own state per channel. b and a are as coefficients() returns them."""

    def __init__(self, b, a):
        self.set(b, a)
        self.z = None

    def set(self, b, a):
        a = np.asarray(a, dtype=np.float64)
        b = np.asarray(b, dtype=np.float64) / a[0]
        a = a / a[0]
        self.b0, self.b1, self.b2 = (float(v) for v in b)
        self.a1, self.a2 = float(a[1]), float(a[2])

    def reset(self):
        self.z = None

    def process(self, x):
        x = np.asarray(x)
        if x.ndim != 2:
            raise ValueError("samples must be shaped (frames, channels)")
        n, ch = x.shape
        if self.z is None or self.z.shape[0] != ch:
            self.z = np.zeros((ch, 2))
        x64 = x.astype(np.float64, copy=False)
        out = np.empty((n, ch))
        m = n // BLOCK
        if m:
            t, g, bm, mm = _block_matrices(self.b0, self.b1, self.b2, self.a1, self.a2)
            xb = x64[:m * BLOCK].reshape(m, BLOCK, ch).transpose(0, 2, 1).reshape(m * ch, BLOCK)
            y = xb @ t.T
            drive = (xb @ bm.T).reshape(m, ch, 2)
            starts = np.empty((m, ch, 2))
            s = self.z
            mt = mm.T
            for k in range(m):
                starts[k] = s
                s = s @ mt + drive[k]
            self.z = s
            y += starts.reshape(m * ch, 2) @ g.T
            out[:m * BLOCK] = y.reshape(m, ch, BLOCK).transpose(0, 2, 1).reshape(m * BLOCK, ch)
        if n > m * BLOCK:
            b0, b1, b2, a1, a2 = self.b0, self.b1, self.b2, self.a1, self.a2
            z1, z2 = self.z[:, 0].copy(), self.z[:, 1].copy()
            for i in range(m * BLOCK, n):
                xi = x64[i]
                yi = b0 * xi + z1
                z1 = b1 * xi - a1 * yi + z2
                z2 = b2 * xi - a2 * yi
                out[i] = yi
            self.z = np.stack([z1, z2], axis=1)
        return out.astype(x.dtype, copy=False) if x.dtype in (np.float32, np.float64) else out


@dataclass
class Band:
    kind: str = "peaking"
    freq: float = 1000.0
    gain_db: float = 0.0
    q: float = None
    bw: float = None
    slope: float = None
    enabled: bool = True


class ParametricEQ:
    """Up to MAX_BANDS bands in series. Changing a band keeps its filter state, so it can be moved while playing."""

    def __init__(self, rate, bands=()):
        if len(bands) > MAX_BANDS:
            raise ValueError(f"at most {MAX_BANDS} bands")
        self.rate = rate
        self.bands = list(bands)
        self._filters = [Biquad(*coefficients(b.kind, rate, b.freq, b.gain_db, b.q, b.bw, b.slope))
                         for b in self.bands]

    def set_band(self, index, band):
        self.bands[index] = band
        self._filters[index].set(*coefficients(band.kind, self.rate, band.freq, band.gain_db, band.q, band.bw,
                                               band.slope))

    def reset(self):
        for f in self._filters:
            f.reset()

    def process(self, x):
        x = np.asarray(x)
        y = x
        for band, f in zip(self.bands, self._filters):
            if band.enabled:
                y = f.process(y)
        return y

    def response(self, freqs):
        """Combined complex response of the enabled bands."""
        h = np.ones(len(np.atleast_1d(freqs)), dtype=complex)
        for band in self.bands:
            if band.enabled:
                h = h * frequency_response(*coefficients(band.kind, self.rate, band.freq, band.gain_db, band.q,
                                                         band.bw, band.slope), freqs, self.rate)
        return h
