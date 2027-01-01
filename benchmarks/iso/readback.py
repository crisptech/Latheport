"""Reads an input folder's ISO back through both readers and both writers, and prints a table.

    .venv\\Scripts\\python.exe benchmarks\\iso\\readback.py INPUT_DIR [INPUT_DIR ...]

For each folder: writes it with isowrite (new) and with pycdlib (old), runs the structure check where the image is
small, and compares every tree (Rock Ridge real names, Joliet, plain ISO) as read by packport and by pycdlib against
the folder: names, sizes and sha256.
"""

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import isoread

from latheport.converters import archives


def main() -> None:
    for arg in sys.argv[1:]:
        src = Path(arg)
        tmp = Path(tempfile.mkdtemp(prefix="isoreadback_"))
        want = isoread.expected(src)
        try:
            for which, writer in (("new", archives._write_iso), ("old", isoread.pycdlib_write)):
                iso = tmp / f"{which}.iso"
                t = time.perf_counter()
                writer(src, iso)
                took = time.perf_counter() - t
                line = [f"{src.name:10} {which}: {iso.stat().st_size:>12,} bytes, wrote in {took:5.1f} s"]
                if iso.stat().st_size < (200 << 20):
                    line.append(f"check: {isoread.check(iso) or 'ok'}")
                for tree in ("rr", "joliet", "iso"):
                    pk, _ = isoread.read_packport(iso, tree)
                    pc = isoread.read_pycdlib(iso, tree)
                    line.append(f"{tree}: packport {'same' if pk == want[tree] else 'DIFFERENT'}, "
                                f"pycdlib {'same' if pc == want[tree] else 'DIFFERENT'}")
                print("\n   ".join(line), f"({len(want['rr'])} entries)")
                iso.unlink()
        finally:
            for f in tmp.glob("*"):
                f.unlink()
            tmp.rmdir()


if __name__ == "__main__":
    main()
