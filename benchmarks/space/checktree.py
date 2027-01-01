"""Compares a space scan with the manifest of a tree built by maketree.py (the ground truth for M18).

A scan is {"files": {path: (logical, on_disk)}, "folders": {path: (logical, on_disk)}}, paths relative to the tree with
"/" separators, the tree's own folder as "". A name that is another hard link to a file counted earlier is (0, 0);
a junction or symbolic link is listed as a file of (0, 0) and is not followed.

check(scan, manifest) returns a list of differences (empty means the scan is right).
reference_scan(root) is a correct scanner in plain Python following the manifest's rules.
naive_scan(root) is the common wrong one: os.walk and st_size, every hard link counted, junctions followed.
"""
import os
import stat

import maketree

MARKER = maketree.MARKER


def check(scan, manifest):
    """Every difference between scan and the manifest, as readable lines. Sizes are compared exactly."""
    diffs = []
    want = {rel: ((e["logical"], e["on_disk"]) if e["counted"] else (0, 0)) for rel, e in manifest["files"].items()}
    got = {rel: tuple(v) for rel, v in scan["files"].items()}
    for rel in sorted(want.keys() - got.keys()):
        diffs.append(f"file missing from scan: {rel}")
    for rel in sorted(got.keys() - want.keys()):
        diffs.append(f"file in scan but not in the tree: {rel}")
    for rel in sorted(want.keys() & got.keys()):
        if want[rel] != got[rel]:
            diffs.append(f"file {rel}: scan (logical, on disk) {got[rel]}, expected {want[rel]}")
    want_f = {rel: (f["logical"], f["on_disk"]) for rel, f in manifest["folders"].items()}
    got_f = {rel: tuple(v) for rel, v in scan["folders"].items()}
    for rel in sorted(want_f.keys() - got_f.keys()):
        diffs.append(f"folder missing from scan: {rel or '(root)'}")
    for rel in sorted(got_f.keys() - want_f.keys()):
        diffs.append(f"folder in scan but not in the tree: {rel}")
    for rel in sorted(want_f.keys() & got_f.keys()):
        if want_f[rel] != got_f[rel]:
            diffs.append(f"folder {rel or '(root)'}: scan {got_f[rel]}, expected {want_f[rel]}")
    return diffs


def _rel(base, path):
    return path[len(base):].lstrip("\\").replace("\\", "/")


def _fold(files, owners, folders):
    """Adds each counted file's sizes to every folder above it."""
    totals = {d: [0, 0] for d in folders}
    for rel, (logical, on_disk) in files.items():
        if rel not in owners:
            continue
        parts = rel.split("/")[:-1]
        for upto in range(len(parts) + 1):
            t = totals["/".join(parts[:upto])]
            t[0] += logical
            t[1] += on_disk
    return {d: tuple(t) for d, t in totals.items()}


def reference_scan(root):
    """The right way: links not followed, hard links counted once (first path in sorted order), on-disk size from
    GetCompressedFileSizeW rounded up to the cluster."""
    real = os.path.realpath(os.path.abspath(root))
    base = maketree.lp(real)
    cluster = maketree.volume_facts(real)[0]
    found, folders, links = {}, {""}, set()
    stack = [(base, "")]
    while stack:
        path, rel = stack.pop()
        with os.scandir(path) as it:
            entries = [(e.path, e.name) for e in it]
        for full, nm in entries:
            r = f"{rel}/{nm}" if rel else nm
            if r == MARKER:
                continue
            st = os.lstat(full)
            if maketree.is_link(st.st_file_attributes):
                links.add(r)
                found[r] = (maketree.file_id(st), 0, 0)
            elif stat.S_ISDIR(st.st_mode):
                folders.add(r)
                stack.append((full, r))
            else:
                found[r] = (maketree.file_id(st), st.st_size,
                            maketree.size_on_disk(full, cluster))
    owners, seen = set(), set()
    for r in sorted(found):
        if found[r][0] not in seen:
            seen.add(found[r][0])
            owners.add(r)
    files = {r: ((v[1], v[2]) if r in owners else (0, 0)) for r, v in found.items()}
    return {"files": files, "folders": _fold(files, owners, folders)}


def naive_scan(root):
    """The common wrong way: os.walk (junctions followed), st_size for both sizes, every name counted in full."""
    real = os.path.realpath(os.path.abspath(root))
    base = maketree.lp(real)
    files, folders = {}, set()
    for dirpath, dirnames, filenames in os.walk(base, followlinks=True):
        folders.add(_rel(base, dirpath))
        for nm in filenames:
            rel = _rel(base, os.path.join(dirpath, nm))
            if rel == MARKER:
                continue
            size = os.stat(os.path.join(dirpath, nm)).st_size
            files[rel] = (size, size)
    return {"files": files, "folders": _fold(files, set(files), folders)}
