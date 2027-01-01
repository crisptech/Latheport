"""A music file's cover picture, for the player: the front cover inside the file (ID3 APIC in MP3 and AAC, the
FLAC PICTURE block, MP4's covr, Ogg's METADATA_BLOCK_PICTURE), else a cover.jpg or folder.jpg beside it.

Reads only the tags, never the sound, and never more than a few megabytes; a damaged tag gives None, not an
error. The picture comes back as the file's own bytes (JPEG or PNG), for QImage.fromData."""

from __future__ import annotations

import base64
import struct
from pathlib import Path

MAX_PICTURE = 32 << 20  # bytes: a bigger "picture" is a damaged length
MAX_TAG = 64 << 20
FRONT = 3  # the picture type for the front cover (ID3 and FLAC use the same numbers)
FOLDER_NAMES = ("cover", "folder", "front", "albumart", "album")


def find(path: str | Path) -> bytes | None:
    """The cover picture for this file, or None."""
    path = Path(path)
    try:
        with open(path, "rb") as f:
            head = f.read(12)
            f.seek(0)
            if head[:3] == b"ID3":
                pic = _id3(f)
                if pic:
                    return pic
            if head[:4] == b"fLaC":
                f.seek(4)
                pic = _flac(f)
            elif head[:3] == b"ID3" and _skip_id3(f) and f.read(4) == b"fLaC":  # FLAC with an ID3 tag in front
                pic = _flac(f)
            elif head[4:8] in (b"ftyp", b"moov", b"free", b"mdat", b"wide", b"skip"):
                pic = _mp4(f)
            elif head[:4] == b"OggS":
                pic = _ogg(f)
            else:
                pic = None
        if pic:
            return pic
    except (OSError, ValueError, struct.error, IndexError):
        pass
    return _beside(path)


def _beside(path: Path) -> bytes | None:
    """cover.jpg, folder.png... in the file's folder (any case)."""
    try:
        for p in sorted(path.parent.iterdir()):
            if (p.stem.lower() in FOLDER_NAMES and p.suffix.lower() in (".jpg", ".jpeg", ".png") and p.is_file()
                    and p.stat().st_size <= MAX_PICTURE):
                return p.read_bytes()
    except OSError:
        pass
    return None


# ---------------------------------------------------------------- ID3v2 (2.2, 2.3, 2.4)

def _syncsafe(b: bytes) -> int:
    return (b[0] & 0x7F) << 21 | (b[1] & 0x7F) << 14 | (b[2] & 0x7F) << 7 | (b[3] & 0x7F)


def _skip_id3(f) -> bool:
    """Moves past an ID3v2 tag at the start (FLAC files sometimes have one in front)."""
    f.seek(0)
    head = f.read(10)
    if len(head) < 10 or head[:3] != b"ID3":
        f.seek(0)
        return False
    f.seek(10 + _syncsafe(head[6:10]) + (10 if head[5] & 0x10 else 0))
    return True


def _unsync(b: bytes) -> bytes:
    return b.replace(b"\xff\x00", b"\xff")


def _id3(f, texts: dict | None = None) -> bytes | None:
    """The front cover in an ID3v2 tag; with 	exts, its title, artist and album go there too."""
    head = f.read(10)
    major, flags, size = head[3], head[5], _syncsafe(head[6:10])
    if major not in (2, 3, 4) or size > MAX_TAG:
        return None
    tag = f.read(size)
    if major < 4 and flags & 0x80:
        tag = _unsync(tag)
    pos = 0
    if flags & 0x40 and major >= 3:  # an extended header
        ext = _syncsafe(tag[:4]) if major == 4 else struct.unpack(">I", tag[:4])[0] + 4
        pos = ext
    found = []
    while pos + (6 if major == 2 else 10) <= len(tag):
        if major == 2:
            fid, fsize, fflags, body_at = tag[pos:pos + 3], int.from_bytes(tag[pos + 3:pos + 6], "big"), 0, pos + 6
        else:
            fid = tag[pos:pos + 4]
            raw = tag[pos + 4:pos + 8]
            fsize = _syncsafe(raw) if major == 4 else struct.unpack(">I", raw)[0]
            fflags, body_at = int.from_bytes(tag[pos + 8:pos + 10], "big"), pos + 10
        if not fid.strip(b"\x00") or fsize <= 0 or body_at + fsize > len(tag):
            break  # padding, or a length that runs past the tag
        body = tag[body_at:body_at + fsize]
        pos = body_at + fsize
        if texts is not None and fid in TEXT_FRAMES:
            texts.setdefault(TEXT_FRAMES[fid], _text(body))
        if fid not in (b"APIC", b"PIC"):
            continue
        if major == 4:
            if fflags & 0x0C:  # compressed or encrypted: not read
                continue
            if fflags & 0x01:  # a data length indicator in front
                body = body[4:]
            if fflags & 0x02:
                body = _unsync(body)
        try:
            pic = _apic(body, major)
        except (ValueError, IndexError):  # a damaged picture frame: the next may be fine
            pic = None
        if pic:
            found.append(pic)
    return _front(found)


TEXT_FRAMES = {b"TIT2": "title", b"TT2": "title", b"TPE1": "artist", b"TP1": "artist", b"TALB": "album",
               b"TAL": "album"}


def _text(body: bytes) -> str:
    """An ID3 text frame's first value (by its encoding octet: Latin-1, UTF-16 with a BOM, UTF-16BE, UTF-8)."""
    enc, raw = (body[0], body[1:]) if body else (0, b"")
    codec = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}.get(enc, "latin-1")
    return raw.decode(codec, "replace").split("\x00")[0].strip()


def id3_tags(path: str | Path) -> dict[str, str]:
    """Title, artist and album from an ID3v2 tag at the start of the file (MP3, AAC); {} when there's none."""
    texts: dict[str, str] = {}
    try:
        with open(path, "rb") as f:
            if f.read(3) == b"ID3":
                f.seek(0)
                _id3(f, texts)
    except (OSError, ValueError, struct.error, IndexError):
        pass
    return {k: v for k, v in texts.items() if v}


def _apic(body: bytes, major: int) -> tuple[int, bytes] | None:
    enc = body[0]
    if major == 2:  # PIC: encoding, a 3-letter format, the type, a description, the picture
        ptype, i = body[4], 5
    else:
        mime_end = body.index(b"\x00", 1)
        ptype, i = body[mime_end + 1], mime_end + 2
    if enc in (1, 2):  # UTF-16: the description ends with two zero octets on an even boundary
        while i + 1 < len(body) and body[i:i + 2] != b"\x00\x00":
            i += 2
        i += 2
    else:
        i = body.index(b"\x00", i) + 1
    data = body[i:]
    return (ptype, data) if _is_picture(data) else None


def _front(found: list[tuple[int, bytes]]) -> bytes | None:
    """The front cover when there is one, else the first picture."""
    for ptype, data in found:
        if ptype == FRONT:
            return data
    return found[0][1] if found else None


def _is_picture(data: bytes) -> bool:
    return 0 < len(data) <= MAX_PICTURE and (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"
                                             or data[:4] in (b"GIF8", b"RIFF") or data[:2] == b"BM")


# ---------------------------------------------------------------- FLAC

def _picture_block(b: bytes) -> tuple[int, bytes] | None:
    """A FLAC PICTURE block (also what Ogg's METADATA_BLOCK_PICTURE holds)."""
    ptype, mime_len = struct.unpack(">II", b[:8])
    i = 8 + mime_len
    desc_len = struct.unpack(">I", b[i:i + 4])[0]
    i += 4 + desc_len + 16
    data_len = struct.unpack(">I", b[i:i + 4])[0]
    data = b[i + 4:i + 4 + data_len]
    return (ptype, data) if len(data) == data_len and _is_picture(data) else None


def _flac(f) -> bytes | None:
    found = []
    for _ in range(256):
        head = f.read(4)
        if len(head) < 4:
            break
        last, kind, size = head[0] & 0x80, head[0] & 0x7F, int.from_bytes(head[1:4], "big")
        if kind == 6 and size <= MAX_PICTURE + 4096:
            pic = _picture_block(f.read(size))
            if pic:
                found.append(pic)
        else:
            f.seek(size, 1)
        if last:
            break
    return _front(found)


# ---------------------------------------------------------------- MP4 (moov/udta/meta/ilst/covr/data)

def _boxes(f, start: int, end: int):
    """(type, body start, body end) of each box between start and end."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", f.read(8))[0], 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            return
        yield kind, pos + head, pos + size
        pos += size


def _mp4(f) -> bytes | None:
    f.seek(0, 2)
    end = f.tell()
    path = (b"moov", b"udta", b"meta", b"ilst", b"covr")
    spans = [(0, end)]
    for want in path:
        nxt = []
        for s, e in spans:
            for kind, bs, be in _boxes(f, s, e):
                if kind == want:
                    nxt.append((bs + 4 if kind == b"meta" else bs, be))  # meta is a full box
        spans = nxt
        if not spans:
            return None
    for s, e in spans:
        for kind, bs, be in _boxes(f, s, e):
            if kind == b"data" and be - bs - 8 <= MAX_PICTURE:
                f.seek(bs + 8)
                data = f.read(be - bs - 8)
                if _is_picture(data):
                    return data
    return None


# ---------------------------------------------------------------- Ogg (Vorbis or Opus comments)

def _ogg(f) -> bytes | None:
    """The comment packet (the stream's second packet) of the first logical stream."""
    packets, current, serial, read = [], b"", None, 0
    while len(packets) < 2 and read < MAX_TAG:
        head = f.read(27)
        if len(head) < 27 or head[:4] != b"OggS":
            return None
        page_serial = head[14:18]
        lacing = f.read(head[26])
        body = f.read(sum(lacing))
        read += 27 + len(lacing) + len(body)
        if serial is None:
            serial = page_serial
        if page_serial != serial:
            continue
        i = 0
        for n in lacing:
            current += body[i:i + n]
            i += n
            if n < 255:
                packets.append(current)
                current = b""
    if len(packets) < 2:
        return None
    pkt = packets[1]
    if pkt[:7] == b"\x03vorbis":
        i = 7
    elif pkt[:8] == b"OpusTags":
        i = 8
    else:
        return None
    vendor = struct.unpack("<I", pkt[i:i + 4])[0]
    i += 4 + vendor
    count = struct.unpack("<I", pkt[i:i + 4])[0]
    i += 4
    found = []
    for _ in range(min(count, 10000)):
        n = struct.unpack("<I", pkt[i:i + 4])[0]
        entry = pkt[i + 4:i + 4 + n]
        i += 4 + n
        key, _, value = entry.partition(b"=")
        key = key.upper()
        try:
            if key == b"METADATA_BLOCK_PICTURE":
                pic = _picture_block(base64.b64decode(value))
                if pic:
                    found.append(pic)
            elif key == b"COVERART":  # the older way: the picture itself
                data = base64.b64decode(value)
                if _is_picture(data):
                    found.append((FRONT, data))
        except (ValueError, struct.error, IndexError):
            continue
    return _front(found)
