"""Effects rack timings: the cost of one playback chunk (4,096 frames, 85 ms of sound at 48 kHz) and of rendering
one minute of 48 kHz stereo, per effect and for the whole rack, so an hour's save can be read off.

    .venv\\Scripts\\python.exe -m benchmarks.sound.rack
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

from latheport.sound import model
from latheport.sound import rack as fx
from tests.test_sound_model import noise, wav

RATE = 48000
RACKS = {"EQ (4 bands)": (fx.EQ(),), "compressor": (fx.Compress(),), "limiter": (fx.Limit(),),
         "all three": (fx.EQ(), fx.Compress(), fx.Limit())}


def best(f, runs=3):
    t = []
    for _ in range(runs):
        s = time.perf_counter()
        f()
        t.append(time.perf_counter() - s)
    return min(t)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="rack-bench-") as d:
        run(Path(d))  # returns before the folder goes, so the memory map is closed


def run(d: Path) -> None:
    tl = model.Timeline(model.open_source(wav(d / "a.wav", noise(60 * RATE)), d))
    x = tl.frames(0, 4096)
    print("effect            chunk (ms of 85)   minute render (s)   hour (s, x60)   preroll (s)")
    for name, rack in RACKS.items():
        chain = fx.Chain(RATE, rack)
        chain.process(x)
        chunk = best(lambda c=chain: c.process(x), 20)
        minute = best(lambda r=rack: [None for _ in fx.stream(tl, 0, len(tl), r)], 2)
        print(f"{name:<17} {chunk * 1000:>8.2f}           {minute:>8.2f}           {minute * 60:>8.0f}"
              f"        {chain.preroll() / RATE:.2f}")
    plain = best(lambda: [None for _ in fx.stream(tl, 0, len(tl), ())], 2)
    print(f"{'nothing on':<17} {'-':>8}           {plain:>8.2f}           {plain * 60:>8.0f}")


if __name__ == "__main__":
    main()
