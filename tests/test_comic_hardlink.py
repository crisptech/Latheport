"""Turning a folder into a comic hard-links pages into the work folder when the drive allows,
falling back to copying when os.link raises OSError. Source pages keep their bytes and mtimes,
and CBT archives store regular files rather than link entries."""

from __future__ import annotations

import io
import os
import stat
import tarfile
import zipfile
from pathlib import Path

from PIL import Image

import latheport.converters.comics as comics_mod
from latheport import Report, pipeline


def _make_pages(folder: Path, count: int = 3) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    pages = []
    for i in range(1, count + 1):
        buf = io.BytesIO()
        Image.new("RGB", (20 + i, 30), (i * 40, 100, 150)).save(buf, "PNG")
        p = folder / f"{i:03d}.png"
        p.write_bytes(buf.getvalue())
        pages.append(p)
    return pages


def _cbz_entries(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path, "r") as zf:
        return {name: zf.read(name) for name in sorted(zf.namelist())}


def test_folder_to_cbz_hardlinks_and_falls_back_to_copy(tmp_path, monkeypatch):
    src = tmp_path / "pages"
    pages = _make_pages(src, 3)
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in pages]

    seen_nlinks: list[int] = []
    real_compress = comics_mod.compress

    def inspect_compress(work: Path, dst: Path, dst_fmt: str) -> None:
        for p in sorted(work.rglob("*.png")):
            seen_nlinks.append(os.stat(p).st_nlink)
        real_compress(work, dst, dst_fmt)

    monkeypatch.setattr(comics_mod, "compress", inspect_compress)
    cbz_linked = pipeline.convert(src, "cbz", out_dir=tmp_path / "out_link", report=Report())
    assert seen_nlinks == [2, 2, 2]
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in pages] == before

    # Copy fallback when os.link fails (e.g. cross-drive or exFAT)
    seen_nlinks.clear()

    def fail_link(src_path, dst_path):
        raise OSError("cross-device link")

    monkeypatch.setattr(os, "link", fail_link)
    cbz_copied = pipeline.convert(src, "cbz", out_dir=tmp_path / "out_copy", report=Report())
    assert seen_nlinks == [1, 1, 1]
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in pages] == before
    assert _cbz_entries(cbz_linked) == _cbz_entries(cbz_copied)


def test_folder_to_cbt_stores_regular_files(tmp_path):
    src = tmp_path / "pages"
    _make_pages(src, 3)
    cbt = pipeline.convert(src, "cbt", out_dir=tmp_path / "out_cbt", report=Report())
    with tarfile.open(cbt, "r") as tf:
        members = tf.getmembers()
        assert len(members) == 3
        assert all(m.isfile() and not m.islnk() and not m.issym() for m in members)


def test_folder_to_cbt_copies_prelinked_source_pages_as_regular_files(tmp_path):
    src = tmp_path / "pages"
    src.mkdir(parents=True)
    buf = io.BytesIO()
    Image.new("RGB", (40, 60), (200, 10, 10)).save(buf, "PNG")
    data = buf.getvalue()
    (src / "001.png").write_bytes(data)
    os.link(src / "001.png", src / "002.png")
    (src / "003.png").write_bytes(data)

    cbt = pipeline.convert(src, "cbt", out_dir=tmp_path / "out_cbt_prelinked", report=Report())
    with tarfile.open(cbt, "r") as tf:
        members = tf.getmembers()
        assert len(members) == 3
        assert all(m.isfile() and not m.islnk() and not m.issym() for m in members)
        assert [m.size for m in members] == [len(data)] * 3


def test_folder_to_cbz_copies_readonly_source_page(tmp_path, monkeypatch):
    src = tmp_path / "pages"
    pages = _make_pages(src, 1)
    page = pages[0]
    os.chmod(page, stat.S_IREAD)
    seen_nlinks: list[int] = []
    real_compress = comics_mod.compress

    def inspect_compress(work: Path, dst: Path, dst_fmt: str) -> None:
        for p in sorted(work.rglob("*.png")):
            seen_nlinks.append(os.stat(p).st_nlink)
        real_compress(work, dst, dst_fmt)

    monkeypatch.setattr(comics_mod, "compress", inspect_compress)
    try:
        pipeline.convert(src, "cbz", out_dir=tmp_path / "out_readonly", report=Report())
        assert seen_nlinks == [1]
        assert not (os.stat(page).st_mode & stat.S_IWRITE)
    finally:
        os.chmod(page, stat.S_IREAD | stat.S_IWRITE)
