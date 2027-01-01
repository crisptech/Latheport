"""7z (and CB7) are read by packport and py7zr is gone from Latheport.

The archives are made here: Latheport's own writer (several blocks, x86 + LZMA2) and, when py7zr is installed
(it stays a test-time writer), py7zr's other coders. The readers then run with `py7zr` unimportable."""

import ast
import hashlib
import sys
from pathlib import Path

import pytest

from latheport import assurance
from latheport.converters import archives, sevenz
from latheport.errors import ConversionError

SRC = Path(archives.__file__).parents[1]


def tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def make_source(root: Path) -> Path:
    src = root / "src"
    (src / "deep" / "er").mkdir(parents=True)
    (src / "empty dir").mkdir()
    (src / "empty.txt").write_bytes(b"")
    (src / "naïve café ラ.txt").write_text("unicode name")
    (src / "deep" / "er" / "text.txt").write_text("the same line\n" * 5000)
    (src / "deep" / "bin.dat").write_bytes(bytes(range(256)) * 300)
    (src / "x86.bin").write_bytes(bytes([0xE8, 1, 2, 3, 4, 0x90]) * 3000)
    for i in range(30):
        (src / f"small {i:02}.txt").write_text(f"file {i}\n" * (i + 1))
    return src


def items(src: Path):
    return [(src.name, src)] + [(f"{src.name}/{p.relative_to(src).as_posix()}", p) for p in sorted(src.rglob("*"))]


def imports_py7zr(source: str) -> bool:
    """Any import of py7zr (or a part of it) anywhere in the source, at any depth."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "py7zr" for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "py7zr":
            return True
    return False


def extract(arc: Path, dest: Path, fmt: str = "7z") -> list[str]:
    notes: list[str] = []
    archives.extract_to(arc, dest, fmt, notes)
    return notes


# ---- py7zr is not used

def test_nothing_in_latheport_imports_py7zr():
    """Read from the source, so a path no test runs counts too."""
    found = [p.relative_to(SRC).as_posix() for p in sorted(SRC.rglob("*.py"))
             if imports_py7zr(p.read_text(encoding="utf-8"))]
    assert found == []


def test_the_scan_sees_an_import_wherever_it_is():
    """The check above can fail: each way of importing py7zr is found, and other code is not."""
    for code in ("import py7zr", "import py7zr.io", "from py7zr import SevenZipFile", "from py7zr.helpers import x",
                 "def f():\n    import py7zr\n    return py7zr", "try:\n    import py7zr\nexcept ImportError:\n    pass"):
        assert imports_py7zr(code), code
    assert not imports_py7zr("import zipfile\nname = 'py7zr'\n# import py7zr\nfrom packport import open")


def test_7z_and_cb7_go_to_packport():
    assert {"7z", "cb7"} <= archives.PACKPORT_EXTRACT
    assert {"7z", "cb7"} <= assurance.PACKPORT_ARCHIVES


def test_a_7z_unpacks_and_is_listed_with_py7zr_unimportable(tmp_path, monkeypatch):
    src = make_source(tmp_path)
    arc = tmp_path / "ours.7z"
    sevenz.write(arc, items(src))
    monkeypatch.setitem(sys.modules, "py7zr", None)  # any `import py7zr` now raises ImportError
    with pytest.raises(ImportError):
        import py7zr  # noqa: F401
    notes = extract(arc, tmp_path / "out")
    assert notes == []
    assert tree(tmp_path / "out" / "src") == tree(src)
    assert (tmp_path / "out" / "src" / "empty dir").is_dir()
    cb7 = tmp_path / "pages.cb7"
    cb7.write_bytes(arc.read_bytes())
    extract(cb7, tmp_path / "out7", "cb7")
    assert tree(tmp_path / "out7" / "src") == tree(src)
    listed = assurance._archive(arc, "7z")
    assert listed["files"] == len(tree(src))


def test_many_blocks_unpack_the_same(tmp_path, monkeypatch):
    src = make_source(tmp_path)
    monkeypatch.setattr(sevenz, "BLOCK_MIN", 4096)
    monkeypatch.setattr(sevenz, "BLOCK_MAX", 4096)
    arc = tmp_path / "blocks.7z"
    sevenz.write(arc, items(src))
    monkeypatch.setitem(sys.modules, "py7zr", None)
    extract(arc, tmp_path / "out")
    assert tree(tmp_path / "out" / "src") == tree(src)


@pytest.mark.parametrize("coder", ["lzma", "lzma2", "bcj", "delta", "bzip2", "deflate", "ppmd", "copy"])
def test_every_coder_unpacks_to_the_same_bytes(tmp_path, monkeypatch, coder):
    py7zr = pytest.importorskip("py7zr")
    filters = {"lzma": [{"id": py7zr.FILTER_LZMA}], "lzma2": [{"id": py7zr.FILTER_LZMA2}],
               "bcj": [{"id": py7zr.FILTER_X86}, {"id": py7zr.FILTER_LZMA2}],
               "delta": [{"id": py7zr.FILTER_DELTA, "dist": 4}, {"id": py7zr.FILTER_LZMA2}],
               "bzip2": [{"id": py7zr.FILTER_BZIP2}], "deflate": [{"id": py7zr.FILTER_DEFLATE}],
               "ppmd": [{"id": py7zr.FILTER_PPMD, "order": 6, "mem": 24}], "copy": [{"id": py7zr.FILTER_COPY}]}[coder]
    src = make_source(tmp_path)
    arc = tmp_path / f"{coder}.7z"
    with py7zr.SevenZipFile(arc, "w", filters=filters) as z:
        z.writeall(src, "src")
    monkeypatch.setitem(sys.modules, "py7zr", None)
    extract(arc, tmp_path / "out")
    assert tree(tmp_path / "out" / "src") == tree(src)
    assert (tmp_path / "out" / "src" / "empty dir").is_dir()


def test_a_password_protected_7z_is_refused_in_words(tmp_path, monkeypatch):
    py7zr = pytest.importorskip("py7zr")
    src = make_source(tmp_path)
    for name, header in (("data.7z", False), ("header.7z", True)):
        with py7zr.SevenZipFile(tmp_path / name, "w", password="secret", header_encryption=header) as z:
            z.writeall(src, "src")
    monkeypatch.setitem(sys.modules, "py7zr", None)
    for name in ("data.7z", "header.7z"):
        with pytest.raises(archives.Refused, match="password-protected"):
            extract(tmp_path / name, tmp_path / ("out_" + name))


@pytest.mark.parametrize("damage", ["cut", "header", "data"])
def test_a_damaged_7z_is_refused_in_words(tmp_path, monkeypatch, damage):
    src = make_source(tmp_path)
    arc = tmp_path / "bad.7z"
    sevenz.write(arc, items(src))
    data = bytearray(arc.read_bytes())
    if damage == "cut":
        data = data[: len(data) // 2]
    elif damage == "header":
        data[-10] ^= 0xFF
    else:
        data[200] ^= 0xFF
    arc.write_bytes(bytes(data))
    monkeypatch.setitem(sys.modules, "py7zr", None)
    with pytest.raises(ConversionError, match="Couldn't extract"):
        extract(arc, tmp_path / "out")


def test_names_that_py7zr_refused_now_unpack_safely(tmp_path, monkeypatch):
    """A ':' becomes "_" as in zip and tar; a name that climbs out of the folder is left out and counted."""
    from .test_archive_safety import _7z
    pytest.importorskip("py7zr")
    arc = _7z(tmp_path / "evil.7z", {"xx/up.txt": b"no", "d/qqx.txt": b"qx", "ok.txt": b"ok"},
              {"xx/up.txt": "../up.txt", "d/qqx.txt": "d/q:x.txt"})
    monkeypatch.setitem(sys.modules, "py7zr", None)
    notes = extract(arc, tmp_path / "out")
    assert sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file()) == [
        "d/q_x.txt", "ok.txt"]
    assert not (tmp_path / "up.txt").exists()
    assert notes[0].startswith("1 entry skipped")


# ---- the checks above can fail

def test_without_packport_for_7z_the_unpack_check_fails(tmp_path, monkeypatch):
    """Control: 7z taken off the packport route leaves nothing that can read it."""
    src = make_source(tmp_path)
    arc = tmp_path / "ours.7z"
    sevenz.write(arc, items(src))
    monkeypatch.setattr(archives, "PACKPORT_EXTRACT", archives.PACKPORT_EXTRACT - {"7z"})
    with pytest.raises((AssertionError, ConversionError)):
        extract(arc, tmp_path / "out")
        assert tree(tmp_path / "out" / "src") == tree(src)
