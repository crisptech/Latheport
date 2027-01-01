"""Makes the two benchmark inputs for benchmarks\\iso\\speed.py and readback.py.

    .venv\\Scripts\\python.exe benchmarks\\iso\\make_inputs.py OUT_DIR

OUT_DIR\\big holds one 300 MB file (pseudo-random, same every time); OUT_DIR\\small holds 1,000 files of 0 to 4 KB
in 20 folders. Delete OUT_DIR when done.
"""

import random
import sys
from pathlib import Path


def main() -> None:
    out = Path(sys.argv[1])
    rng = random.Random(7)
    (out / "big").mkdir(parents=True)
    block = rng.randbytes(1 << 20)
    with (out / "big" / "movie 300MB.bin").open("wb") as f:
        for i in range(300):
            f.write(block[i:] + block[:i])  # shifted copies: not all alike, cheap to make
    for i in range(1000):
        d = out / "small" / f"folder {i % 20:02d}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"File number {i:04d}.txt").write_bytes(rng.randbytes(rng.randrange(0, 4096)))
    print("made", out)


if __name__ == "__main__":
    main()
