"""Times every rack effect: a 4,096-frame block (85 ms of 48 kHz stereo) as it plays, and a minute in one go.

    .venv\\Scripts\\python.exe benchmarks\\sound\\effects.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from latheport.sound import effects  # noqa: F401 - puts its kinds in rack.KINDS
from latheport.sound import rack as fx

RATE = 48000
x = (np.random.default_rng(0).standard_normal((RATE * 60, 2)) * 0.1).astype(np.float32)
print(f"{'effect':<12}{'block ms':>10}{'slowest':>10}{'minute s':>10}{'before ms':>11}")
for name, kind in fx.KINDS.items():
    chain = fx.Chain(RATE, (kind(),))
    chain.process(x[:4096])
    took = []
    for i in range(4096, 4096 * 201, 4096):
        t = time.perf_counter()
        chain.process(x[i:i + 4096])
        took.append((time.perf_counter() - t) * 1000)
    t = time.perf_counter()
    for i in range(0, len(x), fx.CHUNK):
        chain.process(x[i:i + fx.CHUNK])
    minute = time.perf_counter() - t
    print(f"{name:<12}{np.median(took):>10.2f}{max(took):>10.2f}{minute:>10.2f}{chain.preroll() / RATE * 1000:>11.0f}")
