"""Speed and peak memory of py7zr against packport on the big and the small-files archives, taking turns.

    .venv\\Scripts\\python.exe -I benchmarks\\sevenz\\speed.py SET_DIR [ROUNDS=5]

Each run is its own subprocess (so memory is that run's peak working set, summed over the process tree through
psutil polling at 20 ms), extracting to a fresh temp folder. Order per archive: py7zr, packport, py7zr, packport...
One run at a time.
"""

import json
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CODE = {
    "py7zr": "import py7zr,sys\nwith py7zr.SevenZipFile(sys.argv[1]) as z: z.extractall(sys.argv[2])",
    "packport": (
        "import packport,sys,os\n"
        "with packport.open(sys.argv[1]) as a:\n"
        "    for m,s in a.files():\n"
        "        p=os.path.join(sys.argv[2],m.name); os.makedirs(os.path.dirname(p),exist_ok=True)\n"
        "        with open(p,'wb') as f:\n"
        "            while c:=s.read(1<<20): f.write(c)\n"),
}


def run(engine: str, arc: Path) -> tuple[float, float]:
    import psutil
    out = Path(tempfile.mkdtemp(prefix="sz_"))
    try:
        t = time.perf_counter()
        p = subprocess.Popen([sys.executable, "-I", "-c", CODE[engine], str(arc), str(out)])
        peak, ps = 0, psutil.Process(p.pid)
        while p.poll() is None:
            try:
                rss = ps.memory_info().rss + sum(c.memory_info().rss for c in ps.children(recursive=True))
                peak = max(peak, rss)
            except psutil.Error:
                pass
            time.sleep(0.02)
        elapsed = time.perf_counter() - t
        if p.returncode:
            raise SystemExit(f"{engine} {arc.name} exit {p.returncode}")
        return elapsed, peak / 2**20
    finally:
        shutil.rmtree(out, ignore_errors=True)


def main() -> None:
    sets, rounds = Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 5
    result = {}
    for name in ("py_big_lzma2.7z", "ours_big.7z", "py_lzma2.7z", "ours_many.7z", "py_ppmd.7z", "py_bzip2.7z"):
        arc = sets / name
        if not arc.exists():
            continue
        times = {"py7zr": [], "packport": []}
        mems = {"py7zr": [], "packport": []}
        for _ in range(rounds if "big" not in name else max(3, rounds - 2)):
            for engine in ("py7zr", "packport"):
                t, m = run(engine, arc)
                times[engine].append(t)
                mems[engine].append(m)
        result[name] = {e: {"median_s": round(statistics.median(times[e]), 2),
                            "median_peak_mb": round(statistics.median(mems[e])), "runs_s": [round(x, 2) for x in times[e]]}
                        for e in times}
        a, b = result[name]["py7zr"], result["" + name]["packport"]
        print(f"{name:22} py7zr {a['median_s']:7.2f}s {a['median_peak_mb']:5} MB | packport {b['median_s']:7.2f}s "
              f"{b['median_peak_mb']:5} MB | ratio {b['median_s'] / a['median_s']:.2f}x", flush=True)
    if len(sys.argv) > 3:
        Path(sys.argv[3]).write_text(json.dumps(result, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
