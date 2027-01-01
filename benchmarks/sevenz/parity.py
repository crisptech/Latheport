"""py7zr against packport on every archive of the set: what each lists, the size and sha256 of every file, and
for damaged archives what each does. One subprocess per (engine, archive), so a crash or hang is one row.

    .venv\\Scripts\\python.exe -I benchmarks\\sevenz\\parity.py SET_DIR [OUT.json]

The worker side (engine ARCHIVE) prints one JSON line: {"files": {name: [size, sha256]}, "dirs": [...],
"error": "ClassName: message" or None, "seconds": s}.
"""

import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def walk(root: Path):
    files, dirs = {}, []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_dir():
            dirs.append(rel)
        else:
            h, n = hashlib.sha256(), 0
            with p.open("rb") as f:
                while chunk := f.read(1 << 20):
                    h.update(chunk)
                    n += len(chunk)
            files[rel] = [n, h.hexdigest()]
    return files, dirs


def work(engine: str, archive: Path) -> dict:
    out = {"files": {}, "dirs": [], "error": None}
    start = time.perf_counter()
    try:
        if engine == "py7zr":
            import py7zr
            with tempfile.TemporaryDirectory() as tmp:
                if archive.name.endswith("py_vol.7z"):
                    import multivolumefile
                    with multivolumefile.open(archive, "rb") as vol, py7zr.SevenZipFile(vol) as z:
                        z.extractall(tmp)
                else:
                    with py7zr.SevenZipFile(archive) as z:
                        z.extractall(tmp)
                out["files"], out["dirs"] = walk(Path(tmp))
        else:
            import packport
            target = archive.with_name(archive.name + ".0001") if archive.name.endswith("py_vol.7z") else archive
            with packport.open(target) as a:
                for m in a.members:
                    if m.is_dir:
                        out["dirs"].append(m.name.strip("/"))
                for m, stream in a.files():
                    h, n = hashlib.sha256(), 0
                    while chunk := stream.read(1 << 20):
                        h.update(chunk)
                        n += len(chunk)
                    out["files"][m.name] = [n, h.hexdigest()]
                out["dirs"].sort()
    except BaseException as exc:  # noqa: BLE001 - the row is the error
        out["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    out["seconds"] = round(time.perf_counter() - start, 2)
    return out


def main() -> None:
    if sys.argv[1] in ("py7zr", "packport"):
        print("JSON" + json.dumps(work(sys.argv[1], Path(sys.argv[2]))))
        return
    sets = Path(sys.argv[1])
    rows = {}
    for arc in sorted([*sets.glob("*.7z"), *sets.glob("*.7z.0001")]):
        if arc.name.startswith("bad_") is False and "big" in arc.name:
            continue  # the big ones are for speed.py
        arc = arc.with_name(arc.name[:-5]) if arc.name.endswith(".0001") else arc  # a volume set: its base name
        row = {}
        for engine in ("py7zr", "packport"):
            try:
                r = subprocess.run([sys.executable, "-I", __file__, engine, str(arc)], capture_output=True, text=True,
                                   timeout=300, check=False)
                line = next((ln for ln in r.stdout.splitlines() if ln.startswith("JSON")), None)
                row[engine] = json.loads(line[4:]) if line else {"error": f"worker exit {r.returncode}", "files": {},
                                                                   "dirs": []}
            except subprocess.TimeoutExpired:
                row[engine] = {"error": "timeout", "files": {}, "dirs": []}
        rows[arc.name] = row
        a, b = row["py7zr"], row["packport"]
        same = a["files"] == b["files"] and a["dirs"] == b["dirs"]
        print(f"{arc.name:42} py7zr {len(a['files']):4} files {a.get('error') or 'ok'!s:.60}  |  "
              f"packport {len(b['files']):4} files {b.get('error') or 'ok'!s:.60}  | {'SAME' if same else 'DIFF'}",
              flush=True)
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(rows, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
