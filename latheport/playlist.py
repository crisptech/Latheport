"""The player's list of files and web addresses: what a folder holds, in the order Explorer shows it; M3U and M3U8
playlists read and written (their http, https and udp entries played); the lists radio stations hand out (PLS, ASX,
XSPF: read by reelport, their entries' titles kept, the addresses of one list tried in turn); IPTV lists (an M3U whose
entries carry group-title or tvg- attributes: read by reelport, each channel keeping its group, name, number and logo
address, the channels of a group together); next and previous.

No Qt here (quickplay uses it before Qt is loaded, for a playlist opened with Latheport)."""

from __future__ import annotations

import ctypes
import functools
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import discs, quickplay

LISTS = {"m3u", "m3u8"}
RADIO_LISTS = {"pls", "asx", "wax", "wvx", "xspf"}  # read by reelport (rp_read_list); never written
MAX_FILES = 100_000  # a folder or playlist gives at most this many files (reelport's MAX_ENTRIES: twice the 50,000
                     # channels of the largest IPTV lists)
MAX_DEPTH = 8        # folders inside folders, and playlists inside playlists, this deep at most
HIDDEN = 0x2 | 0x4   # FILE_ATTRIBUTE_HIDDEN | SYSTEM: Explorer doesn't show these

_logical = None
if sys.platform == "win32":
    try:
        _logical = ctypes.windll.shlwapi.StrCmpLogicalW
        _logical.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        _logical.restype = ctypes.c_int
    except (AttributeError, OSError):
        _logical = None


class Address(str):
    """A web address (http:// or https://) where the player keeps a file's Path: str() is the address as given; its
    name, stem and suffix are those of its last part (no query, %XX decoded), so the title, the playlist and the
    menus show that; exists() and is_file() say True (whether it can be read is reelport's to say, when it opens);
    parent is the home folder (where dialogs that start beside a file start). An address from a station's list has
    the list's `title` for it (shown in the playlist) and the list it came from (`group`): when it doesn't answer,
    the next address of the same list is tried. A channel from an IPTV list has its group there (`category`, the
    playlist's heading for it), its tvg-name, tvg-id, tvg-chno and logo address (`logo`: kept as text, never fetched)
    and the list (`source`: what Recent keeps); it has no `group`, so a channel that doesn't answer says so and the
    next one isn't started. A udp:// address is one too (reelport listens on the address it names), and a camera's
    rtsp:// address."""

    title = ""
    group = ""
    category = ""
    tvg_name = ""
    tvg_id = ""
    chno = ""
    logo = ""
    source = ""

    @property
    def label(self) -> str:
        """What the playlist shows: the list's title for it, else its tvg-name, else its name."""
        return self.title or self.tvg_name or self.name

    @property
    def name(self) -> str:
        u = urlparse(str(self))
        last = unquote(u.path.rstrip("/").rsplit("/", 1)[-1]) if u.path.strip("/") else ""
        return last or u.hostname or str(self)

    @property
    def stem(self) -> str:
        n = self.name
        return n.rsplit(".", 1)[0] if "." in n.strip(".") else n

    @property
    def suffix(self) -> str:
        n = self.name
        return "." + n.rsplit(".", 1)[1] if "." in n.strip(".") else ""

    @property
    def parent(self) -> Path:
        return Path.home()

    def exists(self) -> bool:
        return True

    def is_file(self) -> bool:
        return True


def item(p) -> Path | Address | discs.Disc:
    """A playlist entry: an Address for a web address, a Disc for a disc's path (by its shape: discs.looks_like),
    else a Path."""
    if isinstance(p, (Address, discs.Disc)):
        return p
    if quickplay.is_url(p):
        return Address(str(p).strip())
    if discs.looks_like(p):
        return discs.Disc(str(p))
    return Path(p)


def _natural(name: str) -> list:
    """A stand-in for StrCmpLogicalW off Windows: digits as numbers, the rest without case."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold()) for part in re.split(r"(\d+)", name) if part]


def explorer_order(names: list[str]) -> list[str]:
    """Names sorted as Explorer sorts them by name (StrCmpLogicalW: "2" before "10", no case)."""
    if _logical is not None:
        return sorted(names, key=functools.cmp_to_key(_logical))
    return sorted(names, key=_natural)


def is_list(path: str | Path) -> bool:
    """A playlist of files to play in turn (.m3u, .m3u8, and a station's .pls, .asx, .wax, .wvx, .xspf); an HLS
    playlist (one stream) is not one."""
    ext = os.path.splitext(str(path))[1].lower().lstrip(".")
    return ext in RADIO_LISTS or (ext in LISTS and not quickplay.is_hls(path))


def is_radio_list(path: str | Path) -> bool:
    """A station's list (PLS, ASX, XSPF) by its name; also an address whose name ends so."""
    return str(path).split("?", 1)[0].split("#", 1)[0].lower().rsplit(".", 1)[-1] in RADIO_LISTS


IPTV_KEYS = ("group", "tvg_id", "tvg_name", "chno", "logo")


def read_list(path: str | Path, got: dict | None = None) -> tuple[list[Path | Address], int, str]:
    """(the files and addresses, how many entries were left out, why none, when none) of a list reelport reads: PLS,
    ASX, XSPF or M3U, a file or an address (its XML safely: no DTD, no entities), lists inside it in their place
    (8 deep at most). A station's list: each address keeps the list's title for it and the list it came from (its
    `group`), so that the next one is tried when one doesn't answer. An IPTV list (entries with a group or tvg-
    attributes): each channel keeps its group (`category`) and tvg data, and the list (`source`); the channels of a
    group come together, the groups in the order the list first names them. Files that don't
    exist or aren't played are left out. `got`: what reelport read of it, when it was read already."""
    if got is None:
        import reelport
        try:
            got = reelport.read_list(str(path))
        except reelport.ReelportError as exc:
            return [], 0, exc.message
        except (OSError, AttributeError) as exc:  # no reelport, or one without lists
            return [], 0, str(exc)
    entries = got.get("entries") or []
    iptv = bool(got.get("attributes")) or any(any(e.get(k) for k in IPTV_KEYS) for e in entries)
    out: list[Path | Address] = []
    skipped = int(got.get("skipped") or 0)
    for e in entries:
        url = str(e.get("url") or "")
        if quickplay.is_url(url):
            a = Address(url.strip())
            a.title = str(e.get("title") or "").strip()
            if iptv:
                a.category = str(e.get("group") or "")
                a.tvg_name = str(e.get("tvg_name") or "")
                a.tvg_id = str(e.get("tvg_id") or "")
                a.chno = str(e.get("chno") or "")
                a.logo = str(e.get("logo") or "")
                a.source = str(path)
            else:
                a.group = str(path)
            out.append(a)
        elif url and quickplay.playable(url) and Path(url).is_file():
            out.append(Path(url))
        else:
            skipped += 1
        if len(out) >= MAX_FILES:
            break
    if iptv:
        out = grouped(out)
    return out, skipped, "" if out else "the list holds nothing Latheport plays"


def grouped(items: list[Path | Address]) -> list[Path | Address]:
    """The channels of each group together (in the list's order), the groups in the order the list first names them
    (the channels with no group as one more, where the first of them is): the list's first channel stays first."""
    order: dict[str, list[Path | Address]] = {}
    for it in items:
        order.setdefault(getattr(it, "category", ""), []).append(it)
    return [it for group in order.values() for it in group]


def is_iptv_text(text: str) -> bool:
    """Whether an M3U's text is an IPTV list: an #EXTINF with a group-title or tvg- attribute, or an #EXTGRP (read by
    reelport, groups kept, udp:// channels played)."""
    return bool(re.search(r"(?im)^\s*(#EXTINF:[^\r\n]*\b(group-title|tvg-[a-z]+)\s*=|#EXTGRP:)", text))


def folder(path: str | Path, depth: int = 0) -> list[Path]:
    """The video and music files in a folder as Explorer lists it: its folders first, each opened in place, then
    its files, both by name in Explorer's order. Hidden and system files are left out, as Explorer leaves them."""
    path = Path(path)
    files: list[str] = []
    dirs: list[str] = []
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    attrs = getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0)
                    if attrs & HIDDEN:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        dirs.append(e.name)
                    elif e.is_file() and quickplay.playable(e.path):
                        files.append(e.name)
                except OSError:
                    continue
    except OSError:
        return []
    out: list[Path] = []
    if depth < MAX_DEPTH:
        for d in explorer_order(dirs):
            out += folder(path / d, depth + 1)
            if len(out) >= MAX_FILES:
                return out[:MAX_FILES]
    out += [path / f for f in explorer_order(files)]
    return out[:MAX_FILES]


def _decode(data: bytes, utf8: bool) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):  # UTF-16 with its byte order mark (Notepad's "Unicode")
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        if utf8:
            return data.decode("utf-8", "replace")
        return data.decode("mbcs" if sys.platform == "win32" else "latin-1", "replace")


def read_m3u(path: str | Path, depth: int = 0) -> tuple[list[Path | Address], int]:
    """(the files and web addresses, how many entries were left out) of an M3U or M3U8 playlist. Relative entries
    are read from the playlist's folder; file:// addresses become paths; http, https and rtsp addresses are played
    as they are (reelport reads them); other kinds of address (udp:// outside an IPTV list, mms, ...), missing files
    and files the player doesn't play are left out (counted). A playlist inside it is opened in place. An IPTV list (see
    is_iptv_text) is read by reelport, its groups kept."""
    path = Path(path)
    try:
        data = path.read_bytes()[:16 << 20]
    except OSError:
        return [], 0
    text = _decode(data, path.suffix.lower() == ".m3u8")
    if is_iptv_text(text):
        items, n, _ = read_list(path)  # an IPTV list: reelport keeps its groups, names, numbers and logos
        if items:
            return items[:MAX_FILES], n
    out: list[Path | Address] = []
    skipped = 0
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]+://", s):
            u = urlparse(s)
            if quickplay.is_url(s) and u.scheme.lower() != "udp":
                out.append(Address(s))  # a web or camera address: played as it is (udp://: in IPTV lists, read above)
                if len(out) >= MAX_FILES:
                    break
                continue
            if u.scheme.lower() != "file":
                skipped += 1  # other addresses (mms, ...): not played
                continue
            s = unquote(u.path)
            if u.netloc:
                s = f"//{u.netloc}{s}"  # file://server/share/...
            elif re.match(r"^/[a-zA-Z]:", s):
                s = s[1:]
        p = Path(s)
        if not p.is_absolute():
            p = path.parent / p
        p = Path(os.path.normpath(p))
        if is_radio_list(p) and depth < MAX_DEPTH:
            more, n, _ = read_list(p)
            out += more
            skipped += n
        elif is_list(p) and depth < MAX_DEPTH:
            more, n = read_m3u(p, depth + 1)
            out += more
            skipped += n
        elif quickplay.playable(str(p)) and p.is_file():
            out.append(p)
        else:
            skipped += 1
        if len(out) >= MAX_FILES:
            break
    return out[:MAX_FILES], skipped


def write_m3u(path: str | Path, items: list[Path | Address], titles: dict[Path, str] | None = None) -> None:
    """Writes an extended M3U: .m3u8 in UTF-8; .m3u in the system's code page when every name fits it, else
    UTF-8 too. Files in or under the playlist's folder are written relative to it (the folder can move), the rest
    in full; web addresses as they are."""
    path = Path(path)
    base = path.parent.resolve()
    lines = ["#EXTM3U"]
    for entry in items:
        entry = item(entry)
        title = (titles or {}).get(entry) or entry.stem
        lines.append(f"#EXTINF:-1,{title}")
        if isinstance(entry, Address):
            lines[-1] = f"#EXTINF:-1,{entry.title or title}"
            lines.append(str(entry))
            continue
        try:
            rel = entry.resolve().relative_to(base)
            lines.append(str(rel))
        except ValueError:
            lines.append(str(entry))
    text = "\r\n".join(lines) + "\r\n"
    data = None
    if path.suffix.lower() == ".m3u" and sys.platform == "win32":
        try:
            data = text.encode("mbcs", "strict")
        except UnicodeEncodeError:
            data = None
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data if data is not None else text.encode("utf-8"))
    os.replace(tmp, path)


def expand(paths: list[str | Path]) -> tuple[list[Path | Address], int]:
    """(the files and addresses to play, how many were left out) from what was opened or dropped: files and web
    addresses as given, folders as Explorer lists them, playlists opened in place (a station's list too, a file or
    an address ending in .pls, .asx, .wax, .wvx or .xspf; any other web address is played as it is, even one whose
    name ends in .m3u: reelport says when it is a list, and the player reads it then)."""
    out: list[Path | Address] = []
    skipped = 0
    for p in paths:
        p = item(p)
        if isinstance(p, Address) and is_radio_list(p):
            more, n, _ = read_list(p)
            out += more or [p]  # a list that can't be read: kept, so that opening it says why
            skipped += n
        elif isinstance(p, Address):
            out.append(p)
        elif isinstance(p, discs.Disc) or p.is_dir():
            # a disc (its folder, VIDEO_TS or BDMV, an image, a drive) is one entry; any other folder its files
            d = discs.item(p)
            if d is not None:
                out.append(d)
            elif not isinstance(p, discs.Disc):
                out += folder(p)
            else:
                skipped += 1
        elif is_radio_list(p):
            more, n, _ = read_list(p)
            out += more
            skipped += n
        elif is_list(p):
            more, n = read_m3u(p)
            out += more
            skipped += n
        elif quickplay.playable(str(p)):
            out.append(p)
        else:
            skipped += 1
        if len(out) >= MAX_FILES:
            break
    return out[:MAX_FILES], skipped


class Playlist:
    """The files and addresses, and which one plays."""

    def __init__(self, items: list[Path | Address] | None = None, index: int = 0):
        self.items: list[Path | Address] = [item(p) for p in items or []]
        self.index = index if self.items else -1

    def __len__(self) -> int:
        return len(self.items)

    @property
    def current(self) -> Path | Address | None:
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def add(self, items: list[Path | Address]) -> int:
        """Adds to the end; the first file added becomes the current one when there was none. Returns the index of
        the first one added (-1 when nothing was)."""
        if not items:
            return -1
        first = len(self.items)
        self.items += [item(p) for p in items]
        if self.index < 0:
            self.index = first
        return first

    def splice(self, i: int, items: list[Path | Address]) -> None:
        """Puts `items` where entry `i` is (a list address read: its entries take its place); `i` becomes the first
        of them."""
        if not 0 <= i < len(self.items) or not items:
            return
        self.items[i:i + 1] = [item(p) for p in items]
        if self.index > i:
            self.index += len(items) - 1
        self.items = self.items[:MAX_FILES]

    def next_mirror(self) -> int | None:
        """The next entry from the same station's list as the current one (tried when the current doesn't answer)."""
        cur, i = self.current, self.next_index()
        group = getattr(cur, "group", "")
        if not group or i is None or getattr(self.items[i], "group", "") != group:
            return None
        return i

    def replace(self, items: list[Path | Address], index: int = 0) -> None:
        self.items = [item(p) for p in items]
        self.index = index if self.items else -1

    def next_index(self) -> int | None:
        return self.index + 1 if self.index + 1 < len(self.items) else None

    def prev_index(self) -> int | None:
        return self.index - 1 if self.index > 0 else None

    def remove(self, i: int) -> None:
        if not 0 <= i < len(self.items):
            return
        del self.items[i]
        if i < self.index or self.index >= len(self.items):
            self.index -= 1
        if not self.items:
            self.index = -1
