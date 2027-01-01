"""Adds archives with hostile names to the 7z set (names patched in after py7zr writes them, as
tests/test_archive_safety.py does): one level up, a ':' in a name, a drive-like name, a device name, the same name
twice (written as two sources that are renamed to match), and a very deep path.

    .venv\\Scripts\\python.exe benchmarks\\sevenz\\make_hostile.py SET_DIR
"""

import struct
import sys
import zlib
from pathlib import Path


def make(path: Path, entries: dict[str, bytes], rename: dict[str, str]) -> None:
    import py7zr
    with py7zr.SevenZipFile(path, "w") as z:
        z.encoded_header_mode = False
        for name, data in entries.items():
            z.writestr(data, name)
    data = bytearray(path.read_bytes())
    for old, new in rename.items():
        o, n = old.encode("utf-16-le"), new.encode("utf-16-le")
        assert len(o) == len(n)
        i = data.index(o)
        data[i:i + len(o)] = n
    off, size = struct.unpack_from("<QQ", data, 12)
    struct.pack_into("<I", data, 28, zlib.crc32(data[32 + off:32 + off + size]))
    struct.pack_into("<I", data, 8, zlib.crc32(data[12:32]))
    path.write_bytes(bytes(data))


def main() -> None:
    sets = Path(sys.argv[1])
    make(sets / "py_hostile.7z",
         {"xx/up.txt": b"no", "d/qqx.txt": b"qx", "zzz.txt": b"drive-like", "CON": b"con", "ok.txt": b"ok", "empty.txt": b"",
          "d/dup1.txt": b"first", "d/dup2.txt": b"second"},
         {"xx/up.txt": "../up.txt", "d/qqx.txt": "d/q:x.txt", "zzz.txt": "z:z.txt", "d/dup2.txt": "d/dup1.txt"})
    make(sets / "py_hostile_abs.7z", {"aa/abs.txt": b"abs", "fine.txt": b"fine"}, {"aa/abs.txt": "/a/abs.txt"})
    print("made hostile archives")


if __name__ == "__main__":
    main()
