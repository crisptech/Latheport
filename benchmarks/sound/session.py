"""A 16-track session of five minutes, 48 kHz stereo: the time to mix it down, plain and with an equaliser and a
compressor on every track and a limiter on the master, and one 4,096-frame block of it (what playing needs each 85 ms).

    .venv\\Scripts\\python.exe -m benchmarks.sound.session
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import numpy as np

from latheport.sound import model
from latheport.sound import rack as fxrack
from latheport.sound import session as ses
from tests.test_sound_model import wav

RATE, SECONDS, TRACKS = 48000, 300, 16


def run(d: Path) -> None:
    s = ses.Session(RATE)
    rng = np.random.default_rng(1)
    for k in range(TRACKS):
        x = np.tile((rng.standard_normal((RATE * 10, 2)) * 1500).astype(np.int16), (SECONDS // 10, 1))
        src = model.open_source(wav(d / f"{k}.wav", x), d)
        t = s.add_track()
        for at in range(0, SECONDS * RATE, RATE * 30):  # a part every 30 s, each over the last by a second
            s.place(t.id, at, (model.Clip(src, at, min(31 * RATE, len(src) - at)),))
        s.change_track(t.id, pan=(k - 8) / 10, volume_db=-float(k), volume_curve=((0, 0.0), (len(src), -6.0)))
    for name in ("plain", "racks"):
        if name == "racks":
            for t in s.state.tracks:
                s.change_track(t.id, rack=(fxrack.EQ(), fxrack.Compress()))
            s.change_master(master_rack=(fxrack.Limit(),))
        t0 = time.perf_counter()
        ses.mixdown(s.state, RATE, d / "out")
        whole = time.perf_counter() - t0
        m = ses.Mixer(lambda: s.state, RATE)
        blocks = []
        for i in range(0, 200 * 4096, 4096):
            t0 = time.perf_counter()
            m.frames(i, i + 4096)
            blocks.append((time.perf_counter() - t0) * 1000)
        m.close()
        blocks.sort()
        print(f"{name:6} mixdown {whole:5.2f} s ({SECONDS / whole:.0f} times faster than it plays), "
              f"block {blocks[100]:.1f} ms, slowest in a hundred {blocks[197]:.1f} ms")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="latheport-bench-", ignore_cleanup_errors=True) as folder:
        run(Path(folder))
