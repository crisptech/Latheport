"""Builds the 7z test set for the py7zr removal (M20) from nothing but this repo and py7zr's writer.

    .venv\\Scripts\\python.exe benchmarks\\sevenz\\make_set.py OUT_DIR [--no-big]

OUT_DIR gets: src_many\\ (the small-files tree), big.bin (200 MB), and the archives in OUT_DIR\\set\\.
Everything is seeded, so a rebuild gives the same sources. py7zr is needed here only as a writer; the
archives are what packport and Latheport are then judged on (parity.py, speed.py).

What is in the set:
  ours_*        Latheport's own writer (several blocks, x86 + LZMA2)
  py_<filter>   py7zr's writer, one solid block each: copy, lzma, lzma2, bcj+lzma2, delta+lzma2, bzip2,
                deflate, ppmd, and brotli/zstd (7-Zip forks' coders; py7zr only)
  py_enc*       AES-256 (data only, and data with the header encrypted)
  py_vol.7z.NNN a multi-volume archive
  bad_*         damaged copies: cut short, flipped bytes
py7zr cannot write a non-solid archive (it raises on the second flush), so the non-solid case is the
ours_many_small_blocks archive: one folder per 64 KB block.
"""

import hashlib
import os
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def build_many(root: Path) -> Path:
    """About 200 small files in nested folders, with empty files, empty folders and names beyond ASCII."""
    rng = random.Random(7)
    words = [bytes(rng.choices(b"abcdefghijklmnopqrstuvwxyz", k=rng.randint(3, 9))) for _ in range(400)]
    src = root / "src_many"
    if src.exists():
        shutil.rmtree(src)
    src.mkdir(parents=True)
    (src / "empty folder").mkdir()
    (src / "nested" / "empty" / "deeper").mkdir(parents=True)
    (src / "empty file.txt").write_bytes(b"")
    (src / "nested" / "also empty.bin").write_bytes(b"")
    for name in ("naïve café.txt", "日本語のファイル.txt", "Ελληνικά.txt", "emoji 😀.txt", "a b  c.txt", "dots.in.name.tar.txt"):
        (src / name).write_bytes(b" ".join(rng.choices(words, k=200)))
    for i in range(190):
        folder = src / ("nested" if i % 3 else "other") / f"d{i % 7}"
        folder.mkdir(parents=True, exist_ok=True)
        size = rng.choice((1, 10, 100, 1_000, 5_000, 30_000))
        body = b" ".join(rng.choices(words, k=size // 5 + 1))[:size]
        if i % 10 == 0:
            body = rng.randbytes(size)  # incompressible
        (folder / f"file {i:03}.dat").write_bytes(body)
    (src / "x86.bin").write_bytes(bytes([0xE8, 1, 2, 3, 4, 0x90] * 4000))  # call opcodes, so BCJ changes bytes
    return src


def build_big(path: Path, size: int = 200 << 20) -> None:
    """One 200 MB file: seeded words in runs (compresses to roughly a third), with random stretches."""
    if path.exists() and path.stat().st_size == size:
        return
    rng = random.Random(11)
    words = [bytes(rng.choices(b"abcdefghijklmnopqrstuvwxyz", k=rng.randint(3, 11))) for _ in range(5000)]
    with path.open("wb") as f:
        written = 0
        while written < size:
            if rng.random() < 0.15:
                chunk = rng.randbytes(1 << 16)
            else:
                chunk = b" ".join(rng.choices(words, k=9000))[: 1 << 16]
            chunk = chunk[: size - written]
            f.write(chunk)
            written += len(chunk)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    import py7zr

    out = Path(sys.argv[1])
    big = "--no-big" not in sys.argv
    sets = out / "set"
    sets.mkdir(parents=True, exist_ok=True)
    many = build_many(out)
    if big:
        build_big(out / "big.bin")

    from latheport.converters import sevenz

    def items(src: Path):
        return [(src.name, src)] + [(f"{src.name}/{p.relative_to(src).as_posix()}", p) for p in sorted(src.rglob("*"))]

    sevenz.write(sets / "ours_many.7z", items(many))
    old = sevenz.BLOCK_MIN, sevenz.BLOCK_MAX
    sevenz.BLOCK_MIN = sevenz.BLOCK_MAX = 64 << 10
    sevenz.write(sets / "ours_many_small_blocks.7z", items(many))
    sevenz.BLOCK_MIN, sevenz.BLOCK_MAX = old
    if big:
        sevenz.write(sets / "ours_big.7z", [("big.bin", out / "big.bin")])

    filters = {
        "copy": [{"id": py7zr.FILTER_COPY}],
        "lzma": [{"id": py7zr.FILTER_LZMA, "preset": 6}],
        "lzma2": [{"id": py7zr.FILTER_LZMA2, "preset": 6}],
        "bcj_lzma2": [{"id": py7zr.FILTER_X86}, {"id": py7zr.FILTER_LZMA2, "preset": 6}],
        "delta_lzma2": [{"id": py7zr.FILTER_DELTA, "dist": 4}, {"id": py7zr.FILTER_LZMA2, "preset": 6}],
        "bzip2": [{"id": py7zr.FILTER_BZIP2}],
        "deflate": [{"id": py7zr.FILTER_DEFLATE}],
        "ppmd": [{"id": py7zr.FILTER_PPMD, "order": 6, "mem": 24}],
        "brotli": [{"id": py7zr.FILTER_BROTLI, "level": 5}],
        "zstd": [{"id": py7zr.FILTER_ZSTD, "level": 5}],
    }
    for name, flt in filters.items():
        with py7zr.SevenZipFile(sets / f"py_{name}.7z", "w", filters=flt) as z:
            z.writeall(many, "src_many")
    if big:
        with py7zr.SevenZipFile(sets / "py_big_lzma2.7z", "w") as z:
            z.write(out / "big.bin", "big.bin")

    with py7zr.SevenZipFile(sets / "py_enc.7z", "w", password="secret") as z:
        z.writeall(many, "src_many")
    with py7zr.SevenZipFile(sets / "py_enc_header.7z", "w", password="secret", header_encryption=True) as z:
        z.writeall(many, "src_many")

    try:  # multi-volume: 100 KB pieces
        import multivolumefile
        with multivolumefile.open(sets / "py_vol.7z", "wb", volume=100_000) as vol, py7zr.SevenZipFile(vol, "w") as z:
            z.writeall(many, "src_many")
    except Exception as exc:  # noqa: BLE001 - recorded, not fatal
        print("multi-volume not made:", exc)

    # damaged copies of the small LZMA2 and the PPMd archives (and the one our writer made)
    for base in ("py_lzma2", "ours_many", "py_ppmd"):
        data = (sets / f"{base}.7z").read_bytes()
        n = len(data)
        cuts = {"cut_half": data[: n // 2], "cut_tail100": data[:-100], "cut_head": data[:100]}
        for tag, blob in cuts.items():
            (sets / f"bad_{base}_{tag}.7z").write_bytes(blob)
        for tag, where in (("flip_data", 32 + (n - 32) // 4), ("flip_header", n - 20), ("flip_sig", 14)):
            b = bytearray(data)
            for k in range(4):
                b[where + k] ^= 0xFF
            (sets / f"bad_{base}_{tag}.7z").write_bytes(bytes(b))
        (sets / f"bad_{base}_zeros.7z").write_bytes(data[:32] + bytes(n - 32))
    print("made", len(list(sets.iterdir())), "files in", sets, "; big:", big, "; pid", os.getpid())


if __name__ == "__main__":
    main()
