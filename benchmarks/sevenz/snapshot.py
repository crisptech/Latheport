"""Latheport's extract_to on the whole set, as a tree of (name, size, sha256) plus the notes it gave, or the error.
Run it before the change and after, then compare the two files.

    .venv\\Scripts\\python.exe benchmarks\\sevenz\\snapshot.py SET_DIR OUT.json            (take a snapshot)
    .venv\\Scripts\\python.exe benchmarks\\sevenz\\snapshot.py --compare BEFORE.json AFTER.json

One subprocess per archive, one at a time. Archives the main program would not send to 7z (volumes) are skipped.
"""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def work(arc: Path) -> dict:
    sys.path.insert(0, str(ROOT))
    from latheport.converters import archives
    out = Path(tempfile.mkdtemp(prefix="snap_")) / "x"
    notes: list[str] = []
    row: dict = {"error": None}
    try:
        archives.extract_to(arc, out, "7z", notes)
    except BaseException as exc:  # noqa: BLE001 - the row is the error
        row["error"] = f"{type(exc).__name__}: {exc}"
    row["notes"] = notes
    files, dirs = {}, []
    if out.exists():
        for p in sorted(out.rglob("*")):
            rel = p.relative_to(out).as_posix()
            if p.is_dir():
                dirs.append(rel)
            else:
                h = hashlib.sha256()
                with p.open("rb") as f:
                    while c := f.read(1 << 20):
                        h.update(c)
                files[rel] = [p.stat().st_size, h.hexdigest()]
    row["files"], row["dirs"] = files, dirs
    return row


def main() -> None:
    if sys.argv[1] == "--work":
        print("JSON" + json.dumps(work(Path(sys.argv[2]))))
        return
    if sys.argv[1] == "--compare":
        a, b = (json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[2:4])
        same = changed = 0
        for name in sorted(a):
            x, y = a[name], b.get(name)
            tree = y and x["files"] == y["files"] and x["dirs"] == y["dirs"]
            if tree and x["error"] == y["error"] and x["notes"] == y["notes"]:
                same += 1
                continue
            changed += 1
            print(f"{name}: tree {'same' if tree else 'DIFFERENT'}; before error={x['error']!r} notes={x['notes']}"
                  f"\n    after  error={y and y['error']!r} notes={y and y['notes']}")
        print(f"{same} identical (tree, notes, error), {changed} differ, of {len(a)}")
        return
    sets, rows = Path(sys.argv[1]), {}
    for arc in sorted(sets.glob("*.7z")):
        r = subprocess.run([sys.executable, "-I", __file__, "--work", str(arc)], capture_output=True, text=True,
                           timeout=900, check=False)
        line = next((ln for ln in r.stdout.splitlines() if ln.startswith("JSON")), None)
        rows[arc.name] = json.loads(line[4:]) if line else {"error": f"worker exit {r.returncode}: {r.stderr[-200:]}",
                                                            "notes": [], "files": {}, "dirs": []}
        print(f"{arc.name:40} {len(rows[arc.name]['files']):4} files  {rows[arc.name]['error'] or 'ok'!s:.90}", flush=True)
    Path(sys.argv[2]).write_text(json.dumps(rows, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
