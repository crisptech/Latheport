"""diskport against WizTree on the same generated tree, taking turns (the order flips every round, since one
machine's timings swing between runs). Each side is a fresh process, timed from start to exit:
- diskport: `python -c` that imports diskport, scans and exits (Python's start-up included);
- WizTree: `WizTree64.exe TREE /export=CSV /admin=0` (not elevated, so it lists folders like diskport does, without
  reading the drive's file table directly), CSV writing included.
diskport also reports its scan alone. Both results are scored against the tree's manifest.

    python benchmarks/space/vs_wiztree.py TREE WIZTREE64.EXE [ROUNDS]
"""

import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checktree
import maketree
import wizcheck

CHILD = ("import sys, time, diskport\n"
         "t = time.perf_counter()\n"
         "with diskport.Scan(sys.argv[1]) as s:\n"
         "    s.wait(); p = s.progress()\n"
         "print(time.perf_counter() - t, p.files, p.rows)\n")


def run_diskport(root):
    t = time.perf_counter()
    out = subprocess.run([sys.executable, "-c", CHILD, root], capture_output=True, text=True, check=True).stdout
    wall = time.perf_counter() - t
    scan_s, files, _rows = out.split()
    return wall, float(scan_s), int(files)


def run_wiztree(exe, root, csv_path):
    if os.path.exists(csv_path):
        os.remove(csv_path)
    t = time.perf_counter()
    subprocess.run([exe, root, f"/export={csv_path}", "/admin=0"], check=True, timeout=600)
    return time.perf_counter() - t


def main(argv=None):
    args = argv or sys.argv[1:]
    root, exe = os.path.abspath(args[0]), os.path.abspath(args[1])
    rounds = int(args[2]) if len(args) > 2 else 5
    manifest = maketree.load_manifest(root)
    csv_path = os.path.join(tempfile.gettempdir(), "lp-vs-wiztree.csv")
    dp_wall, dp_scan, wz_wall = [], [], []
    for i in range(rounds):
        order = ("dp", "wz") if i % 2 == 0 else ("wz", "dp")
        for who in order:
            if who == "dp":
                w, s, _files = run_diskport(root)
                dp_wall.append(w)
                dp_scan.append(s)
            else:
                wz_wall.append(run_wiztree(exe, root, csv_path))
        print(f"round {i + 1}: diskport {dp_wall[-1]:.3f} s (scan {dp_scan[-1]:.3f} s), WizTree {wz_wall[-1]:.3f} s",
              flush=True)
    import diskport
    with diskport.Scan(root) as s:
        import dpcheck
        dp_diffs = checktree.check(dpcheck.as_scan(s.wait()), manifest)
    wz_diffs = checktree.check(wizcheck.read(csv_path, root), manifest)
    os.remove(csv_path)
    result = {
        "files": len(manifest["files"]), "rounds": rounds,
        "diskport_wall_median_s": round(statistics.median(dp_wall), 3),
        "diskport_scan_median_s": round(statistics.median(dp_scan), 3),
        "wiztree_wall_median_s": round(statistics.median(wz_wall), 3),
        "diskport_differences": len(dp_diffs),
        "wiztree_differences": len(wz_diffs),
        "wiztree_differences_not_hard_links": sum(1 for d in wz_diffs if "linked-" not in d and "links/" not in d
                                                  and not d.startswith("folder")),
    }
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
