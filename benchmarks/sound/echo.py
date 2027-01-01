"""How much room echo latheport/sound/echo.py takes out of speech, and what it costs dry speech.

Windows' own voices read four texts; each goes through a made room (the direct sound, then noise that falls 60 dB in
the room's time, duller with time), so the dry original is known.

    python benchmarks/sound/echo.py

Clarity: the frequency-weighted segmental SNR of 23 bands from 100 Hz to 8 kHz against the dry speech (dB, higher is
better). Pauses: the level where the dry speech is silent against the level where it speaks (dB, lower is better)."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from itertools import pairwise
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from latheport.sound import echo, model

R = 48000
TEXTS = (("The quick brown fox jumps over the lazy dog. We walked along the river until the sun went down behind the "
         "hills, and then we sat and talked about the summer."),
         ("Please leave a message after the tone. The meeting starts at half past nine on Thursday, in the small room "
         "next to the kitchen. Bring the second draft, and a pen that works."))
ROOMS = ((0.3, 6), (0.4, 0), (0.7, 3), (0.7, -3), (1.2, -6))  # s to fall 60 dB, direct over the rest in dB
SAY = """param($out, $one, $two)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(48000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$k = 0
foreach ($v in ($s.GetInstalledVoices() | Select-Object -First 2)) { $s.SelectVoice($v.VoiceInfo.Name)
  foreach ($t in @($one, $two)) { $s.SetOutputToWaveFile("$out\\say$k.wav", $f); $s.Speak($t); $k++ } }
$s.Dispose()
"""


def room(t60: float, seed: int, direct_db: float) -> np.ndarray:
    rng, n = np.random.default_rng(seed), int(R * t60 * 1.2)
    h = rng.standard_normal(n) * 10 ** (-3 * np.arange(n) / R / t60)
    h[:R // 250] = 0
    h = np.fft.irfft(np.fft.rfft(h) / (1 + (np.fft.rfftfreq(n, 1 / R) / 5000) ** 2), n)
    h *= np.sqrt(10 ** (-direct_db / 10) / (h ** 2).sum())
    h[0] = 1
    return h


def through(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    n = len(x) + len(h)
    return np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(h, n), n)[:len(x)]


def bands(x: np.ndarray) -> np.ndarray:
    """Power in 23 bands, every 256 frames."""
    x = np.pad(x, (1024, 1024))
    w = np.lib.stride_tricks.sliding_window_view(x, 1024)[::256] * np.hanning(1025)[:-1]
    p, f, e = np.abs(np.fft.rfft(w)) ** 2, np.fft.rfftfreq(1024, 1 / R), np.geomspace(100, 8000, 24)
    return np.stack([p[:, (f >= a) & (f < b)].sum(1) for a, b in pairwise(e)], 1)


def clarity(dry: np.ndarray, y: np.ndarray) -> float:
    d, y = np.sqrt(bands(dry)), np.sqrt(bands(y))
    on = (d ** 2).sum(1) > (d ** 2).sum(1).max() * 1e-4
    s = np.clip(20 * np.log10(d / (np.abs(d - y) + 1e-9) + 1e-9), -10, 35)[on]
    return float(((s * d[on] ** 0.2).sum(1) / (d[on] ** 0.2).sum(1)).mean())


def pauses(dry: np.ndarray, y: np.ndarray) -> float:
    d, y = bands(dry).sum(1), bands(y).sum(1)
    quiet = d < d.max() * 10 ** -4.5
    return float(10 * np.log10(y[quiet].mean() / y[~quiet].mean()))


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        d = Path(d)
        (d / "say.ps1").write_text(SAY, encoding="utf-8")
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(d / "say.ps1"), str(d),
                        *TEXTS], check=True)
        said = [np.array(s.frames[:, 0], np.float64) * s.scale for s in
                (model.open_source(p, d) for p in sorted(d.glob("say*.wav")))]

        def less(x: np.ndarray, how: str) -> np.ndarray:
            x = x.astype(np.float32)[:, None]
            tl = model.Timeline(model.record([x], len(x), R, 1, d))
            return np.array(echo.reduce(tl, 0, len(tl), how, d)[2].frames[:, 0], np.float64)
        print(f"{'room':>14} | {'clarity: as it is':>18} {'some':>6} {'more':>6} | {'pauses: as it is':>17} {'some':>6} {'more':>6}")
        rows = []
        for k, (t60, direct) in enumerate(ROOMS):
            got = []
            for i, dry in enumerate(said):
                wet = through(dry, room(t60, 10 * k + i, direct))
                three = (wet, less(wet, "some"), less(wet, "more"))
                got.append([clarity(dry, y) for y in three] + [pauses(dry, y) for y in three])
            rows.append(np.mean(got, 0))
            c = rows[-1]
            print(f"{t60} s, {direct:+d} dB".rjust(14), f"| {c[0]:18.1f} {c[1]:6.1f} {c[2]:6.1f} | {c[3]:17.1f} {c[4]:6.1f} {c[5]:6.1f}")
        c = np.mean(rows, 0)
        print("mean".rjust(14), f"| {c[0]:18.1f} {c[1]:6.1f} {c[2]:6.1f} | {c[3]:17.1f} {c[4]:6.1f} {c[5]:6.1f}")
        print("dry speech through it, clarity:", ", ".join(f"{h} {np.mean([clarity(x, less(x, h)) for x in said]):.1f}" for h in echo.AMOUNTS))
        n = R * 600
        x = np.resize(said[0], n).astype(np.float32)[:, None].repeat(2, 1)
        tl = model.Timeline(model.record([x], n, R, 2, d))
        t = time.perf_counter()
        made = echo.reduce(tl, 0, n, "more", d)
        print(f"10 minutes of stereo: {time.perf_counter() - t:.1f} s")
        del made, tl


if __name__ == "__main__":
    main()
