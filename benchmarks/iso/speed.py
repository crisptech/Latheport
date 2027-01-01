"""Speed and peak memory of the old ISO writer (pycdlib) against isowrite, taking turns.

    .venv\\Scripts\\python.exe benchmarks\\iso\\speed.py INPUT_DIR [ROUNDS=5]

Each run is its own subprocess (memory is that run's peak working set, summed over the process tree through psutil
polling at 20 ms), writing to a fresh temp folder. Order: old, new, old, new... One run at a time. Prints the
median seconds, median peak MB and the image size for each.
"""

import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = {
    "old": "import sys; sys.path[:0] = [sys.argv[3], sys.argv[3] + '/tests']; import isoread; "
           "from pathlib import Path; isoread.pycdlib_write(Path(sys.argv[1]), Path(sys.argv[2]))",
    "new": "import sys; sys.path.insert(0, sys.argv[3]); from pathlib import Path; "
           "from latheport.converters import archives; archives._write_iso(Path(sys.argv[1]), Path(sys.argv[2]))",
}


def run(engine: str, src: Path) -> tuple[float, float, int]:
    import psutil
    out = Path(tempfile.mkdtemp(prefix="isobench_"))
    dst = out / "o.iso"
    try:
        t = time.perf_counter()
        p = subprocess.Popen([sys.executable, "-c", CODE[engine], str(src), str(dst), str(ROOT)])
        peak, ps = 0, psutil.Process(p.pid)
        while p.poll() is None:
            try:
                rss = ps.memory_info().rss + sum(c.memory_info().rss for c in ps.children(recursive=True))
                peak = max(peak, rss)
            except psutil.Error:
                pass
            time.sleep(0.02)
        took = time.perf_counter() - t
        if p.returncode:
            raise SystemExit(f"{engine} failed with exit code {p.returncode}")
        return took, peak / 2**20, dst.stat().st_size
    finally:
        for f in out.glob("*"):
            f.unlink()
        out.rmdir()


def main() -> None:
    src, rounds = Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 5
    results: dict[str, list] = {"old": [], "new": []}
    for _ in range(rounds):
        for engine in ("old", "new"):
            results[engine].append(run(engine, src))
    for engine, rows in results.items():
        print(f"{engine}: {statistics.median(r[0] for r in rows):.2f} s, "
              f"{statistics.median(r[1] for r in rows):.0f} MB peak, {rows[0][2]:,} bytes   "
              f"(times {[round(r[0], 2) for r in rows]})")
    ratio = statistics.median(r[0] for r in results["new"]) / statistics.median(r[0] for r in results["old"])
    print(f"new / old time = {ratio:.2f}")


if __name__ == "__main__":
    main()
