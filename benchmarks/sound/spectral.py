"""The spectral view's timings on an hour of 48 kHz stereo made in a temp folder: the picture at three zooms, with and
without a thousand cuts.

    .venv\\Scripts\\python.exe -m benchmarks.sound.spectral
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import numpy as np

from latheport.sound import model, spectral
from tests.test_sound_model import wav

RATE = 48000


def hour(path: Path) -> Path:
    """A minute of noise over chords, sixty times."""
    t = np.arange(60 * RATE) / RATE
    x = sum(np.sin(2 * np.pi * f * t) for f in (220, 277.2, 329.6)) * 0.1
    x = x + np.random.default_rng(1).standard_normal(len(t)) * 0.02
    one = (np.stack([x, x[::-1]], 1) * 32767).astype(np.int16)
    return wav(path, np.tile(one, (60, 1)), RATE)


def median(f, runs=7):
    t = []
    for _ in range(runs):
        s = time.perf_counter()
        f()
        t.append((time.perf_counter() - s) * 1000)
    return sorted(t)[runs // 2]


def run(d: Path) -> None:
    tl = model.Timeline(model.open_source(hour(d / "hour.wav"), d))
    for cuts in (0, 1000):
        for k in range(cuts):
            tl.delete(k * 150_000 + 1000, k * 150_000 + 2000)
        for name, start, seconds in (("whole hour", 0, len(tl) / RATE), ("10 s", 1800 * RATE, 10), ("0.2 s", 1800 * RATE, 0.2)):
            per = seconds * RATE / 1600
            ms = median(lambda s=start, p=per: spectral.picture(tl, s, p, 1600, 260))
            print(f"{name:<11} {cuts:>5} cuts   {ms:7.1f} ms")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="latheport-bench-") as folder:
        run(Path(folder))
