"""Checks diskport's scan against the ground truth of a tree built by maketree.py.

    python benchmarks/space/dpcheck.py --files 2000           builds a tree in the temp folder, scans, checks, removes
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checktree
import maketree

MARKER = maketree.MARKER


def as_scan(snap):
    """diskport's snapshot in the checker's shape (the generator's marker file left out, as the manifest does)."""
    files, folders, marker = {}, {}, (0, 0)
    for r in range(1, snap.rows):
        rel = snap.rel_path(r)
        if rel == MARKER:
            marker = (snap.logical[r], snap.on_disk[r])
            continue
        if snap.is_dir(r):
            folders[rel] = (snap.total_logical[r], snap.total_on_disk[r])
        else:
            files[rel] = (snap.logical[r], snap.on_disk[r])
    folders[""] = (snap.total_logical[0] - marker[0], snap.total_on_disk[0] - marker[1])
    return {"files": files, "folders": folders}


def scan_with_diskport(root, threads=None):
    import diskport
    with diskport.Scan(root, threads) as s:
        t0 = time.perf_counter()
        snap = s.wait()
        return as_scan(snap), time.perf_counter() - t0, s.progress()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--root")
    a = ap.parse_args()
    root = a.root or os.path.join(tempfile.gettempdir(), f"lp-dpcheck-{a.files}-{a.seed}")
    if os.path.exists(root):
        maketree.remove(root, outside=True)
    t0 = time.perf_counter()
    manifest = maketree.build(root, files=a.files, seed=a.seed)
    print(f"built {a.files} files in {time.perf_counter() - t0:.1f} s")
    try:
        scan, secs, prog = scan_with_diskport(root)
        diffs = checktree.check(scan, manifest)
        print(f"diskport: {secs * 1000:.0f} ms, {prog.files} files, {prog.folders} folders, errors {prog.errors}; "
              f"{len(diffs)} differences")
        for d in diffs[:20]:
            print("  ", d)
        ref = checktree.check(checktree.reference_scan(root), manifest)
        naive = checktree.check(checktree.naive_scan(root), manifest)
        print(f"reference scanner: {len(ref)} differences (control: must be 0); "
              f"naive scanner: {len(naive)} differences (control: must be above 0)")
        return 1 if diffs or ref or not naive else 0
    finally:
        if not a.keep:
            maketree.remove(root, outside=True)


if __name__ == "__main__":
    sys.exit(main())
