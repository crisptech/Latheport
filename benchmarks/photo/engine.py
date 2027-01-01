"""How long the photo editor's engine takes from a dab to finished pixels: 100 layers of 8000 x 6000.

    python benchmarks/photo/engine.py [layers]

Needs about 80 MB a layer. Times are medians of 60 dabs; "view" is 2560 x 1440 at full size, then the whole picture
at a quarter of its size.
"""
import statistics
import sys
import time

import numpy as np

try:
    from pixport.paint import Canvas
except ImportError:
    from pixport_native import Canvas

W, H = 8000, 6000
N = int(sys.argv[1]) if len(sys.argv) > 1 else 100
MODES = ["normal", "multiply", "screen", "overlay", "soft-light", "normal", "color-dodge", "luminosity"]


def ms(f):
    t = time.perf_counter()
    f()
    return (time.perf_counter() - t) * 1000


def main():
    rng = np.random.default_rng(1)
    noise = (rng.random((H // 8, W // 8, 4)) * 255).astype(np.uint8).repeat(8, 0).repeat(8, 1)
    c = Canvas(W, H, 8)
    ids = []
    t = time.perf_counter()
    for i in range(N):
        n = c.add("pixels", name=str(i))
        p = np.roll(noise, i * 37, 1)
        # every layer covers about two fifths of the picture, as real ones seldom fill it
        y = (i * 997) % (H // 2)
        c.put(n, 0, y, np.ascontiguousarray(p[y:y + H * 2 // 5]))
        c.set(n, mode=MODES[i % len(MODES)], opacity=0.6)
        ids.append(n)
    print(f"{N} layers, {c.bytes()[0] / 1e9:.2f} GB, filled in {time.perf_counter() - t:.1f} s")
    views = [("100 %", 0, 2700, 2300, np.zeros((1440, 2560, 4), np.uint8)),
             ("whole at 1/4", 2, 0, 0, np.zeros((H // 4, W // 4, 4), np.uint8))]
    for name, level, x, y, out in views:
        c.show(level, x, y, out)  # smaller levels are made here, once
        for k, where in ((N - 1, "top"), (N // 2, "middle"), (1, "second")):
            c.work_on(ids[k])
            first = ms(lambda level=level, x=x, y=y, out=out: c.show(level, x, y, out))
            got = [f"first {first:7.1f}"]
            for size in (100, 500):
                c.stroke(ids[k], size, (1.0, 0.2, 0.1), hardness=0.5, opacity=0.8, spacing=0.1)
                times = []
                for i in range(60):
                    # each step is longer than the space between dabs, so every one puts at least one down
                    px = x * 2 ** level + 600 + i * size * 0.15 % 1300
                    py = y * 2 ** level + 500 + i * size * 0.06 % 500

                    def dab(px=px, py=py, level=level, x=x, y=y, out=out):
                        assert c.stroke_to([(px, py, 1.0)])
                        c.show(level, x, y, out)
                    times.append(ms(dab))
                c.stroke_end()
                times.sort()
                got.append(f"{size} px brush {statistics.median(times):5.2f} (worst {times[-1]:6.2f})")
            print(f"  {name:13} {where:7}", "  ".join(got), "ms")
    c.step("Opacity")
    c.set(ids[N // 2], opacity=0.3)
    print(f"  undo an opacity and show: {ms(lambda: (c.undo(), c.show(2, 0, 0, views[1][4]))):.1f} ms")
    print(f"  everything flat, floats: {ms(lambda: c.flat(0, 0, W, H)):.0f} ms")


main()
