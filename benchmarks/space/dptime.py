"""Times diskport against the plain-Python scanners on one generated tree, taking turns per round (warm cache).

    python benchmarks/space/dptime.py --files 100000 --rounds 3
Each diskport run is its own process, so its memory is measured alone (peak private bytes, psutil).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import checktree
import dpcheck
import maketree

CHILD = r"""
import json, sys, time, psutil, diskport
p = psutil.Process()
base = p.memory_info().private
t0 = time.perf_counter()
s = diskport.Scan(sys.argv[1])
first = None
while True:
    pr = s.progress()
    if first is None and pr.rows >= 1000:
        first = time.perf_counter() - t0
        s.snapshot()  # a usable picture: rows and totals so far
        first_snap = time.perf_counter() - t0
    if pr.done:
        break
    time.sleep(0.002)
snap = s.snapshot()
total = time.perf_counter() - t0
peak = p.memory_info().private - base
print(json.dumps({"secs": total, "first": first_snap if first else total, "rows": snap.rows, "private": peak}))
"""


def run_diskport(root):
    env = dict(os.environ, PYTHONPATH=os.environ.get("DISKPORT_PY", str(HERE.parents[2] / "diskport" / "python")))
    r = subprocess.run([sys.executable, "-c", CHILD, root], capture_output=True, text=True, env=env, check=True)
    return json.loads(r.stdout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=100_000)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    root = os.path.join(tempfile.gettempdir(), f"lp-dptime-{a.files}")
    if os.path.exists(root):
        maketree.remove(root, outside=True)
    t0 = time.perf_counter()
    manifest = maketree.build(root, files=a.files, seed=11)
    print(f"built {a.files} files in {time.perf_counter() - t0:.0f} s", flush=True)
    try:
        import diskport
        with diskport.Scan(root) as s:
            diffs = checktree.check(dpcheck.as_scan(s.wait()), manifest)
        print(f"diskport against the ground truth: {len(diffs)} differences", flush=True)
        for d in diffs[:10]:
            print("  ", d)
        rows = {"diskport": [], "reference (Python, correct)": [], "naive (os.walk, wrong)": []}
        mem, first = [], []
        for i in range(a.rounds):
            d = run_diskport(root)
            rows["diskport"].append(d["secs"])
            mem.append(d["private"])
            first.append(d["first"])
            t = time.perf_counter()
            checktree.reference_scan(root)
            rows["reference (Python, correct)"].append(time.perf_counter() - t)
            t = time.perf_counter()
            checktree.naive_scan(root)
            rows["naive (os.walk, wrong)"].append(time.perf_counter() - t)
            print(f"round {i + 1}: " + ", ".join(f"{k} {v[-1]:.2f} s" for k, v in rows.items()), flush=True)
        for k, v in rows.items():
            print(f"{k}: median {sorted(v)[len(v) // 2]:.3f} s  runs {[f'{x:.3f}' for x in v]}")
        print(f"diskport first usable picture (1,000 rows + a snapshot): median {sorted(first)[len(first) // 2] * 1000:.0f} ms")
        print(f"diskport private memory: median {sorted(mem)[len(mem) // 2] / 1e6:.1f} MB for {a.files} files")
        return 1 if diffs else 0
    finally:
        if not a.keep:
            maketree.remove(root, outside=True)


if __name__ == "__main__":
    sys.exit(main())
