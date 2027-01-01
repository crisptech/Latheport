"""FLAC export for the sound editor, from RFC 9639 alone, numpy only. Streaming: an hour saves in flat memory.

    save_flac(tl, out, bits=16, progress=None, rack=(), level=5, tags=None) -> dict

16 or 24 bit, 1 to 8 channels, lossless. The timeline (through the effects rack when one is on) is read in order on
the calling thread, cut into frames of 4096 samples, and each piece of frames is coded on a pool of at most 8
threads; the frames are written, and the MD5 of the samples updated, in order. Only a bounded number of pieces are in
flight, so memory does not grow with the length.

What is in the file: STREAMINFO (with the MD5 of the interleaved little-endian samples, the frame size range and the
sample count), a SEEKTABLE with a point about every 10 s at frame starts, VORBIS_COMMENT, then the frames: constant,
verbatim, fixed (orders 0 to 4) and LPC subframes with wasted bits, Rice residuals in 2^p partitions, stereo as
left/right, left/side, side/right or mid/side, whichever is smallest, with CRC-8 headers and CRC-16 footers.
STREAMINFO and SEEKTABLE are reserved first and filled in by seeking back at the end. The file is written under a
temporary name beside `out` and renamed at the end, so a failure or a cancel never leaves a half file under the name.

Integers come from the float32 frames by `model.encode`'s rounding and clipping, so a 16-bit source saved at 16 bits
with no edits comes back sample for sample. Any other sound is dithered at 16 bits, as in the WAV export.

`level` 0 to 8 sets the LPC order (0 = fixed predictors only, 8 and 12 at the top) and the deepest partition order.
Channels are written in the timeline's order (the RFC's own order for 1 to 6 channels).

The frames are coded by reelport's compiled coder (`flac_frames`, reelport/src/sound/flac_enc.rs) when the library has
it, else by the numpy code below; the two make the same bytes. For that, every floating-point step that decides
something is done here in one fixed order, with plain adds, multiplies and divides and no library function: the
window's cosine (a series and a recurrence), the base 2 logarithms (a series), the autocorrelation sums (8 lanes
added in order, then joined as a tree) and the dot products of the Levinson recursion (added in order). Change one
side and the other must follow (tests/test_sound_flac.py compares the two byte for byte).
"""

from __future__ import annotations

import functools
import hashlib
import math
import os
import struct
from array import array
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import model
from . import rack as fxrack

BLOCK = 4096
READ = 1 << 16  # frames read per step (an envelope is made in float32 per read, so this fixes the rounding)
PIECE_BLOCKS = 16  # frames of 4096 coded per task
MAX_WORKERS = 8
# level -> (largest LPC order, deepest partition order, try two LPC orders)
LEVELS = {0: (0, 3, False), 1: (0, 4, False), 2: (0, 5, False), 3: (6, 4, False), 4: (8, 4, False), 5: (8, 5, False),
          6: (8, 6, True), 7: (12, 6, True), 8: (12, 7, True)}
_RATE_CODES = {88200: 1, 176400: 2, 192000: 3, 8000: 4, 16000: 5, 22050: 6, 24000: 7, 32000: 8, 44100: 9, 48000: 10,
               96000: 11}
_BPS_CODES = {8: 1, 12: 2, 16: 4, 20: 5, 24: 6, 32: 7}
VENDOR = "Latheport"
SEEK_EVERY_S = 10


def _crc_table(poly: int, width: int) -> list:
    top = 1 << (width - 1)
    mask = (1 << width) - 1
    table = []
    for i in range(256):
        c = i << (width - 8)
        for _ in range(8):
            c = ((c << 1) ^ poly) & mask if c & top else (c << 1) & mask
        table.append(c)
    return table


_CRC8 = _crc_table(0x07, 8)
_CRC16 = np.array(_crc_table(0x8005, 16), dtype=np.int32)


def crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c = _CRC8[c ^ b]
    return c


def crc16_many(frames: list) -> list:
    """CRC-16 (0x8005, start 0) of each byte string. Leading zero bytes do not change it, so the strings are
    padded on the left to one length and every frame advances together, one byte column at a time."""
    out = []
    for lo in range(0, len(frames), 256):
        group = frames[lo:lo + 256]
        width = max(len(f) for f in group)
        grid = np.zeros((len(group), width), dtype=np.uint8)
        for i, f in enumerate(group):
            grid[i, width - len(f):] = np.frombuffer(f, dtype=np.uint8)
        state = np.zeros(len(group), dtype=np.int32)
        for c in range(width):
            state = ((state << 8) & 0xFFFF) ^ _CRC16[(state >> 8) ^ grid[:, c]]
        out.extend(int(s) for s in state)
    return out


def _ubits(value: int, n: int) -> np.ndarray:
    """The low n bits of value, most significant first."""
    if n == 0:
        return np.zeros(0, dtype=np.uint8)
    return np.frombuffer(format(value & ((1 << n) - 1), f"0{n}b").encode(), dtype=np.uint8) - 48


def _sbits(values: np.ndarray, n: int) -> np.ndarray:
    """Each value as n two's-complement bits, in order."""
    if len(values) == 0 or n == 0:
        return np.zeros(0, dtype=np.uint8)
    shifts = np.arange(n - 1, -1, -1, dtype=np.int64)
    return ((values.astype(np.int64)[:, None] >> shifts) & 1).astype(np.uint8).ravel()


def _utf8_number(v: int) -> bytes:
    """RFC 9639 coded number: UTF-8 style, up to 7 bytes."""
    if v < 0x80:
        return bytes([v])
    for n, limit in ((2, 1 << 11), (3, 1 << 16), (4, 1 << 21), (5, 1 << 26), (6, 1 << 31), (7, 1 << 36)):
        if v < limit:
            lead = (0xFF << (8 - n)) & 0xFF
            out = [lead | (v >> (6 * (n - 1)))]
            out += [0x80 | ((v >> (6 * i)) & 0x3F) for i in range(n - 2, -1, -1)]
            return bytes(out)
    raise ValueError("frame number too large")


# ---- residual coding ----

def _zigzag(r: np.ndarray) -> np.ndarray:
    return np.where(r >= 0, r << 1, ((-r) << 1) - 1)


def _rice_plan(res: np.ndarray, order: int, max_p: int):
    """Cheapest partitioning of a residual: (bits, p, ks, counts, method) or None if a value is too big."""
    if len(res) and np.abs(res).max() >= (1 << 31):
        return None
    n = len(res) + order
    u = _zigzag(res)
    best, worse = None, 0
    for p in range(max_p + 1):
        size = n >> p
        if n % (1 << p) or size <= order:
            continue
        starts = np.arange(1 << p, dtype=np.int64) * size
        starts[1:] -= order
        counts = np.diff(np.append(starts, len(res)))
        sums = np.add.reduceat(u, starts)
        mean = np.maximum(sums / counts, 1e-9)
        m, e = np.frexp(mean * 0.6931)  # log2 rounded: the exponent that puts the mantissa in sqrt(1/2) to sqrt(2)
        k0 = np.where(m < _SQRT_HALF, e - 1, e).astype(np.int64)
        cand = np.clip(k0[None, :] + np.array([[-1], [0], [1]]), 0, 30)
        cost3 = counts * (cand + 1) + (sums >> cand)
        pick = cost3.argmin(axis=0)
        cols = np.arange(len(sums))
        ks, cost = cand[pick, cols], cost3[pick, cols]
        method = 1 if ks.max() > 14 else 0
        total = int(cost.sum()) + (4 + method) * len(ks)
        if best is None or total < best[0]:
            best, worse = (total, p, ks, counts, method), 0
        else:
            worse += 1
            if worse == 2:
                break
    if best is None:
        return None
    total, p, ks, counts, method = best
    exact = int((u >> np.repeat(ks, counts)).sum() + (counts * (ks + 1)).sum()) + (4 + method) * len(ks)
    return 6 + exact, p, ks, counts, method


def _rice_bits(res: np.ndarray, plan) -> np.ndarray:
    """The coded residual: method, partition order, then each partition's parameter and Rice codes."""
    _, p, ks, counts, method = plan
    head = np.concatenate([_ubits(method, 2), _ubits(p, 4)])
    h = 4 + method
    u = _zigzag(res)
    parts = len(ks)
    kper = np.repeat(ks, counts)
    q = u >> kper
    widths = q + 1 + kper
    csum = np.concatenate(([0], np.cumsum(widths)))
    pid = np.repeat(np.arange(parts), counts)
    first = np.cumsum(counts) - counts
    sample_start = csum[:-1] + h * (pid + 1)
    head_start = csum[first] + h * np.arange(parts)
    bits = np.zeros(int(csum[-1]) + h * parts, dtype=np.uint8)
    bits[sample_start + q] = 1
    hp = np.arange(h)
    bits[head_start[:, None] + hp] = (ks[:, None] >> (h - 1 - hp)) & 1
    total_low = int(kper.sum())
    if total_low:
        local = np.arange(total_low) - np.repeat(np.cumsum(kper) - kper, kper)
        shift = np.repeat(kper, kper) - 1 - local
        bits[np.repeat(sample_start + q + 1, kper) + local] = (np.repeat(u, kper) >> shift) & 1
    return np.concatenate([head, bits])


# ---- subframes ----

_SQRT_HALF = 0.7071067811865476  # 2 ** -0.5 as a double
_COS_FACT = (1.0, 2.0, 24.0, 720.0, 40320.0, 3628800.0, 479001600.0, 87178291200.0, 20922789888000.0)  # (2k)!


def _cos_series(t: float) -> float:
    """cos(t) for small t by its Taylor series, Horner form."""
    u = t * t
    coef = [(1.0 if k % 2 == 0 else -1.0) / _COS_FACT[k] for k in range(9)]
    p = coef[8]
    for k in range(7, -1, -1):
        p = p * u + coef[k]
    return p


@functools.lru_cache(maxsize=16)
def _window(n: int) -> np.ndarray:
    """Tukey window with alpha 0.5. The ramp is cos(pi i / edge) by the Chebyshev recurrence from the series' cos(pi /
    edge), so no library cosine is involved."""
    w = np.ones(n)
    edge = n // 4
    if edge:
        c = [1.0] * edge
        if edge > 1:
            c[1] = _cos_series(math.pi / edge)
            two = 2.0 * c[1]
            for i in range(2, edge):
                c[i] = two * c[i - 1] - c[i - 2]
        ramp = 0.5 - 0.5 * np.array(c)
        w[:edge], w[n - edge:] = ramp, ramp[::-1]
    w.setflags(write=False)
    return w


def _split(x: float) -> tuple[float, int]:
    """x = m * 2**e with m in sqrt(1/2) to sqrt(2), for a positive normal x."""
    m, e = math.frexp(x)
    if m < _SQRT_HALF:
        m, e = m * 2.0, e - 1
    return m, e


def _log2(x: float) -> float:
    """Base 2 logarithm: the exponent and a series of artanh((m - 1) / (m + 1)) for the mantissa."""
    m, e = _split(x)
    s = (m - 1.0) / (m + 1.0)
    z = s * s
    p = 1.0 / 17.0
    p = p * z + 1.0 / 15.0
    p = p * z + 1.0 / 13.0
    p = p * z + 1.0 / 11.0
    p = p * z + 1.0 / 9.0
    p = p * z + 1.0 / 7.0
    p = p * z + 1.0 / 5.0
    p = p * z + 1.0 / 3.0
    p = p * z + 1.0
    return e + 2.8853900817779268 * s * p


def _autocorr(x: np.ndarray, top: int) -> list[float]:
    """Autocorrelation at lags 0 to top. Each sum is made in 8 interleaved lanes (lane j takes the products at
    positions j, j + 8, ...), each lane added in order (numpy adds the rows of a 2-D array one after another when it
    reduces over the first axis), the lanes joined as ((0+4) + (2+6)) + ((1+5) + (3+7))."""
    n = len(x)
    buf = np.zeros(-(-n // 8) * 8)
    out = []
    for k in range(top + 1):
        m = n - k
        np.multiply(x[:m], x[k:], out=buf[:m])
        buf[m:] = 0.0
        lane = np.add.reduce(buf.reshape(-1, 8), axis=0)
        four = lane[:4] + lane[4:]
        two = four[:2] + four[2:]
        out.append(float(two[0] + two[1]))
    return out


def _levinson(r: list[float], top: int):
    """Predictor coefficients (x[n] ~ sum c[j] x[n-j]) and the error, for every order up to top."""
    a = [0.0] * (top + 1)
    a[0] = 1.0
    err = r[0]
    coefs, errs = [None], [err]
    for m in range(1, top + 1):
        if err <= 0:
            break
        dot = 0.0
        for j in range(1, m):
            dot += a[j] * r[m - j]
        k = -(r[m] + dot) / err
        old = a[:]
        for j in range(1, m):
            a[j] = old[j] + k * old[m - j]
        a[m] = k
        err *= 1 - k * k
        coefs.append([-a[j] for j in range(1, m + 1)])
        errs.append(err)
    return coefs, errs


def _precision(n: int) -> int:
    for limit, p in ((192, 7), (384, 8), (576, 9), (1152, 10), (2304, 11), (4608, 12)):
        if n <= limit:
            return p
    return 13


def _quantise(c: list[float], prec: int):
    """Integer coefficients and shift for float ones, or None."""
    if not all(math.isfinite(v) for v in c):
        return None
    cmax = max(abs(v) for v in c)
    if not cmax > 0:
        return None
    shift = min(prec - 1 - math.frexp(cmax)[1], 15)
    if shift < 0:
        return None
    lim = 1 << (prec - 1)
    q, err = [], 0.0
    scale = float(1 << shift)
    for v in c:
        v = v * scale + err
        r = int(min(max(round(v), -lim), lim - 1))
        err = v - r
        q.append(r)
    return np.array(q, dtype=np.int64), int(shift)


def _lpc_residual(x: np.ndarray, q: np.ndarray, shift: int) -> np.ndarray:
    order, n = len(q), len(x)
    acc = np.zeros(n - order, dtype=np.int64)
    for j in range(1, order + 1):
        acc += q[j - 1] * x[order - j:n - j]
    return x[order:] - (acc >> shift)


def _plan_channel(x: np.ndarray, bps: int, cfg) -> tuple:
    """Cheapest way to code one channel: (bits, kind, data). Wasted bits are taken off first."""
    n = len(x)
    if n and (x == x[0]).all():
        return 8 + bps, "constant", {"value": int(x[0]), "bps": bps, "wasted": 0}
    orv = int(np.bitwise_or.reduce(x)) if n else 0
    wasted = (orv & -orv).bit_length() - 1 if orv else 0
    if wasted:
        x = x >> wasted
        bps -= wasted
    base = 8 + wasted
    best = (base + n * bps, "verbatim", {"x": x, "bps": bps, "wasted": wasted})
    max_lpc, max_p, two = cfg

    def consider(order, res, kind, extra_bits, data):
        nonlocal best
        plan = _rice_plan(res, order, max_p)
        if plan is None:
            return
        bits = base + bps * order + extra_bits + plan[0]
        if bits < best[0]:
            best = (bits, kind, dict(data, x=x, bps=bps, wasted=wasted, order=order, res=res, plan=plan))

    # LPC
    top = min(max_lpc, n - 1)
    if top >= 1 and n >= 32:
        r = _autocorr(x.astype(np.float64) * _window(n), top)
        if r[0] > 0:
            r[0] *= 1 + 1e-9
            coefs, errs = _levinson(r, top)
            prec = min(15, _precision(n) + (2 if bps > 16 else 0))
            score = {m: 0.5 * n * _log2(max(errs[m], 1e-9)) + m * (bps + prec) for m in range(1, len(coefs))}
            if score:
                orders = [min(score, key=score.get)]
                if two and top in score and top not in orders:
                    orders.append(top)
                for m in orders:
                    quant = _quantise(coefs[m], prec)
                    if quant is None:
                        continue
                    q, shift = quant
                    consider(m, _lpc_residual(x, q, shift), "lpc", 9 + prec * m,
                             {"q": q, "shift": shift, "prec": prec})
    # fixed predictors; when LPC is already cheaper by more than its own side information, skip the exact count
    diffs, d = [], x
    for o in range(5):
        if n <= o:
            break
        diffs.append(d)
        d = np.diff(d)
    if diffs:
        sums = [int(np.abs(df).sum()) for df in diffs]
        o = min(range(len(diffs)), key=sums.__getitem__)
        if best[1] != "lpc":
            consider(o, diffs[o], "fixed", 0, {})
        else:
            lpc_sum = int(np.abs(best[2]["res"]).sum())
            overhead = best[2]["order"] * (bps + best[2]["prec"]) + 9
            if n * _log2((sums[o] + 1) / (lpc_sum + 1)) < overhead + 16:
                consider(o, diffs[o], "fixed", 0, {})
    return best


def _emit_channel(plan: tuple) -> list:
    """Bit arrays of one subframe."""
    _, kind, d = plan
    wasted, bps = d["wasted"], d["bps"]
    code = {"constant": 0, "verbatim": 1}.get(kind)
    if code is None:
        code = 8 + d["order"] if kind == "fixed" else 31 + d["order"]
    out = [_ubits((code << 1) | (1 if wasted else 0), 8)]  # pad bit 0, type, wasted flag
    if wasted:
        out.append(_ubits(1, wasted))  # unary (wasted - 1) zeros, then a one
    if kind == "constant":
        out.append(_sbits(np.array([d["value"]]), bps))
    elif kind == "verbatim":
        out.append(_sbits(d["x"], bps))
    else:
        order = d["order"]
        out.append(_sbits(d["x"][:order], bps))
        if kind == "lpc":
            out += [_ubits(d["prec"] - 1, 4), _ubits(d["shift"], 5), _sbits(d["q"], d["prec"])]
        out.append(_rice_bits(d["res"], d["plan"]))
    return out


# ---- frames and metadata ----

def _frame_header(index: int, n: int, rate: int, code: int, bps: int) -> bytes:
    if n in (192, 576, 1152, 2304, 4608):
        bs_code, bs_extra = {192: 1, 576: 2, 1152: 3, 2304: 4, 4608: 5}[n], b""
    elif n >= 256 and n & (n - 1) == 0 and n <= 32768:
        bs_code, bs_extra = 8 + n.bit_length() - 9, b""
    elif n <= 256:
        bs_code, bs_extra = 6, bytes([n - 1])
    else:
        bs_code, bs_extra = 7, struct.pack(">H", n - 1)
    head = bytes([0xFF, 0xF8, (bs_code << 4) | _RATE_CODES.get(rate, 0), (code << 4) | (_BPS_CODES.get(bps, 0) << 1)])
    head += _utf8_number(index) + bs_extra
    return head + bytes([crc8(head)])


def _block(kind: int, data: bytes, last: bool) -> bytes:
    if len(data) >= 1 << 24:
        raise ValueError("metadata block over 16 MiB")
    return bytes([(0x80 if last else 0) | kind]) + len(data).to_bytes(3, "big") + data


def _vorbis(tags: dict | None) -> bytes:
    items = [f"{k}={v}" for k, v in (tags or {}).items()]
    vendor = VENDOR.encode()
    out = struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(items))
    for it in items:
        raw = it.encode("utf-8")
        out += struct.pack("<I", len(raw)) + raw
    return out


def _streaminfo(lo, hi, min_f, max_f, rate, channels, bits, total, md5) -> bytes:
    v = lo
    for value, width in ((hi, 16), (min_f, 24), (max_f, 24), (rate, 20), (channels - 1, 3), (bits - 1, 5),
                         (total, 36)):
        v = (v << width) | value
    return v.to_bytes(18, "big") + md5


def _seek_blocks(total: int, rate: int) -> list[int]:
    """The frame numbers that get a seek point: the frame holding every SEEK_EVERY_S-th second."""
    last = -(-total // BLOCK) - 1
    return sorted({min(t // BLOCK, last) for t in range(0, total, SEEK_EVERY_S * rate)})


def _seek_table(points: list[tuple[int, int, int]], room: int) -> bytes:
    """`points` (sample, byte offset, samples in frame), padded with placeholder points up to `room` of them."""
    body = b"".join(struct.pack(">QQH", *p) for p in points[:room])
    return body + struct.pack(">QQH", 0xFFFFFFFFFFFFFFFF, 0, 0) * (room - len(points[:room]))


# ---- coding ----

def _ints(x: np.ndarray, bits: int) -> tuple[np.ndarray, np.ndarray]:
    """(int32 samples, their interleaved little-endian bytes as a uint8 array) from float32 frames, rounded and
    clipped as the WAV export does (`model.encode`; at 24 bits the same steps are done here, which skips the
    three-byte packing the WAV needs and that this would only undo). `x` may be changed."""
    if bits == 16:
        q = model.encode(x, 16)
        return q.astype(np.int32), q.view(np.uint8).reshape(-1)
    top = 1 << (bits - 1)
    y = x.astype(np.float64)
    y *= top
    np.rint(y, out=y)
    np.clip(y, -top, top - 1, out=y)
    q = y.astype(np.int32)
    return q, np.ascontiguousarray(q.view(np.uint8).reshape(-1, 4)[:, :3]).reshape(-1)


def library():
    """reelport when it can code frames (`flac_frames`), else None (an older or missing DLL, not Windows)."""
    try:
        import reelport
        reelport.lib()
    except Exception:  # noqa: BLE001 - no DLL, an older one: the numpy coder does it
        return None
    return reelport if hasattr(reelport, "flac_frames") else None


_MODE_NAMES = ("LR", "LS", "SR", "MS", "independent")
_KIND_NAMES = ("constant", "verbatim", "fixed", "lpc")


def _code_piece(first: int, pcm: np.ndarray, bits: int, rate: int, level: int):
    """The frames of `pcm` (frames x channels, whole blocks and maybe a short last one), numbered from `first`:
    ([frame bytes], stereo modes used, subframe kinds used). By reelport when it has the coder, else by numpy."""
    lib = library()
    if lib is None:
        return _code_python(first, pcm, bits, rate, level)
    made = lib.flac_frames(np.ascontiguousarray(pcm, dtype=np.int32), rate, bits, first, BLOCK, level)
    data, at, frames = memoryview(made.data), 0, []
    for size in made.sizes:
        frames.append(data[at:at + size].tobytes())
        at += size
    return (frames, Counter({k: v for k, v in zip(_MODE_NAMES, made.modes, strict=True) if v}),
            Counter({k: v for k, v in zip(_KIND_NAMES, made.kinds, strict=True) if v}))


def _code_python(first: int, pcm: np.ndarray, bits: int, rate: int, level: int):
    """`_code_piece` in numpy."""
    pcm = pcm.astype(np.int64)
    cfg = LEVELS[level]
    channels = pcm.shape[1]
    payloads, modes, kinds = [], Counter(), Counter()
    for k, start in enumerate(range(0, len(pcm), BLOCK)):
        part = pcm[start:start + BLOCK]
        n = len(part)
        if channels == 2:
            left, right = part[:, 0], part[:, 1]
            mid, side = (left + right) >> 1, left - right
            signals = {"L": (left, bits), "R": (right, bits), "M": (mid, bits), "S": (side, bits + 1)}
            plans = {}

            def plan_of(ch, plans=plans, signals=signals):
                if ch not in plans:
                    plans[ch] = _plan_channel(*signals[ch], cfg)
                return plans[ch]

            pairs = {"LR": ("L", "R"), "LS": ("L", "S"), "SR": ("S", "R"), "MS": ("M", "S")}
            if level >= 6:  # every mode planned in full, the smallest kept
                mode = min(pairs, key=lambda m: sum(plan_of(ch)[0] for ch in pairs[m]))
            else:  # cheap guess from the size of the 2nd differences, then plan only the two channels used
                guess = {ch: int(np.abs(np.diff(sig, 2)).sum()) if n > 2 else int(np.abs(sig).sum())
                         for ch, (sig, _) in signals.items()}
                mode = min(pairs, key=lambda m: sum(guess[ch] for ch in pairs[m]))
            chosen, code = pairs[mode], {"LR": 1, "LS": 8, "SR": 9, "MS": 10}[mode]
            for ch in chosen:
                plan_of(ch)
        else:
            chosen = [str(i) for i in range(channels)]
            plans = {str(i): _plan_channel(part[:, i], bits, cfg) for i in range(channels)}
            code, mode = channels - 1, "independent"
        modes[mode] += 1
        head = _frame_header(first + k, n, rate, code, bits)
        pieces = [np.unpackbits(np.frombuffer(head, dtype=np.uint8))]
        for ch in chosen:
            pieces += _emit_channel(plans[ch])
            kinds[plans[ch][1]] += 1
        flat = np.concatenate(pieces)
        flat = np.concatenate([flat, np.zeros(-len(flat) % 8, dtype=np.uint8)])
        payloads.append(np.packbits(flat).tobytes())
    crcs = crc16_many(payloads) if payloads else []
    return [p + struct.pack(">H", c) for p, c in zip(payloads, crcs)], modes, kinds


def save_flac(tl: model.Timeline, out: str | os.PathLike[str], bits: int = 16,
              progress: Callable[[float], None] | None = None, rack: tuple = (), level: int = 5,
              tags: dict | None = None) -> dict:
    """The timeline as a FLAC of 16 or 24 bits, through the effects `rack` when one is on. `tags` are Vorbis
    comments (name to text). Returns counts: frames, bytes, stereo modes, subframe kinds, MD5 (hex)."""
    if bits not in (16, 24):
        raise ValueError("bits is 16 or 24")
    if level not in LEVELS:
        raise ValueError("level is 0 to 8")
    ch, n, rate = tl.channels, len(tl), tl.rate
    if not 1 <= ch <= 8:
        raise ValueError("FLAC holds 1 to 8 channels")
    if not 1 <= rate <= 655350:
        raise ValueError("sample rate out of range for FLAC")
    dither = model.Dither(ch) if model.Dither.needed(tl, bits, rack) else None
    out = Path(out)
    tmp = out.with_name(f"{out.name}.{os.getpid()}.part")
    seek_at = _seek_blocks(n, rate)
    want = set(seek_at)
    room = len(seek_at)
    comment = _vorbis(tags)
    head_len = 4 + 4 + 34 + (4 + 18 * room if room else 0) + 4 + len(comment)
    workers = max(1, min(MAX_WORKERS, os.cpu_count() or 4))
    step = PIECE_BLOCKS * BLOCK
    md5 = hashlib.md5()
    modes, kinds = Counter(), Counter()
    offsets: dict[int, int] = {}  # frame number -> byte offset from the first frame, for the seek points
    sizes = array("I")  # every frame's size in bytes (4 bytes a frame)
    state = {"frames": 0, "pos": 0, "done": 0}
    flying: deque = deque()
    hashing: deque = deque()  # the MD5 is updated, in order, on a thread of its own

    def drain(f, pool_limit: int) -> None:
        while len(flying) > pool_limit:
            fut, first, count = flying.popleft()
            frames, m, k = fut.result()
            modes.update(m)
            kinds.update(k)
            for i, data in enumerate(frames):
                if first + i in want:
                    offsets[first + i] = state["pos"]
                state["pos"] += len(data)
                sizes.append(len(data))
                f.write(data)
            state["frames"] += len(frames)
            state["done"] += count
            if progress and n:
                progress(min(1.0, state["done"] / n))

    try:
        with open(tmp, "wb") as f, ThreadPoolExecutor(workers) as pool, ThreadPoolExecutor(1) as hasher:
            f.write(b"\0" * head_len)  # STREAMINFO, SEEKTABLE and the comments are written last
            index, rest = 0, np.zeros((0, ch), np.int32)

            def submit(pcm: np.ndarray) -> None:
                nonlocal index
                flying.append((pool.submit(_code_piece, index, pcm, bits, rate, level), index, len(pcm)))
                index += -(-len(pcm) // BLOCK)
                drain(f, 2 * workers)

            try:
                for x in (fxrack.stream(tl, 0, n, rack, READ) if n else ()):
                    q, raw = _ints(dither(x) if dither else x, bits)
                    hashing.append(hasher.submit(md5.update, raw))
                    while len(hashing) > 8:
                        hashing.popleft().result()
                    rest = np.concatenate([rest, q]) if len(rest) else q
                    while len(rest) >= step:
                        submit(rest[:step])
                        rest = rest[step:]
                    rest = rest.copy()  # not a view of a long buffer
                if len(rest):
                    submit(rest)
                drain(f, 0)
                while hashing:
                    hashing.popleft().result()
            except BaseException:
                for item in flying:
                    item[0].cancel()
                for h in hashing:
                    h.cancel()
                raise
            total = state["done"]
            if total != n:
                raise RuntimeError(f"the timeline gave {total} frames, not {n}")
            block = max(16, min(BLOCK, total))  # a short last frame is allowed, so the minimum is the block size too
            info = _streaminfo(block, block, min(sizes, default=0), max(sizes, default=0), rate, ch, bits,
                               total, md5.digest())
            blocks = [_block(0, info, False)]
            if room:
                points = [(i * BLOCK, offsets[i], min(BLOCK, total - i * BLOCK)) for i in seek_at]
                blocks.append(_block(3, _seek_table(points, room), False))
            blocks.append(_block(4, comment, True))
            header = b"fLaC" + b"".join(blocks)
            if len(header) != head_len:
                raise RuntimeError("the FLAC header grew after its room was reserved")
            f.seek(0)
            f.write(header)
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if progress:
        progress(1.0)
    return {"frames": state["frames"], "bytes": head_len + state["pos"], "modes": dict(modes), "kinds": dict(kinds),
            "frame_sizes": sizes, "md5": md5.hexdigest()}
