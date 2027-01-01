"""Writes a long stereo test WAV for the sound editor's timings: chords that change every two seconds, a slow
stereo sweep, a little noise and a click every 10 s, so peaks, spectrogram and codecs have real work to do.

    python benchmarks/sound/make_hour.py OUT.wav [SECONDS] [RATE]

Defaults: 3600 s at 48000 Hz, 16-bit (an hour is 691 MB). Same output every run (fixed seed).
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import numpy as np

CHORDS = [(220.0, 277.18, 329.63), (196.0, 246.94, 293.66), (174.61, 220.0, 261.63), (164.81, 207.65, 246.94)]


def write(out: Path, seconds: float = 3600.0, rate: int = 48000) -> int:
    frames = int(seconds * rate)
    rng = np.random.default_rng(19)
    block = rate * 2  # one chord per block
    with open(out, "wb") as f:
        data = frames * 4
        f.write(b"RIFF" + struct.pack("<I", 36 + data) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 2, rate, rate * 4, 4, 16))
        f.write(b"data" + struct.pack("<I", data))
        for start in range(0, frames, block):
            n = min(block, frames - start)
            t = (start + np.arange(n)) / rate
            chord = CHORDS[(start // block) % len(CHORDS)]
            tone = sum(np.sin(2 * np.pi * hz * t) for hz in chord) / 3
            env = np.minimum(1.0, np.minimum(np.arange(n), n - np.arange(n)) / (rate * 0.02))  # no clicks between chords
            pan = 0.5 + 0.4 * np.sin(2 * np.pi * t / 60)
            noise = rng.standard_normal((n, 2)) * 0.01
            left = 0.5 * tone * env * (1 - pan) + noise[:, 0]
            right = 0.5 * tone * env * pan + noise[:, 1]
            click = (start + np.arange(n)) % (rate * 10) < 48
            left[click] += 0.4
            pcm = np.clip(np.stack([left, right], axis=1) * 32767, -32768, 32767).astype("<i2")
            f.write(pcm.tobytes())
    return frames


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    n = write(Path(a[0]), float(a[1]) if len(a) > 1 else 3600.0, int(a[2]) if len(a) > 2 else 48000)
    print(f"{a[0]}: {n} frames")
