"""M6 stage 8 (and 8b): playback speed with the pitch kept and the equalizer, reelport against VLC 3.0.24.

    python benchmarks/scorecard/m6dsp.py [--only speed,eq,cpu,live] [--out benchmarks/scorecard/results/m6-speed-eq.json]
        [--work DIR]

reelport runs its own sound pipeline offline (examples/dsp.exe: the decoder, mixer, resampler, stretcher,
equalizer, volume and limiter code the sound thread runs, taken in 10 ms pieces); VLC is a black box driven
through its command line (--rate for its default time stretch, --audio-filter=equalizer with --equalizer-bands and
--equalizer-preamp) writing what it would play through its afile output (32-bit float WAV). Test signals are made
here at 48 kHz stereo (the device rate) and nothing is played aloud. The CPU part plays the files in real time
silently (live: reelport through its Python package at volume 0.001, VLC's Qt player with --gain=0), taking turns.

Speed (judged at 0.5x, 1.5x and 2x; 0.25x and 4x reported):
  pitch      440 Hz and 1 kHz sines, frequency by phase regression over the middle half: within 1 cent
  mix pitch  mixes of equal sines (220+1000+3000 Hz; 110+2000 Hz; 131/165/196/262/330 Hz), each tone's frequency by
             a Hann FFT peak with parabolic refinement over the middle half: reelport's worst tone no more than VLC's
             worst tone + 1 cent
  end        the output's length (frames written) against round(input frames / speed): within 1 frame
  length     two 2 kHz marker bursts 10 s apart: their distance in the output over the input's, within 0.1 % of 1/speed
  clicks     2-sample clicks every 250 ms over -60 dBFS noise: each found once (none doubled or missing) and the
             onset smear (energy envelope above -20 dB of its peak, 0.25 ms smoothing, minus the input's) median
             <= 2 ms and not worse than VLC's
  quality    a chord (3 notes x 6 harmonics, slow envelope) against its synthesis at the target length:
             log-spectral distance <= 2.0 dB
  changes    reelport only (VLC has no command-line speed change): a 440 Hz sine with the speed changed every
             0.5 s: no 5 ms block 40 dB below the tone, energy above 3 kHz at most -60 dB below the tone
Equalizer:
  response   stepped sines at the 10 centres for every preset, each band alone at +-12 dB, alternating +-12 dB:
             within 0.1 dB of band + preamp (VLC measured the same way with the same gains: reported)
  clipping   pink noise peaking at -1 dBFS and a 0 dBFS sweep through boosting presets with preamp 0: no sample
             above full scale
  changes    preset switches and on/off on a 440 Hz sine: energy above 3 kHz at most -60 dB below the tone
Controls that must fail: plain resampling (pitch, mix pitch, quality; it must also read 1200 log2(speed) cents on
every tone of the mixes, so the measure works), the stretcher at speed x 1.01 (or / 1.01 at 4x, the top speed; length), the onset rule off
(clicks, reported), a stretcher restarted on each speed change (changes), one band 1 dB wrong (response), the
limiter off (clipping), an instant equalizer switch with its state reset (changes). The end line's control (whole
hops to the end, as stage 8 did) is a unit test in reelport (stretch.rs).
About 20 minutes (VLC's afile output runs close to real time).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from scipy import signal

sys.path.insert(0, str(Path(__file__).resolve().parent))

import players

ROOT = players.ROOT
WORK = ROOT / "work" / "m6" / "stage8" / "dsp"
MIXES = {"220+1000+3000": (220.0, 1000.0, 3000.0), "110+2000": (110.0, 2000.0), "chord": (131.0, 165.0, 196.0, 262.0, 330.0)}
DSP = ROOT.parent / "reelport" / "target" / "release" / "examples" / "dsp.exe"
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m6-speed-eq.json"
RATE = 48000
JUDGED = (0.5, 1.5, 2.0)
SPEEDS = (0.25, 0.5, 1.5, 2.0, 4.0)
FREQS = (60, 170, 310, 600, 1000, 3000, 6000, 12000, 14000, 16000)
# reelport's presets (sound/eq.rs) as (preamp, bands)
PRESETS = {
    "flat": (0, [0] * 10), "bass": (-4, [7, 6, 4, 2, 0, 0, 0, 0, 0, 0]), "treble": (-4, [0, 0, 0, 0, 0, 2, 4, 6, 7, 7]),
    "bass and treble": (-4, [6, 5, 2, 0, -1, 0, 2, 5, 6, 6]), "vocal": (-2, [-3, -2, 0, 2, 4, 4, 3, 1, 0, 0]),
    "speech": (-1, [-8, -5, -2, 1, 3, 3, 2, 0, -2, -4]), "rock": (-3, [5, 4, 2, -1, -2, -1, 2, 4, 5, 5]),
    "pop": (-2, [-1, 1, 3, 4, 3, 0, -1, -1, -1, -1]), "dance": (-4, [7, 5, 2, 0, 0, -2, -2, 0, 2, 3]),
    "jazz": (-2, [3, 2, 1, 2, -1, -1, 0, 1, 2, 3]), "classical": (0, [0, 0, 0, 0, 0, 0, -2, -4, -4, -5]),
    "soft": (0, [2, 1, 0, -1, -2, -1, 1, 2, 3, 3]), "headphones": (-3, [4, 3, 1, 0, -1, 1, 3, 4, 5, 5]),
    "loudness": (-5, [8, 6, 3, 0, 0, 0, 1, 3, 4, 4])}


# ---- files ---------------------------------------------------------------------------------------------------------
def write_wav(path: Path, x: np.ndarray, rate: int = RATE) -> Path:
    x = np.asarray(x, np.float32)
    if x.ndim == 1:
        x = np.stack([x, x], 1)
    data = x.tobytes()
    ch = x.shape[1]
    with open(path, "wb") as f:
        f.write(b"RIFF" + (36 + len(data)).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little"))
        f.write((3).to_bytes(2, "little") + ch.to_bytes(2, "little") + rate.to_bytes(4, "little"))
        f.write((rate * ch * 4).to_bytes(4, "little") + (ch * 4).to_bytes(2, "little") + (32).to_bytes(2, "little"))
        f.write(b"data" + len(data).to_bytes(4, "little") + data)
    return path


def read_wav(path: Path) -> np.ndarray:
    """Left channel of a WAV (32-bit float or 16-bit) as float64."""
    b = path.read_bytes()
    pos, fmt, ch, bits = 12, 1, 2, 16
    while pos + 8 <= len(b):
        kind, size = b[pos:pos + 4], int.from_bytes(b[pos + 4:pos + 8], "little")
        body = b[pos + 8:pos + 8 + size]
        if kind == b"fmt ":
            fmt, ch, bits = int.from_bytes(body[0:2], "little"), int.from_bytes(body[2:4], "little"), int.from_bytes(body[14:16], "little")
            if fmt == 0xFFFE:
                fmt = int.from_bytes(body[24:26], "little")
        elif kind == b"data":
            dt = np.float32 if (fmt == 3 and bits == 32) else np.int16
            x = np.frombuffer(body[: len(body) // (ch * (bits // 8)) * ch * (bits // 8)], dt).astype(np.float64)
            if dt == np.int16:
                x /= 32768.0
            return x.reshape(-1, ch)[:, 0]
        pos += 8 + size + (size & 1)
    raise ValueError(f"{path}: no data")


def tone(f: float, seconds: float, amp: float = 0.1) -> np.ndarray:
    return amp * np.sin(2 * np.pi * f * np.arange(int(seconds * RATE)) / RATE)


def burst(f: float = 2000.0, ms: float = 10.0, amp: float = 0.3) -> np.ndarray:
    n = int(ms * RATE / 1000)
    return amp * np.hanning(n) * np.sin(2 * np.pi * f * np.arange(n) / RATE)


def noise(seconds: float, amp: float, seed: int = 1) -> np.ndarray:
    return np.random.default_rng(seed).uniform(-amp, amp, int(seconds * RATE))


def chord(seconds: float, amp: float = 0.04, base: float = 6.0) -> np.ndarray:
    """Three notes x six harmonics under a slow envelope (at the base length of 6 s: 0.2 s of silence, a rise
    over 0.3 s, a hold, a fall over the last 0.5 s). Made at another length, the envelope is scaled in time and
    the partials are not: the ideal time-scaled version of the 6 s signal."""
    t = np.arange(int(seconds * RATE)) / RATE
    x = np.zeros_like(t)
    for f0 in (220.0, 277.18, 329.63):
        for h in range(1, 7):
            x += np.sin(2 * np.pi * f0 * h * t + h) / h
    tb = t * base / seconds
    u = np.clip((tb - 0.2) / 0.3, 0, 1) * np.clip((base - tb) / 0.5, 0, 1)
    return amp * x * u


def clicks(seconds: float = 6.0, every: float = 0.25) -> tuple[np.ndarray, list[float]]:
    x = noise(seconds, 0.001, 7)
    at = []
    t = 0.3
    while t < seconds - 0.3:
        i = int(t * RATE)
        x[i], x[i + 1] = 0.8, -0.6
        at.append(t)
        t += every
    return x, at


def signals() -> dict[str, Path]:
    WORK.mkdir(parents=True, exist_ok=True)
    marks = noise(12.0, 0.003, 3)
    b = burst()
    for t in (1.0, 11.0):
        i = int(t * RATE) - len(b) // 2
        marks[i:i + len(b)] += b
    cl, _ = clicks()
    out = {"sine440": write_wav(WORK / "sine440.wav", tone(440, 8)),
           "sine1000": write_wav(WORK / "sine1000.wav", tone(1000, 8)),
           "marks": write_wav(WORK / "marks.wav", marks),
           "clicks": write_wav(WORK / "clicks.wav", cl),
           "chord": write_wav(WORK / "chord.wav", chord(6.0)),
           "sine440long": write_wav(WORK / "sine440-4s.wav", tone(440, 4))}
    for name, fs in MIXES.items():
        out["mix " + name] = write_wav(WORK / f"mix-{name}.wav", sum(tone(f, 8, 0.6 / len(fs)) for f in fs))
    return out


# ---- the players ------------------------------------------------------------------------------------------------
def reelport(inp: Path, out: Path, *opts: str) -> dict:
    r = subprocess.run([str(DSP), str(inp), str(out), *opts], capture_output=True, text=True, timeout=300, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"dsp {inp.name} {opts}: exit {r.returncode}: {r.stderr.strip()}")
    return json.loads(r.stdout)


def vlc(inp: Path, out: Path, *opts: str) -> dict:
    cmd = [str(players.VLC_EXE), "-I", "dummy", "--dummy-quiet", "--ignore-config", f"--config={players.VLC_CONFIG}",
           "--no-one-instance", "--no-video", "--aout=afile", f"--audiofile-file={out}", "--audiofile-format=float32",
           "--audiofile-channels=2", *opts, str(inp), "vlc://quit"]
    t = time.perf_counter()
    r = subprocess.run(cmd, capture_output=True, timeout=300, check=False)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"VLC {inp.name} {opts}: exit {r.returncode}")
    return {"seconds": round(time.perf_counter() - t, 2)}


def vlc_eq_opts(preamp: float, bands: list[float]) -> list[str]:
    # VLC's preamp has its unity at 12 dB (measured: flat bands with --equalizer-preamp=0 come out 12.04 dB down), so
    # reelport's preamp p is VLC's p + 12
    return ["--audio-filter=equalizer", "--equalizer-bands=" + " ".join(f"{b:g}" for b in bands),
            f"--equalizer-preamp={preamp + 12:g}"]


# ---- measures ----------------------------------------------------------------------------------------------------
def frequency(x: np.ndarray) -> float:
    """Frequency of a sine by linear regression of the analytic signal's unwrapped phase over the middle half."""
    m = x[len(x) // 4: len(x) * 3 // 4]
    ph = np.unwrap(np.angle(signal.hilbert(m)))
    t = np.arange(len(m)) / RATE
    return float(np.polyfit(t, ph, 1)[0] / (2 * np.pi))


def cents(f: float, f0: float) -> float:
    return 1200 * np.log2(f / f0)


def peak_hz(x: np.ndarray, near: float) -> float:
    """The frequency of the spectral peak within 4 % of `near`: Hann window, parabolic refinement on log magnitude."""
    X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) + 1e-30
    hz = np.fft.rfftfreq(len(x), 1 / RATE)
    band = np.where(np.abs(hz - near) < near * 0.04)[0]
    k = band[np.argmax(X[band])]
    a, b, c = np.log(X[k - 1:k + 2])
    return float(hz[k] + 0.5 * (a - c) / (a - 2 * b + c) * (hz[1] - hz[0]))


def mix_cents(y: np.ndarray, fs: tuple[float, ...], k: float = 1.0) -> list[float]:
    """Each tone's pitch (cents from its frequency in the input) over the middle half; `k`: where to look (the
    resampling control moves every tone by k)."""
    mid = y[len(y) // 4: 3 * len(y) // 4]
    return [float(cents(peak_hz(mid, f * k), f)) for f in fs]


def envelope(x: np.ndarray, ms: float = 0.25) -> np.ndarray:
    n = max(1, int(ms * RATE / 1000))
    return np.convolve(x * x, np.ones(n) / n, mode="same")


def burst_energy(x: np.ndarray) -> np.ndarray:
    sos = signal.butter(6, [1500, 2600], "bandpass", fs=RATE, output="sos")
    return envelope(signal.sosfiltfilt(sos, x), 2.0)


def burst_at(e: np.ndarray, centre: float, half: float, s: float) -> float | None:
    """Energy centroid (s) of the 2 kHz burst whose envelope peaks within `half` s of `centre`: the peak is found
    first (anywhere in the window, so a burst far from where it should be is still found where it is), then the
    centroid is taken over the burst's own length around it (above the band's median, the noise), so a burst laid
    down twice or smeared still has its energy centred where it belongs."""
    a, b = max(0, int((centre - half) * RATE)), min(len(e), int((centre + half) * RATE))
    if b <= a:
        return None
    k = a + int(np.argmax(e[a:b]))
    w = int(0.03 / s * RATE)
    lo, hi = max(0, k - w), min(len(e), k + w)
    seg = np.maximum(e[lo:hi] - np.median(e), 0)
    if seg.sum() <= 0:
        return None
    return float((np.arange(lo, hi) * seg).sum() / seg.sum() / RATE)


def marker_ratio(y: np.ndarray, x_centres: list[float], s: float) -> float | None:
    """(distance between the two bursts in the output) / (in the input) x speed: 1 when the time scale is exact.
    Each burst is looked for over a wide window (the first within 0.5 s of input time / speed, the second within
    5 % of the distance plus 0.2 s of where the first one's offset puts it), so a wrong time scale shows."""
    e = burst_energy(y)
    first = burst_at(e, x_centres[0] / s, 0.5, s)
    if first is None:
        return None
    off = first - x_centres[0] / s
    dist = (x_centres[1] - x_centres[0]) / s
    last = burst_at(e, x_centres[1] / s + off, 0.05 * dist + 0.2, s)
    if last is None:
        return None
    return (last - first) / (x_centres[1] - x_centres[0]) * s


def burst_centres(x: np.ndarray) -> list[float]:
    """Energy centroids (s) of the 2 kHz marker bursts: band-pass, envelope, regions above -20 dB of the peak."""
    sos = signal.butter(6, [1500, 2600], "bandpass", fs=RATE, output="sos")
    e = envelope(signal.sosfiltfilt(sos, x), 2.0)
    thr = e.max() * 0.01
    above = e > thr
    edges = np.flatnonzero(np.diff(above.astype(np.int8)))
    out = []
    for a, b in zip(edges[::2], edges[1::2]):
        seg = e[a:b + 1]
        out.append(float((np.arange(a, b + 1) * seg).sum() / seg.sum() / RATE))
    return out


def click_groups(y: np.ndarray) -> list[tuple[float, float, float]]:
    """Loud regions of the energy envelope (above 1 % of the loudest, merged within 2 ms): (time of the peak s,
    peak energy, width above -20 dB of its own peak in ms)."""
    e = envelope(y)
    loud = np.flatnonzero(e > e.max() * 0.01)
    if not len(loud):
        return []
    out = []
    for g in np.split(loud, np.flatnonzero(np.diff(loud) > int(0.002 * RATE)) + 1):
        seg = e[g[0]:g[-1] + 1]
        p = int(np.argmax(seg))
        thr = seg[p] * 0.01
        i, j = p, p
        while i > 0 and seg[i - 1] > thr:
            i -= 1
        while j < len(seg) - 1 and seg[j + 1] > thr:
            j += 1
        out.append(((g[0] + p) / RATE, float(seg[p]), (j - i + 1) / RATE * 1000))
    return out


def click_stats(y: np.ndarray, expect: list[float], x_width_ms: float) -> dict:
    """Clicks in the output against their expected times (input time / speed, shifted by the output's own median
    offset): found once, doubled (another loud region within 20 dB in the same slot) or missing; onset smear in ms
    (the loudest region's width above -20 dB minus the input click's)."""
    groups = click_groups(y)
    gap = (expect[1] - expect[0]) if len(expect) > 1 else 0.25
    if not groups:
        return {"expected": len(expect), "found": 0, "doubled": 0, "missing": len(expect), "smear_ms_median": None, "smear_ms_p95": None}
    diffs = [min((g[0] - t for g in groups), key=abs) for t in expect]
    off = statistics.median(diffs)
    found = doubled = missing = 0
    widths = []
    for t in expect:
        slot = [g for g in groups if abs(g[0] - (t + off)) < gap * 0.4]
        if not slot:
            missing += 1
            continue
        best = max(slot, key=lambda g: g[1])
        found += 1
        if sum(1 for g in slot if g[1] >= best[1] * 0.01) > 1:
            doubled += 1
        widths.append(best[2] - x_width_ms)
    return {"expected": len(expect), "found": found, "doubled": doubled, "missing": missing,
            "offset_ms": round(off * 1000, 2),
            "smear_ms_median": round(statistics.median(widths), 3) if widths else None,
            "smear_ms_p95": round(float(np.percentile(widths, 95)), 3) if widths else None}


def read_timeline(path: Path) -> list[tuple[int, float, float]]:
    rows = []
    for line in path.read_text().splitlines():
        a, b, c = line.split(",")
        rows.append((int(a), float(b), float(c)))
    return rows


def out_time_of(timeline: list[tuple[int, float, float]], media: float) -> float | None:
    """The output time (s) at which the sound clock reads `media`."""
    for (o, m, s), nxt in zip(timeline, timeline[1:] + [None]):
        end = nxt[0] if nxt else o + RATE
        if m <= media <= m + (end - o) * s / RATE:
            return (o + (media - m) * RATE / s) / RATE
    return None


def sync_stats(y: np.ndarray, timeline: list[tuple[int, float, float]], at: list[float]) -> dict:
    """Each click's output time against the moment the sound clock reads its media time (what a picture of that
    moment would be shown against): sound early is negative."""
    groups = click_groups(y)
    offs = []
    for t in at:
        o = out_time_of(timeline, t)
        if o is None or not groups:
            continue
        g = min(groups, key=lambda g: abs(g[0] - o))
        if abs(g[0] - o) < 0.1:
            offs.append((g[0] - o) * 1000)
    return {"clicks": len(offs), "median_ms": round(statistics.median(offs), 2) if offs else None,
            "worst_ms": round(max(offs, key=abs), 2) if offs else None}


def onset(x: np.ndarray, db: float = -40) -> int:
    thr = np.max(np.abs(x)) * 10 ** (db / 20)
    return int(np.argmax(np.abs(x) > thr))


def lsd(y: np.ndarray, ref: np.ndarray, floor_db: float | None = -60.0) -> float:
    """Log-spectral distance (dB) between STFT magnitudes (2048/512), 50 Hz to 10 kHz, frames where the reference
    is above -60 dB of its loudest frame; both aligned at their onsets. floor_db: both spectra floored at that many
    dB below the reference frame's loudest bin (None: no floor, bins compared down to -180 dB, differences capped
    at 60 dB)."""
    y, ref = y[onset(y):], ref[onset(ref):]
    n = min(len(y), len(ref))
    f, _, Y = signal.stft(y[:n], RATE, nperseg=2048, noverlap=1536)
    _, _, R = signal.stft(ref[:n], RATE, nperseg=2048, noverlap=1536)
    band = (f >= 50) & (f <= 10000)
    Ym, Rm = 20 * np.log10(np.abs(Y[band]) + 1e-9), 20 * np.log10(np.abs(R[band]) + 1e-9)
    fe = (10 ** (Rm / 10)).sum(0)
    keep = fe > fe.max() * 1e-6
    Ym, Rm = Ym[:, keep], Rm[:, keep]
    if floor_db is not None:
        fl = Rm.max(0) + floor_db
        Ym, Rm = np.maximum(Ym, fl), np.maximum(Rm, fl)
    d = np.clip(Ym - Rm, -60, 60)
    return float(np.mean(np.sqrt(np.mean(d * d, 0))))


def tone_level(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x[len(x) // 4: len(x) * 3 // 4] ** 2)))


def change_stats(y: np.ndarray, start: float, end: float) -> dict:
    """Gaps (5 ms blocks 40 dB under the tone) and clicks (energy above 3 kHz) between start and end (s)."""
    seg = y[int(start * RATE):int(end * RATE)]
    lvl = np.sqrt(np.mean(seg ** 2))
    blocks = seg[: len(seg) // 240 * 240].reshape(-1, 240)
    br = np.sqrt(np.mean(blocks ** 2, 1))
    gaps = int(np.sum(br < lvl * 0.01))
    sos = signal.butter(10, 3000, "highpass", fs=RATE, output="sos")
    hp = signal.sosfiltfilt(sos, seg)[480:-480]
    hf = 20 * np.log10(max(np.max(np.abs(hp)), 1e-12) / (lvl * np.sqrt(2)))
    return {"gaps": gaps, "hf_peak_db": round(float(hf), 1)}


def goertzel_level(x: np.ndarray, f: float) -> float:
    t = np.arange(len(x)) / RATE
    c = np.exp(-2j * np.pi * f * t)
    return float(2 * np.abs(np.sum(x * c * np.hanning(len(x)))) / np.sum(np.hanning(len(x))))


def stepped(seconds: float = 0.5, amp: float = 0.0316) -> np.ndarray:
    return np.concatenate([tone(f, seconds, amp) for f in FREQS])


def stepped_levels(y: np.ndarray, seconds: float = 0.5, amp: float = 0.0316, shift: int = 0) -> list[float]:
    n = int(seconds * RATE)
    out = []
    for i, f in enumerate(FREQS):
        a, b = shift + i * n + int(0.2 * RATE), shift + (i + 1) * n - int(0.08 * RATE)
        out.append(20 * np.log10(max(goertzel_level(y[a:b], f), 1e-12) / amp))
    return out


def align(y: np.ndarray, x: np.ndarray) -> int:
    """The output's delay (samples) against the input by their onsets."""
    return onset(y, -30) - onset(x, -30)


# ---- the parts -------------------------------------------------------------------------------------------------
def speed_part(sig: dict[str, Path], pool) -> dict:
    out: dict = {"pitch": [], "mix_pitch": [], "end": [], "length": [], "clicks": [], "quality": [], "changes": {}, "controls": {}}
    jobs = []
    d = WORK / "speed"
    d.mkdir(exist_ok=True)

    def job(name, fn, inp, outp, *opts):
        jobs.append((name, pool.submit(fn, inp, outp, *opts), outp))

    for s in SPEEDS:
        for key in ("sine440", "sine1000", "marks", "clicks", "chord"):
            job((key, s, "reelport"), reelport, sig[key], d / f"rp-{key}-{s}.wav", "--speed", str(s), "--timeline", str(d / f"rp-{key}-{s}.csv"))
            job((key, s, "vlc"), vlc, sig[key], d / f"vlc-{key}-{s}.wav", f"--rate={s}")
        # 1% off the speed asked for; at the top speed 1% under it, since 4.04 is held to 4 and would not be wrong
        job(("marks", s, "wrong-ratio"), reelport, sig["marks"], d / f"rp-marks-{s}-x1.01.wav", "--speed", str(round(s * 1.01 if s * 1.01 <= 4 else s / 1.01, 6)))
        job(("sine440", s, "resample"), reelport, sig["sine440"], d / f"rs-sine440-{s}.wav", "--resample-control", str(s))
        job(("chord", s, "resample"), reelport, sig["chord"], d / f"rs-chord-{s}.wav", "--resample-control", str(s))
        job(("clicks", s, "no-transients"), reelport, sig["clicks"], d / f"rp-clicks-{s}-not.wav", "--speed", str(s), "--no-transients")
        # the stage 8b clock accounting (drift caught up by at most 0.9 of a hop at onsets): the sync mark must fail at 0.25x
        job(("clicks", s, "old-clock"), reelport, sig["clicks"], d / f"rp-clicks-{s}-oldclock.wav", "--speed", str(s), "--old-clock",
            "--timeline", str(d / f"rp-clicks-{s}-oldclock.csv"))
        for name in MIXES:
            key = "mix " + name
            job((key, s, "reelport"), reelport, sig[key], d / f"rp-mix-{name}-{s}.wav", "--speed", str(s))
            job((key, s, "vlc"), vlc, sig[key], d / f"vlc-mix-{name}-{s}.wav", f"--rate={s}")
            job((key, s, "resample"), reelport, sig[key], d / f"rs-mix-{name}-{s}.wav", "--resample-control", str(s))
    ch = "0.5:1.5,1.0:0.75,1.5:2,2.0:1,2.5:0.5,3.0:4"
    job(("changes", 0, "reelport"), reelport, sig["sine440"], d / "rp-changes.wav", "--changes", ch)
    job(("changes", 0, "restart"), reelport, sig["sine440"], d / "rp-changes-restart.wav", "--changes", ch, "--restart-control")
    results = {}
    for name, fut, path in jobs:
        try:
            results[name] = (fut.result(), path)
        except Exception as e:  # noqa: BLE001 - a failed run is reported, not fatal
            results[name] = ({"error": str(e)}, path)
    in_marks = burst_centres(read_wav(sig["marks"]))
    cl_in, cl_at = clicks()
    x_width = click_stats(cl_in, cl_at, 0.0)["smear_ms_median"]
    for s in SPEEDS:
        judged = s in JUDGED
        for who in ("reelport", "vlc"):
            row = {"speed": s, "player": who, "judged": judged}
            for key, f0 in (("sine440", 440.0), ("sine1000", 1000.0)):
                info, p = results[(key, s, who)]
                if "error" in info:
                    row[f"cents_{int(f0)}"] = None
                    continue
                row[f"cents_{int(f0)}"] = round(cents(frequency(read_wav(p)), f0), 3)
            row["pass"] = all(row.get(k) is not None and abs(row[k]) <= 1.0 for k in ("cents_440", "cents_1000"))
            out["pitch"].append(row)
            info, p = results[("sine440", s, who)]
            if "error" not in info:
                got = len(read_wav(p))
                want = round(8 * RATE / s)
                out["end"].append({"speed": s, "player": who, "judged": who == "reelport", "frames": got, "expected": want,
                                   "off": got - want, "pass": abs(got - want) <= 1 if who == "reelport" else None})
            info, p = results[("marks", s, who)]
            ratio = marker_ratio(read_wav(p), in_marks, s) if "error" not in info else None
            out["length"].append({"speed": s, "player": who, "judged": judged,
                                  "ratio_x_speed": round(ratio, 6) if ratio else None,
                                  "error_pct": round((ratio - 1) * 100, 4) if ratio else None,
                                  "pass": ratio is not None and abs(ratio - 1) <= 0.001})
            info, p = results[("clicks", s, who)]
            cs = click_stats(read_wav(p), [t / s for t in cl_at], x_width) if "error" not in info else {}
            if who == "reelport" and "error" not in info:
                sc = sync_stats(read_wav(p), read_timeline(p.with_suffix(".csv")), cl_at)
                # stage 9a mark: what is heard within 2 ms (median) and 5 ms (worst) of what the clock reads, every speed
                sc["pass"] = sc["median_ms"] is not None and abs(sc["median_ms"]) <= 2.0 and abs(sc["worst_ms"]) <= 5.0
                cs["sync_to_clock"] = sc
            out["clicks"].append({"speed": s, "player": who, "judged": judged, **cs})
            info, p = results[("chord", s, who)]
            ref = chord(6.0 / s)
            q = lsd(read_wav(p), ref) if "error" not in info else None
            out["quality"].append({"speed": s, "player": who, "judged": judged, "lsd_db": round(q, 3) if q else None,
                                   "pass": q is not None and q <= 2.0})
            if who == "reelport":
                info, _ = results[("marks", s, who)]
                out.setdefault("reelport_x_real_time", {})[str(s)] = info.get("x_real_time")
        # pitch of every tone in a mix: judged against VLC's worst tone
        for name, fs in MIXES.items():
            key = "mix " + name
            row = {"speed": s, "mix": name, "tones_hz": list(fs), "judged": judged}
            for who in ("reelport", "vlc"):
                info, p = results[(key, s, who)]
                row[who] = None if "error" in info else [round(c, 2) for c in mix_cents(read_wav(p), fs)]
            info, p = results[(key, s, "resample")]
            rs = mix_cents(read_wav(p), fs, s)
            row["resample_control"] = [round(c, 2) for c in rs]
            if row["reelport"] is not None and row["vlc"] is not None:
                rw, vw = max(map(abs, row["reelport"])), max(map(abs, row["vlc"]))
                row["reelport_worst"], row["vlc_worst"] = rw, vw
                row["pass"] = rw <= vw + 1.0
                # the control as a player: its worst tone against VLC's must fail; and it reads the shift it made
                row["resample_fails"] = max(abs(c) for c in rs) > vw + 1.0
                row["resample_reads_its_shift"] = all(abs(c - 1200 * np.log2(s)) <= 0.5 for c in rs)
            else:
                row["pass"] = False
            out["mix_pitch"].append(row)
        # clicks: judged against the marks and VLC
        rp = next(r for r in out["clicks"] if r["speed"] == s and r["player"] == "reelport")
        vl = next(r for r in out["clicks"] if r["speed"] == s and r["player"] == "vlc")
        rp["pass"] = (rp.get("found") == rp.get("expected") and rp.get("doubled") == 0 and rp.get("missing") == 0
                      and rp.get("smear_ms_median") is not None and rp["smear_ms_median"] <= 2.0
                      and (vl.get("smear_ms_median") is None or rp["smear_ms_median"] <= vl["smear_ms_median"]))
        # controls
        info, p = results[("sine440", s, "resample")]
        c440 = cents(frequency(read_wav(p)), 440.0)
        info, p = results[("marks", s, "wrong-ratio")]
        wr = marker_ratio(read_wav(p), in_marks, s)
        info, p = results[("chord", s, "resample")]
        rq = lsd(read_wav(p), chord(6.0 / s))
        info, p = results[("clicks", s, "no-transients")]
        nt = click_stats(read_wav(p), [t / s for t in cl_at], x_width)
        info, p = results[("clicks", s, "old-clock")]
        oc = sync_stats(read_wav(p), read_timeline(p.with_suffix(".csv")), cl_at) if "error" not in info else {}
        oc["fails"] = oc.get("median_ms") is None or abs(oc["median_ms"]) > 2.0 or abs(oc["worst_ms"]) > 5.0
        out["controls"][str(s)] = {"old_clock_sync": oc,
            "resample_cents_440": round(float(c440), 2), "resample_fails_pitch": abs(c440) > 1.0,
            "resample_lsd_db": round(rq, 3), "resample_scores_worse": rq > next(r["lsd_db"] or 0 for r in out["quality"] if r["speed"] == s and r["player"] == "reelport"),
            "wrong_ratio_error_pct": round((wr - 1) * 100, 4) if wr else None, "wrong_ratio_fails": wr is None or abs(wr - 1) > 0.001,
            "no_transient_rule": nt}
    info, p = results[("changes", 0, "reelport")]
    y = read_wav(p)
    out["changes"]["reelport"] = change_stats(y, 0.3, info["seconds"] - 0.5)
    out["changes"]["reelport"]["pass"] = out["changes"]["reelport"]["gaps"] == 0 and out["changes"]["reelport"]["hf_peak_db"] <= -60
    info, p = results[("changes", 0, "restart")]
    out["changes"]["restart_control"] = change_stats(read_wav(p), 0.3, info["seconds"] - 0.5)
    rc = out["changes"]["restart_control"]
    rc["fails"] = rc["gaps"] > 0 or rc["hf_peak_db"] > -60
    out["changes"]["vlc"] = "not tested (VLC's command line sets one rate per run)"
    return out


def eq_cases() -> dict[str, tuple[float, list[float]]]:
    cases = {f"preset {k}": v for k, v in PRESETS.items()}
    for i, f in enumerate(FREQS):
        for g in (12, -12):
            b = [0] * 10
            b[i] = g
            cases[f"{f} Hz {g:+d} dB"] = (0, b)
    cases["alternating +-12"] = (0, [12 if i % 2 == 0 else -12 for i in range(10)])
    return cases


def eq_part(sig: dict[str, Path], pool) -> dict:
    d = WORK / "eq"
    d.mkdir(exist_ok=True)
    st = write_wav(d / "stepped.wav", stepped())
    x = read_wav(st)
    out: dict = {"response": [], "vlc_centres": [], "clipping": [], "changes": {}, "controls": {}}
    jobs = {}
    for name, (pre, bands) in eq_cases().items():
        tag = name.replace(" ", "_").replace("+", "p").replace("-", "m")
        jobs[(name, "reelport")] = pool.submit(reelport, st, d / f"rp-{tag}.wav", "--bands", ",".join(map(str, bands)), "--preamp", str(pre))
        jobs[(name, "vlc")] = pool.submit(vlc, st, d / f"vlc-{tag}.wav", *vlc_eq_opts(pre, bands))
    jobs[("fault", "reelport")] = pool.submit(reelport, st, d / "rp-fault.wav", "--bands", ",".join(map(str, PRESETS["rock"][1])),
                                              "--preamp", str(PRESETS["rock"][0]), "--fault-band", "4:1")
    # VLC's band centres: a fine log sweep with one band at +12 dB
    grid = np.geomspace(30, 20000, 64)
    sweep = np.concatenate([tone(f, 0.25, 0.0316) for f in grid])
    sw = write_wav(d / "grid.wav", sweep)
    for i in range(10):
        b = [0] * 10
        b[i] = 12
        jobs[(f"grid{i}", "vlc")] = pool.submit(vlc, sw, d / f"vlc-grid{i}.wav", *vlc_eq_opts(0, b))
        jobs[(f"grid{i}", "reelport")] = pool.submit(reelport, sw, d / f"rp-grid{i}.wav", "--bands", ",".join(map(str, b)), "--preamp", "0")
    # clipping
    pink = signal.lfilter([0.049922035, -0.095993537, 0.050612699, -0.004408786], [1, -2.494956002, 2.017265875, -0.522189400], noise(6, 1.0, 11))
    pink = pink / np.max(np.abs(pink)) * 10 ** (-1 / 20)
    t = np.arange(6 * RATE) / RATE
    sweep0 = np.sin(2 * np.pi * 20 * 6 / np.log(1000) * (np.exp(t / 6 * np.log(1000)) - 1))
    loud = write_wav(d / "loud.wav", np.concatenate([pink, sweep0]))
    for p in ("bass", "rock", "loudness"):
        bands = PRESETS[p][1]
        jobs[(f"clip {p}", "reelport")] = pool.submit(reelport, loud, d / f"rp-clip-{p}.wav", "--bands", ",".join(map(str, bands)), "--preamp", "0")
        jobs[(f"clip {p}", "nolimit")] = pool.submit(reelport, loud, d / f"rp-clip-{p}-nolimit.wav", "--bands", ",".join(map(str, bands)), "--preamp", "0", "--no-limiter")
        jobs[(f"clip {p}", "vlc")] = pool.submit(vlc, loud, d / f"vlc-clip-{p}.wav", *vlc_eq_opts(0, bands))
    chg = "0.5:rock,1.0:off,1.5:bass,2.0:speech,2.5:loudness,3.0:off"
    jobs[("changes", "reelport")] = pool.submit(reelport, sig["sine440long"], d / "rp-eq-changes.wav", "--eq-changes", chg)
    jobs[("changes", "noglide")] = pool.submit(reelport, sig["sine440long"], d / "rp-eq-changes-noglide.wav", "--eq-changes", chg, "--no-glide")
    res = {k: v.result() for k, v in jobs.items()}
    for name, (pre, bands) in eq_cases().items():
        tag = name.replace(" ", "_").replace("+", "p").replace("-", "m")
        target = [b + pre for b in bands]
        rows = {}
        for who in ("reelport", "vlc"):
            y = read_wav(d / f"{'rp' if who == 'reelport' else 'vlc'}-{tag}.wav")
            lv = stepped_levels(y, shift=max(0, align(y, x)))
            err = [round(a - b, 3) for a, b in zip(lv, target)]
            rows[who] = {"max_error_db": round(max(abs(e) for e in err), 3), "errors_db": err}
        out["response"].append({"case": name, "target_db": target, "reelport": rows["reelport"], "vlc": rows["vlc"],
                                "pass": rows["reelport"]["max_error_db"] <= 0.1})
    pre, bands = PRESETS["rock"]
    y = read_wav(d / "rp-fault.wav")
    lv = stepped_levels(y)
    ferr = max(abs(a - b - pre) for a, b in zip(lv, bands))
    out["controls"]["wrong_band"] = {"max_error_db": round(ferr, 3), "fails": ferr > 0.1}
    xg = read_wav(sw)
    for i in range(10):
        for who in ("vlc", "reelport"):
            y = read_wav(d / f"{'vlc' if who == 'vlc' else 'rp'}-grid{i}.wav")
            sh = max(0, align(y, xg))
            n = int(0.25 * RATE)
            g = [20 * np.log10(max(goertzel_level(y[sh + k * n + int(0.1 * RATE): sh + (k + 1) * n - int(0.03 * RATE)], f), 1e-12) / 0.0316)
                 for k, f in enumerate(grid)]
            k = int(np.argmax(g))
            # parabolic peak on log frequency
            if 0 < k < len(g) - 1:
                a, b, c = g[k - 1], g[k], g[k + 1]
                dk = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0
            else:
                dk = 0
            peak_f = float(np.exp(np.log(grid[k]) + dk * np.log(grid[1] / grid[0])))
            out["vlc_centres"].append({"band": i, "nominal_hz": FREQS[i], "player": who, "peak_hz": round(peak_f, 1),
                                       "peak_gain_db": round(float(max(g)), 2)})
    for p in ("bass", "rock", "loudness"):
        row = {"preset": p, "preamp_db": 0}
        for who, tag in (("reelport", f"rp-clip-{p}"), ("limiter_off", f"rp-clip-{p}-nolimit"), ("vlc", f"vlc-clip-{p}")):
            y = read_wav(d / f"{tag}.wav")
            row[who] = {"over_full_scale": int(np.sum(np.abs(y) > 1.0)), "peak_dbfs": round(20 * np.log10(np.max(np.abs(y))), 2)}
        row["pass"] = row["reelport"]["over_full_scale"] == 0
        row["control_fails"] = row["limiter_off"]["over_full_scale"] > 0
        out["clipping"].append(row)
    info = res[("changes", "reelport")]
    out["changes"]["reelport"] = change_stats(read_wav(d / "rp-eq-changes.wav"), 0.3, 3.6)
    out["changes"]["reelport"]["pass"] = out["changes"]["reelport"]["gaps"] == 0 and out["changes"]["reelport"]["hf_peak_db"] <= -60
    nc = change_stats(read_wav(d / "rp-eq-changes-noglide.wav"), 0.3, 3.6)
    nc["fails"] = nc["hf_peak_db"] > -60
    out["changes"]["no_glide_control"] = nc
    out["changes"]["vlc"] = "not tested (VLC's command line sets one equalizer per run)"
    _ = info
    return out


def cpu_part() -> dict:
    """Offline throughput of reelport's sound pipeline with the stretcher and equalizer (one thread, x real time by
    the wall clock, output seconds over seconds taken) on a 120 s stereo file, 3 runs one after another."""
    d = WORK / "cpu"
    d.mkdir(exist_ok=True)
    x = chord(120.0, 0.05, 120.0) + noise(120.0, 0.01, 5)
    f = write_wav(d / "music120.wav", x)
    rows = {}
    for name, opts in (("copy 1x", ()), ("stretch 2x", ("--speed", "2")), ("stretch 0.5x", ("--speed", "0.5")),
                       ("eq rock", ("--eq", "rock")), ("stretch 2x + eq rock", ("--speed", "2", "--eq", "rock"))):
        runs = [reelport(f, d / "out.wav", *opts)["x_real_time"] for _ in range(3)]
        rows[name] = {"x_real_time_median": statistics.median(runs), "runs": runs}
    return rows


LIVE_RUNNER = r"""
import json, sys, time
import reelport as rp
path, speed, eq, seconds = sys.argv[1], float(sys.argv[2]), sys.argv[3], float(sys.argv[4])
p = rp.Player(path, volume=0.001, speed=speed)
if eq != "off":
    p.eq_preset(eq)
p.play()
time.sleep(seconds)
print(json.dumps({"stats": p.stats(), "position": p.position}), flush=True)
p.close()
"""


def live_part(turns: int = 4, warm: float = 2.0, window: float = 8.0) -> dict:
    """Whole-process CPU while playing in real time: reelport through its Python package (volume 0.001, -60 dB)
    against VLC 3.0.24 (Qt interface, --gain=0), the same file and setting, taking turns (the order flipping each
    turn). Cycle-counted CPU in % of one core over `window` s after `warm` s."""
    import measure
    import psutil
    corpus = ROOT / "work" / "corpus"
    cases = [("sound-flac.flac", 1.0, "off"), ("sound-flac.flac", 2.0, "off"), ("sound-flac.flac", 1.0, "rock"),
             ("sound-flac.flac", 2.0, "rock"), ("h264-1080p30.mp4", 2.0, "off")]
    exe, env = players.python()
    env = dict(env, PYTHONPATH=env["PYTHONPATH"] + ";" + str(ROOT.parent / "reelport" / "python"))
    out = []
    for name, speed, eq in cases:
        path = corpus / name
        got: dict[str, list] = {"reelport": [], "vlc": []}
        frames = []
        for t in range(turns):
            for who in (("reelport", "vlc") if t % 2 == 0 else ("vlc", "reelport")):
                if who == "vlc":
                    extra = [f"--rate={speed:g}"] + (["--audio-filter=equalizer", f"--equalizer-preset={eq}"] if eq != "off" else [])
                    pl = players.VLC(path, extra)
                    job, proc = pl.job, pl.proc
                else:
                    pl = None
                    proc, job = players.start([exe, "-c", LIVE_RUNNER, str(path), str(speed), eq, str(warm + window + 1.0)],
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=str(WORK))
                try:
                    time.sleep(warm)
                    w = measure.Window(job.pids, psutil)
                    end = time.perf_counter() + window
                    while time.perf_counter() < end:
                        time.sleep(0.25)
                        w.poll()
                    r = w.result()
                    got[who].append(r.get("cpu_pct_of_one_core"))
                    if who == "reelport":
                        so, se = proc.communicate(timeout=30)
                        if proc.returncode != 0:
                            raise RuntimeError(f"reelport runner exit {proc.returncode}: {se[-400:]}")
                        st = json.loads(so.strip().splitlines()[-1])["stats"]
                        frames.append({k: st.get(k) for k in ("shown", "dropped", "late", "held", "skipped", "position", "speed") if k in st})
                finally:
                    if pl is not None:
                        pl.close()
                    job.close()
                time.sleep(0.5)
        row = {"file": name, "speed": speed, "eq": eq,
               "reelport_cpu_pct": statistics.median(got["reelport"]), "vlc_cpu_pct": statistics.median(got["vlc"]),
               "runs": got}
        if frames and any(frames):
            row["reelport_frames"] = frames
        row["pass"] = row["reelport_cpu_pct"] <= row["vlc_cpu_pct"]
        print(f"live {name} {speed}x eq {eq}: reelport {row['reelport_cpu_pct']} VLC {row['vlc_cpu_pct']}", flush=True)
        out.append(row)
    return {"order": "taking turns, the order flipping each turn", "turns": turns, "warm_s": warm, "window_s": window,
            "rows": out}


def plain(o):
    """numpy scalars as Python ones (for json)."""
    return o.item() if hasattr(o, "item") else str(o)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="speed,eq,cpu,live")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--work", type=Path, default=WORK, help="where the test signals and outputs go")
    a = ap.parse_args()
    globals()["WORK"] = a.work
    parts = set(a.only.split(","))
    t0 = time.perf_counter()
    sig = signals()
    res = {"what": "M6 stage 8 (8b): playback speed with the pitch kept and the equalizer, reelport against VLC 3.0.24",
           "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "vlc": players.vlc_version(), "rate": RATE}
    with concurrent.futures.ThreadPoolExecutor(a.workers) as pool:
        if "speed" in parts:
            res["speed"] = speed_part(sig, pool)
            print("speed done", round(time.perf_counter() - t0), "s", flush=True)
        if "eq" in parts:
            res["eq"] = eq_part(sig, pool)
            print("eq done", round(time.perf_counter() - t0), "s", flush=True)
    if "cpu" in parts:
        res["cpu_offline"] = cpu_part()
    if "live" in parts:
        res["cpu_live"] = live_part()
    res["minutes"] = round((time.perf_counter() - t0) / 60, 1)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(res, indent=1, default=plain)
    a.out.write_text(text)
    print(text[:4000])


if __name__ == "__main__":
    main()
