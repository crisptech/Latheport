"""Space's kinds: one dict lookup per name, from what formats.py and signatures.py already know."""

import time

import pytest

from latheport import formats
from latheport.space import kinds
from latheport.space.kinds import KINDS, kind_of

NAMES = {
    # video
    "holiday.mp4": "video", "film.MKV": "video", "clip.webm": "video", "old.avi": "video", "dvd.vob": "video",
    "phone.mov": "video", "stream.ts": "video", "cam.3gp": "video", "tv.wtv": "video",
    # pictures
    "photo.jpg": "pictures", "Photo.JPEG": "pictures", "shot.png": "pictures", "raw.cr2": "pictures",
    "iphone.heic": "pictures", "logo.svg": "pictures", "anim.gif": "pictures", "scan.tiff": "pictures",
    "layers.psd": "pictures", "icon.ico": "pictures", "scan.dcm": "pictures",
    # sound
    "song.mp3": "sound", "take.WAV": "sound", "album.flac": "sound", "voice.m4a": "sound", "tune.ogg": "sound",
    "midi.mid": "sound", "book.m4b": "sound",
    # documents
    "report.pdf": "documents", "letter.docx": "documents", "sheet.xlsx": "documents", "talk.pptx": "documents",
    "notes.txt": "documents", "app.log": "documents", "data.csv": "documents", "page.html": "documents",
    "readme.md": "documents", "book.epub": "documents", "mail.eml": "documents", "main.py": "documents",
    "subs.srt": "documents", "types.d.ts": "documents", "conf.json": "documents",
    # archives
    "backup.zip": "archives", "pack.7z": "archives", "src.tar": "archives", "src.tar.gz": "archives",
    "SRC.TAR.XZ": "archives", "disc.iso": "archives", "vm.vhdx": "archives", "old.rar": "archives",
    "comic.cbz": "archives", "log.gz": "archives", "mac.dmg": "archives",
    # programs
    "setup.exe": "programs", "install.MSI": "programs", "run.bat": "programs", "tool.ps1": "programs",
    "app.apk": "programs", "lib.jar": "programs", "pkg.whl": "programs", "win.msix": "programs",
    # system
    "kernel32.dll": "system", "ntfs.sys": "system", "font.ttf": "system", "icons.OTF": "system",
    "crash.dmp": "system", "events.evtx": "system", "short.lnk": "system", "driver.inf": "system",
    # other
    "store.sqlite": "other", "model.stl": "other", "part.step": "other", "movie.mp4.part": "other",
    "file.crdownload": "other", "LICENSE": "other", "data.zzz": "other", ".gitignore": "other", "a.": "other",
    "cache.tmp": "other", "game.dat": "other", "": "other",
}


def test_every_kind_is_reachable():
    assert set(NAMES.values()) == set(KINDS)
    assert len(KINDS) == 8


@pytest.mark.parametrize(("name", "kind"), sorted(NAMES.items()))
def test_a_name_gets_its_kind(name, kind):
    assert kind_of(name) == kind


def test_the_table_has_at_least_sixty_names():
    assert len(NAMES) >= 60


def test_case_does_not_matter():
    for name in ("a.png", "a.mp3", "a.exe", "a.zip", "a.pdf", "a.dll"):
        assert kind_of(name) == kind_of(name.upper()) == kind_of(name.title())
    assert kind_of("IMG_0001.JpG") == "pictures"


def test_double_extensions():
    assert kind_of("x.tar.gz") == "archives"
    assert kind_of("x.tar.zst") == "archives"
    assert kind_of("index.d.ts") == "documents"  # TypeScript declarations, not MPEG-TS
    assert kind_of("clip.ts") == "video"
    assert kind_of("x.tar.zst.part") == "other"


def test_the_last_extension_decides_otherwise():
    assert kind_of("picture.png.exe") == "programs"
    assert kind_of("movie.mp4.zip") == "archives"
    assert kind_of("a.b.c.mp3") == "sound"


def test_no_extension_and_a_png_head_gives_pictures():
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
    assert kind_of("IMG_0001", png) == "pictures"
    assert kind_of("IMG_0001") == "other"
    assert kind_of("weird.zzz", png) == "pictures"  # an unknown extension counts as none


def test_a_head_is_not_used_when_the_name_says_something():
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
    assert kind_of("setup.exe", png) == "programs"
    assert kind_of("song.mp3", png) == "sound"


def test_heads_of_other_kinds_and_junk():
    assert kind_of("a", b"%PDF-1.7\n" + b"\x00" * 20) == "documents"
    assert kind_of("a", b"PK\x03\x04" + b"\x00" * 60) in KINDS
    assert kind_of("a", b"\x00" * 64) == "other"
    assert kind_of("a", b"") == "other"
    assert kind_of("a", None) == "other"
    assert kind_of("a", b"\xff") == "other"


def test_the_table_comes_from_formats():
    for ext in formats.FORMATS:
        if "." in ext:
            continue
        assert kinds._TABLE[ext] in KINDS, ext
    assert kinds._TABLE["jpe"] == "pictures"  # formats.ALIASES
    assert kinds._TABLE["mpeg"] == "video"


def test_a_million_names_take_a_moment():
    names = [f"folder{i}.{ext}" for i, ext in enumerate(("mp4", "PNG", "dll", "tar.gz", "zzz", "d.ts", "txt", "Mp3"))]
    names = (names * 125_000)[:1_000_000]
    start = time.perf_counter()
    for name in names:
        kind_of(name)
    taken = time.perf_counter() - start
    print(f"1,000,000 names: {taken:.2f} s")
    assert taken < 6.0
