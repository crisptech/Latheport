"""ISO images written by latheport.converters.isowrite (pycdlib is gone from the app).

Every image is read back by two readers that did not write it, packport's and pycdlib's (a dev dependency now),
through each of its trees (Rock Ridge real names, Joliet, plain ISO), and checked against ECMA-119 by a small
validator in isoread.py. The old pycdlib writer is kept in isoread.py so the listings can be compared."""

import ast
import struct
import sys
from pathlib import Path

import pytest

from latheport import cancel
from latheport.converters import archives, isowrite
from latheport.errors import ConversionError
from latheport.safety import Refused

from . import isoread

pytest.importorskip("pycdlib")

TREES = ("rr", "joliet", "iso")


def make(root: Path, files: dict[str, bytes], dirs: tuple[str, ...] = ()) -> Path:
    root.mkdir()
    for d in dirs:
        (root / d).mkdir(parents=True)
    for name, data in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def odd_bytes(n: int, seed: int = 1) -> bytes:
    return bytes((i * 7 + seed) % 251 for i in range(n))


def chars_iso_rewrites() -> dict[str, bytes]:
    """One file for every ASCII character _iso_name rewrites that Windows allows in a name, and some it keeps."""
    bad = [c for c in " !#$%&'()+,-;=@[]^`{}~" if c not in "_"]
    files = {f"a{c}b.txt": odd_bytes(40, i) for i, c in enumerate(bad)}
    files.update({"lower.TXT": b"1", "UPPER": b"2", "dot.in.name.tar.gz": b"3", ".hidden": b"4", "noext": b"5",
                  "trailing.dots": b"6", "é-ü.txt": b"7", "ab.c.d.e": b"8"})
    return files


CASES = {
    "empty_folder": ({}, ("empty",)),
    "one_file": ({"hello.txt": b"hello, disc"}, ()),
    "empty_file": ({"zero.bin": b"", "also/zero.bin": b"", "full.bin": b"x" * 10}, ()),
    "thousand_small": ({f"f{i:04d}.dat": odd_bytes(i % 300, i) for i in range(1000)}, ()),
    "nested_seven": ({"1/2/3/4/5/6/7/deep.txt": b"deepest", "1/2/top.txt": b"t"}, ()),
    "unicode": ({"日本語のファイル.txt": b"cjk", "emoji 😀🎉.txt": b"emoji", "éclair.txt": b"combining",
                 "العربية.md": b"arabic", "mix/中文/子目录/文件.bin": odd_bytes(3000)}, ()),
    "long_names": ({"n" * 100 + ".txt": b"a", "m" * 200 + ".markdown": b"b", "字" * 90 + ".txt": b"c",
                    "é" * 60 + ".dat": b"d"}, ()),
    "clashes": ({f"{'same-prefix-' * 4}{i}.txt": odd_bytes(10 + i, i) for i in range(12)}
                | {"README.txt": b"1", "readme.TXT": b"2".ljust(9, b"."), "Read Me.txt": b"3", "read_me.txt": b"4",
                   "a b.c": b"5", "a_b.c": b"6", "a-b.c": b"7"}, ("dir one", "dir_one", "DIR-ONE")),
    "characters": (chars_iso_rewrites(), ()),
    "sector_edges": ({f"s{n}.bin": odd_bytes(n, n % 5) for n in (1, 2047, 2048, 2049, 4096, 4097, 100_000)}, ()),
}


@pytest.fixture(params=sorted(CASES))
def case(request, tmp_path):
    files, dirs = CASES[request.param]
    return request.param, make(tmp_path / "src", files, dirs)


def write(src: Path, dst: Path) -> Path:
    archives._write_iso(src, dst)
    return dst


def test_every_reader_reads_every_tree_back(case, tmp_path):
    name, src = case
    iso = write(src, tmp_path / "out.iso")
    want = isoread.expected(src)
    for tree in TREES:
        assert isoread.read_pycdlib(iso, tree) == want[tree], f"pycdlib {tree}"
        listing, _ = isoread.read_packport(iso, tree)
        assert listing == want[tree], f"packport {tree}"
    assert len(want["rr"]) == len(want["joliet"]) == len(want["iso"])
    if name == "thousand_small":
        assert len(want["rr"]) == 1000


def test_packport_picks_the_rock_ridge_names_itself(tmp_path):
    src = make(tmp_path / "src", {"Mixed Case é.txt": b"x"})
    iso = write(src, tmp_path / "o.iso")
    listing, picked = isoread.read_packport(iso, "rr")
    assert picked == "rr" and list(listing) == ["Mixed Case é.txt"]


def test_the_checker_finds_nothing_wrong(case, tmp_path):
    _, src = case
    assert isoread.check(write(src, tmp_path / "out.iso")) == []


def test_old_and_new_list_the_same(case, tmp_path):
    _, src = case
    new, old = write(src, tmp_path / "new.iso"), tmp_path / "old.iso"
    isoread.pycdlib_write(src, old)
    for tree in TREES:
        assert isoread.read_pycdlib(new, tree) == isoread.read_pycdlib(old, tree), f"pycdlib {tree}"
        assert isoread.read_packport(new, tree)[0] == isoread.read_packport(old, tree)[0], f"packport {tree}"


def test_a_single_file_goes_on_the_disc_by_itself(tmp_path):
    f = tmp_path / "Some Movie.mkv"
    f.write_bytes(odd_bytes(5000))
    iso = write(f, tmp_path / "one.iso")
    assert isoread.read_pycdlib(iso, "rr") == {"Some Movie.mkv": (False, 5000, isoread.sha_of(f))}
    assert isoread.check(iso) == []
    assert iso.read_bytes()[16 * 2048 + 40:16 * 2048 + 72].rstrip() == b"SOME_MOVIE"


def test_the_volume_name_comes_from_the_file_name(tmp_path):
    src = make(tmp_path / "My Photos 2026", {"a": b"1"})
    iso = write(src, tmp_path / "x.iso")
    data = iso.read_bytes()
    assert data[16 * 2048 + 40:16 * 2048 + 72].rstrip() == b"MY_PHOTOS_2026"
    assert data[17 * 2048 + 40:17 * 2048 + 72] == "MY_PHOTOS_2026".encode("utf-16-be") + b"\0 \0 "
    assert data[18 * 2048] == 255 and data[17 * 2048 + 88:17 * 2048 + 91] == b"%/E"


# ---- nesting, as before: seven folders below the top are fine, eight are refused in words

def test_eight_levels_work_and_nine_are_refused(tmp_path):
    ok = make(tmp_path / "ok", {"/".join(f"d{i}" for i in range(7)) + "/f.txt": b"x"})
    iso = write(ok, tmp_path / "ok.iso")
    assert isoread.check(iso) == [] and "d0/d1/d2/d3/d4/d5/d6/f.txt" in isoread.read_pycdlib(iso, "rr")
    deep = make(tmp_path / "deep", {"/".join(f"d{i}" for i in range(8)) + "/f.txt": b"x"})
    with pytest.raises(ConversionError, match="nested too deep for an ISO"):
        write(deep, tmp_path / "deep.iso")


# ---- big and awkward

def test_a_file_over_the_extent_limit_is_written_as_several_extents(tmp_path, monkeypatch):
    """Level 3 files over 4 GiB use several extents; the limit is made small here so 20 KB shows it."""
    monkeypatch.setattr(isowrite, "MAX_EXTENT", 4 * 2048)
    src = make(tmp_path / "src", {"big.bin": odd_bytes(20_000), "small.bin": b"s"})
    iso = write(src, tmp_path / "m.iso")
    want = isoread.expected(src)
    assert isoread.check(iso) == []
    for tree in TREES:
        assert isoread.read_packport(iso, tree)[0] == want[tree]
    for tree in ("joliet", "iso"):  # pycdlib's Rock Ridge lookup of a multi-extent file hands back its last extent
        assert isoread.read_pycdlib(iso, tree) == want[tree]


def test_a_folder_with_a_thousand_names_spans_many_sectors(tmp_path):
    src = make(tmp_path / "src", {f"{'long-name-' * 5}{i:04d}.txt": b"x" for i in range(600)})
    iso = write(src, tmp_path / "w.iso")
    assert isoread.check(iso) == []
    assert len(isoread.read_pycdlib(iso, "joliet")) == 600


def test_many_folders_get_sorted_path_tables(tmp_path):
    names = [f"{c}{i}" for i in range(12) for c in "zyxwvu"]
    src = make(tmp_path / "src", {f"{n}/{m}/f.txt": b"1" for n in names[:30] for m in ("b", "a")})
    iso = write(src, tmp_path / "p.iso")
    assert isoread.check(iso) == []
    assert isoread.read_packport(iso, "joliet")[0] == isoread.expected(src)["joliet"]


def test_the_image_and_its_headers_are_whole(tmp_path):
    src = make(tmp_path / "src", {"a/b.txt": b"b" * 3000})
    data = write(src, tmp_path / "h.iso").read_bytes()
    assert len(data) % 2048 == 0 and data[:16 * 2048] == bytes(16 * 2048)
    assert [data[k * 2048] for k in (16, 17, 18)] == [1, 2, 255]
    assert all(data[k * 2048 + 1:k * 2048 + 7] == b"CD001\1" for k in (16, 17, 18))
    assert struct.unpack_from("<I", data, 16 * 2048 + 80)[0] == len(data) // 2048


# ---- stopping and failing

def test_cancel_stops_it_and_leaves_no_image(tmp_path):
    src = make(tmp_path / "src", {f"f{i}.bin": odd_bytes(30_000) for i in range(5)})
    token = cancel.Token()
    token.cancel()
    with cancel.using(token), pytest.raises(cancel.Cancelled):
        write(src, tmp_path / "c.iso")
    assert not (tmp_path / "c.iso").exists()


def test_not_enough_room_is_refused_before_writing(tmp_path, monkeypatch):
    src = make(tmp_path / "src", {"f.bin": b"x" * 100_000})
    monkeypatch.setattr(isowrite.shutil, "disk_usage", lambda p: type("U", (), {"free": 10 << 20})())
    with pytest.raises(Refused, match="free on that drive"):
        write(src, tmp_path / "r.iso")
    assert not (tmp_path / "r.iso").exists()


def test_a_file_that_is_shorter_than_it_was_fails_in_words(tmp_path, monkeypatch):
    src = make(tmp_path / "src", {"f.bin": b"x" * 5000})
    real = isowrite._stat

    def grown(node):
        real(node)
        for k in node.kids:
            k.size += 10
    monkeypatch.setattr(isowrite, "_stat", grown)
    with pytest.raises(ConversionError, match="changed while the disc image was being written"):
        write(src, tmp_path / "s.iso")
    assert not (tmp_path / "s.iso").exists()


def test_nothing_is_held_whole(tmp_path, monkeypatch):
    """A file's data goes out in chunks of CHUNK (made 1,000 bytes here), never whole."""
    monkeypatch.setattr(isowrite, "CHUNK", 1000)
    src = make(tmp_path / "src", {"f.bin": odd_bytes(10_000)})
    writes = []
    monkeypatch.setattr(isowrite.cancel, "moved", writes.append)
    iso = write(src, tmp_path / "chunks.iso")
    assert writes.count(1000) == 10 and sum(writes) == iso.stat().st_size
    monkeypatch.undo()
    assert isoread.read_pycdlib(iso, "rr")["f.bin"][2] == isoread.sha_of(src / "f.bin")


# ---- the checker and the readers can fail

def corrupt(path: Path, at: int, data: bytes) -> Path:
    raw = bytearray(path.read_bytes())
    raw[at:at + len(data)] = data
    out = path.with_name("bad" + path.name)
    out.write_bytes(bytes(raw))
    return out


def test_the_checker_catches_damage(tmp_path):
    src = make(tmp_path / "src", {"a.txt": b"1", "b/c.txt": b"2" * 3000})
    iso = write(src, tmp_path / "g.iso")
    data = iso.read_bytes()
    pvd = 16 * 2048
    assert isoread.check(iso) == []
    assert isoread.check(corrupt(iso, pvd + 84, b"\x01")) != []                     # volume size, one endian
    assert isoread.check(corrupt(iso, pvd + 132, struct.pack(">I", 0x55))) != []     # path table size
    l_loc = struct.unpack_from("<I", data, pvd + 140)[0]
    assert isoread.check(corrupt(iso, l_loc * 2048 + 2, b"\x7f")) != []               # L table's extent
    assert isoread.check(corrupt(iso, 18 * 2048, b"\x05")) != []                      # no terminator
    root = struct.unpack_from("<I", data, pvd + 158)[0]
    first = root * 2048 + data[root * 2048] + data[root * 2048 + data[root * 2048]]  # the third record: A.TXT
    assert data[first + 33:first + 40] == b"A.TXT;1"
    assert isoread.check(corrupt(iso, first + 25, b"\x01")) != []                     # a flag bit
    assert isoread.check(corrupt(iso, first + 33, b"Z")) != []                        # the order of the names
    assert isoread.check(corrupt(iso, first + 33, b"a")) != []                        # a lower case name
    assert isoread.check(corrupt(iso, pvd + 80, struct.pack("<I", 3) + struct.pack(">I", 3))) != []  # volume size


# ---- the three controls the brief asks for

def test_control_joliet_names_in_little_endian_fail_the_readback(tmp_path, monkeypatch):
    src = make(tmp_path / "src", {"Report 2026.txt": b"data", "日本.txt": b"jp"})
    want = isoread.expected(src)["joliet"]
    good = write(src, tmp_path / "good.iso")
    assert isoread.read_pycdlib(good, "joliet") == want and isoread.read_packport(good, "joliet")[0] == want
    real = isowrite._Side.ident
    monkeypatch.setattr(isowrite._Side, "ident",
                        lambda self, n: n.joliet.encode("utf-16-le") if self.joliet else real(self, n))
    bad = write(src, tmp_path / "bad.iso")
    assert isoread.read_packport(bad, "joliet")[0] != want
    assert isoread.try_pycdlib(bad, "joliet") != want


def test_control_an_image_without_the_rock_ridge_name_fails_the_readback(tmp_path, monkeypatch):
    src = make(tmp_path / "src", {"Real Name.txt": b"data", "dir/Other Name.bin": b"x"})
    want = isoread.expected(src)["rr"]
    assert isoread.read_pycdlib(write(src, tmp_path / "good.iso"), "rr") == want
    real = isowrite._entries
    monkeypatch.setattr(isowrite, "_entries", lambda node, mode: [e for e in real(node, mode) if e[:2] != b"NM"])
    bad = write(src, tmp_path / "bad.iso")
    assert isoread.read_packport(bad, "rr")[0] != want
    assert isoread.read_packport(bad, "rr")[0] == {"REAL_NAME.TXT": (False, 4, isoread.sha_of(src / "Real Name.txt")),
                                                   "DIR": (True, 0, None),
                                                   "DIR/OTHER_NAME.BIN": (False, 1, isoread.sha_of(src / "dir" / "Other Name.bin"))}
    assert isoread.try_pycdlib(bad, "rr") != want


# ---- pycdlib is not used

def imports_pycdlib(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "pycdlib" for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "pycdlib":
            return True
    return False


def test_nothing_in_latheport_imports_pycdlib():
    """Read from the source, so a path no test runs counts too."""
    root = Path(archives.__file__).parents[1]
    assert [p.name for p in sorted(root.rglob("*.py")) if imports_pycdlib(p.read_text(encoding="utf-8"))] == []


def test_writing_works_with_pycdlib_unimportable(tmp_path, monkeypatch):
    """None in sys.modules makes any `import pycdlib` raise."""
    monkeypatch.setitem(sys.modules, "pycdlib", None)
    with pytest.raises(ImportError):
        import pycdlib  # noqa: F401
    src = make(tmp_path / "src", {"a.txt": b"abc", "d/b.txt": b"def"})
    iso = write(src, tmp_path / "n.iso")
    assert iso.stat().st_size > 16 * 2048 and iso.read_bytes()[16 * 2048 + 1:16 * 2048 + 6] == b"CD001"
    monkeypatch.undo()
    assert isoread.read_pycdlib(iso, "rr")["d/b.txt"][1] == 3


def test_control_putting_the_import_back_is_found():
    root = Path(archives.__file__).parents[1]
    source = (root / "converters" / "isowrite.py").read_text(encoding="utf-8")
    assert not imports_pycdlib(source)
    assert imports_pycdlib("import pycdlib\n" + source)
    assert imports_pycdlib(source + "\ndef f():\n    from pycdlib import PyCdlib\n")
    assert imports_pycdlib("def _write_iso():\n    import pycdlib.utils\n")
