"""DVDs and Blu-rays for the player: which paths are discs, the path reelport opens for one, and the entry the
playlist keeps for it.

A disc is a folder holding VIDEO_TS or BDMV (or that folder itself, or its VIDEO_TS.IFO or index.bdmv), an .iso image,
an optical drive's letter (D:\\ is read as the drive itself, \\\\.\\D:), or a volume's device path
(\\\\?\\Volume{...}). reelport reads all of them through the same disc reader; a title or playlist is named by the
disc's path, "|title=N" or "|playlist=N" (reelport.title_path, reelport.playlist_path), which reelport plays wherever a
path is taken. The path kept for a disc folder is its VIDEO_TS or BDMV folder, so a disc can be told by its text alone
(looks_like) without looking at the disk. A plain folder that isn't a disc stays a folder of files.

No Qt and no regular expressions here: quickplay uses it before anything heavy is loaded."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

TITLE, PLAYLIST = "|title=", "|playlist="
FOLDERS = {"video_ts": "dvd", "bdmv": "bluray"}
FILES = {"video_ts.ifo": "dvd", "index.bdmv": "bluray", "index.bdm": "bluray"}
IMAGE = ".iso"
DRIVE_CDROM = 5  # GetDriveTypeW: an optical drive (a mounted image is one too)

# What the main window says when a disc is given to it to convert (converting discs is not something it does).
NOT_CONVERTED = "Latheport plays DVDs and Blu-rays in its player, but doesn't convert them."


def split(text) -> tuple[str, str, int]:
    """(the disc's path, "title" or "playlist" or "", the number) of a disc path."""
    s = str(text)
    for mark, kind in ((TITLE, "title"), (PLAYLIST, "playlist")):
        i = s.rfind(mark)
        if i > 0:
            n = s[i + len(mark):]
            if n.isdigit():
                return s[:i], kind, int(n)
    return s, "", 0


def _device(base: str) -> str:
    """A device path's drive letter or "?" for a volume (\\\\.\\D:, \\\\?\\Volume{GUID}, a trailing backslash
    allowed); "" when base isn't one."""
    b = base.removesuffix("\\")
    if len(b) == 6 and b[:4] in ("\\\\.\\", "\\\\?\\") and b[4].isalpha() and b[5] == ":":
        return b[4].upper()
    if b[:4] == "\\\\?\\" and b[4:11].lower() == "volume{" and b.endswith("}") and "\\" not in b[4:]:
        return "?"
    return ""


def _drive_letter(base: str) -> str:
    """The letter of a drive's root (D:, D:\\ or D:/), else ""."""
    if len(base) in (2, 3) and base[0].isalpha() and base[1] == ":" and base[2:] in ("", "\\", "/"):
        return base[0].upper()
    return ""


def drive_type(root: str) -> int:
    """GetDriveTypeW of a root (D:\\ or \\\\?\\Volume{...}\\); 0 when unknown."""
    if sys.platform != "win32":
        return 0
    try:
        f = ctypes.windll.kernel32.GetDriveTypeW
        f.argtypes = [ctypes.c_wchar_p]
        f.restype = ctypes.c_uint
        return int(f(root))
    except (AttributeError, OSError):
        return 0


def looks_like(text) -> bool:
    """Whether `text` names a disc by its shape alone: a title or playlist path, a VIDEO_TS or BDMV folder, a
    VIDEO_TS.IFO or index.bdmv, an .iso, a drive or volume device path. Nothing on the disk is looked at."""
    if not isinstance(text, (str, os.PathLike)):
        return False
    base, kind, _ = split(text)
    if kind or _device(base):
        return True
    name = os.path.basename(base.rstrip("\\/")).lower()
    return name in FOLDERS or name in FILES or name.endswith(IMAGE)


def _layout(folder: str) -> str:
    """"dvd" or "bluray" for a VIDEO_TS or BDMV folder that holds its disc's first file, else ""."""
    name = os.path.basename(folder.rstrip("\\/")).lower()
    if name == "video_ts" and os.path.isfile(os.path.join(folder, "VIDEO_TS.IFO")):
        return "dvd"
    if name == "bdmv" and any(os.path.isfile(os.path.join(folder, f)) for f in ("index.bdmv", "INDEX.BDM")):
        return "bluray"
    return ""


def canonical(path) -> str | None:
    """The path reelport opens for the disc `path` names (its title or playlist kept), or None when it names none:
    a disc folder becomes its VIDEO_TS or BDMV folder, an optical drive's letter the drive (\\\\.\\D:), a volume path
    loses its trailing backslash; an .iso, a VIDEO_TS.IFO or index.bdmv stays as it is."""
    s = str(path).strip().strip('"')
    if not s:
        return None
    base, kind, n = split(s)
    tail = f"|{kind}={n}" if kind else ""
    letter = _device(base)
    if letter:
        return base.rstrip("\\") + tail
    letter = _drive_letter(base)
    if letter:
        if drive_type(f"{letter}:\\") == DRIVE_CDROM:
            return f"\\\\.\\{letter}:" + tail
        base = f"{letter}:\\"  # a drive holding a disc's folders (a USB stick): looked into below
    p = os.path.abspath(base)
    if os.path.isfile(p):
        low = os.path.basename(p).lower()
        return p + tail if low.endswith(IMAGE) or low in FILES else None
    if not os.path.isdir(p):
        return None
    if _layout(p):
        return p.rstrip("\\/") + tail
    for sub in ("VIDEO_TS", "BDMV"):
        q = os.path.join(p, sub)
        if os.path.isdir(q) and _layout(q):
            return q + tail
    return None


def source(text) -> str:
    """What reelport is given for a disc path: the disc's own folder (the one holding VIDEO_TS or BDMV, where the
    disc's other folders are too) for a VIDEO_TS or BDMV folder, a VIDEO_TS.IFO or an index.bdmv; anything else as
    it is. The title or playlist goes with it."""
    s = str(text)
    base, kind, n = split(s)
    if _device(base):
        return s
    b = base.rstrip("\\/")
    if os.path.basename(b).lower() in FILES:
        b = os.path.dirname(b)
    if os.path.basename(b).lower() in FOLDERS:
        b = os.path.dirname(b)
    if len(b) == 2 and b[1] == ":":
        b += "\\"
    return b + (f"|{kind}={n}" if kind else "")


def is_disc(path) -> bool:
    """Whether `path` names a disc (canonical finds one)."""
    return canonical(path) is not None


def disc_name(text) -> str:
    """What a disc is called: the folder holding its VIDEO_TS or BDMV, the image's name without .iso, "Disc in D:"
    for a drive, "Disc" for a volume."""
    base, _, _ = split(text)
    letter = _device(base)
    if letter:
        return f"Disc in {letter}:" if letter != "?" else "Disc"
    b = base.rstrip("\\/")
    low = os.path.basename(b).lower()
    if low in FILES:
        b = os.path.dirname(b)
        low = os.path.basename(b).lower()
    if low in FOLDERS:
        b = os.path.dirname(b).rstrip("\\/")
    if len(b) == 2 and b[1] == ":":
        return f"Disc in {b[0].upper()}:"
    name = os.path.basename(b)
    return name[: -len(IMAGE)] if name.lower().endswith(IMAGE) else name or "Disc"


class Disc(str):
    """A disc (or one of its titles or playlists) where the player keeps a file's Path: str() is the path reelport
    opens; its name is the disc's (and the title's or playlist's number), `title` the title list's line for it (the
    playlist panel shows that). exists() says whether the disc's folder or image is still there (a drive or a
    volume: True; reelport says when it can't be read); is_file() says True, as an address's does."""

    title = ""

    @property
    def base(self) -> str:
        return split(self)[0]

    @property
    def kind(self) -> str:
        return split(self)[1]

    @property
    def number(self) -> int:
        return split(self)[2]

    @property
    def disc(self) -> str:
        return disc_name(self)

    @property
    def name(self) -> str:
        _, kind, n = split(self)
        return f"{self.disc} (title {n})" if kind == "title" else f"{self.disc} (playlist {n})" if kind else self.disc

    @property
    def label(self) -> str:
        return self.title or self.name

    @property
    def stem(self) -> str:
        return self.disc

    @property
    def suffix(self) -> str:
        return ""

    @property
    def parent(self) -> Path:
        base = self.base
        if _device(base):
            return Path.home()
        b = base.rstrip("\\/")
        if os.path.basename(b).lower() in FILES:
            b = os.path.dirname(b)
        if os.path.basename(b).lower() in FOLDERS:
            b = os.path.dirname(b)
        return Path(b).parent if b else Path.home()

    def exists(self) -> bool:
        base = self.base
        return bool(_device(base)) or os.path.exists(base)

    def is_file(self) -> bool:
        return True

    def is_dir(self) -> bool:
        return False

    def part(self, kind: str, n: int) -> Disc:
        """The same disc's title or playlist `n`."""
        return Disc(f"{self.base}|{kind}={int(n)}")


def item(path) -> Disc | None:
    """The playlist's entry for `path` when it names a disc (looked at on the disk), else None."""
    c = canonical(path)
    return Disc(c) if c else None


def holds_video(path) -> bool:
    """Whether `path` is a DVD or Blu-ray: a disc folder or drive (canonical), or an .iso image whose files hold
    VIDEO_TS or BDMV (read by reelport; an image of anything else, a program's installer, is not one)."""
    c = canonical(path)
    if c is None:
        return False
    base = split(c)[0]
    if not base.lower().endswith(IMAGE):
        return True
    try:
        import reelport
        with reelport.Disc(base) as d:
            names = {f["path"].replace("\\", "/").lower() for f in d.files}
    except Exception:  # noqa: BLE001 - not readable as a disc image (damaged, not ISO 9660 or UDF): not one
        return False
    return any(n.startswith(("video_ts/", "bdmv/")) for n in names)
