"""What a file is from its first bytes: a table of magic-byte signatures for files whose extension says nothing.

sniff(path) reads the first 4 KB and, for the few formats that keep their mark deeper (disc images, the end of a
file), a handful of fixed offsets, and never the whole file. Where one signature is shared by several formats (ZIP,
OLE, RIFF, ISO base media, Ogg, EBML, ASF, TIFF) a small check tells them apart. Formats with no reliable signature
(plain text kinds such as txt, csv, json, md) are left out: see LEFT_OUT.
"""

import os
import re
import struct
import zlib
from pathlib import Path

from .formats import FORMATS

HEAD = 4096
BIG_HEAD = 65536  # zip entries and OLE directories are looked for in this much

# Each row: (format, offset, bytes[, check]). A negative offset counts from the end of the file. A check gets
# (path, head, size) and returns True (the row's format), another format key, or a falsy value (not this one).

u16 = struct.Struct("<H").unpack_from
u32 = struct.Struct("<I").unpack_from
be16 = struct.Struct(">H").unpack_from
be32 = struct.Struct(">I").unpack_from
be64 = struct.Struct(">Q").unpack_from


def _bmp(p, h, n):  # DIB header sizes of BITMAPCOREHEADER .. BITMAPV5HEADER (Microsoft GDI, BMP file format)
    return len(h) >= 18 and u32(h, 14)[0] in (12, 40, 52, 56, 64, 108, 124)


def _icon(p, h, n):  # ICONDIR: count 1..256; ICONDIRENTRY reserved byte 0 and an image offset past the directory
    if len(h) < 22:
        return False
    count = u16(h, 4)[0]
    return 1 <= count <= 256 and h[9] == 0 and u32(h, 18)[0] >= 6 + 16 * count


def _pcx(p, h, n):  # ZSoft PCX: version 0/2/3/4/5, RLE flag 1, 1/2/4/8 bits, window max not below min
    return (len(h) >= 128 and h[1] in (0, 2, 3, 4, 5) and h[2] == 1 and h[3] in (1, 2, 4, 8)
            and u16(h, 4)[0] <= u16(h, 8)[0] and u16(h, 6)[0] <= u16(h, 10)[0])


def _dds(p, h, n):  # DDS_HEADER.dwSize is 124 (Microsoft DDS programming guide)
    return len(h) >= 8 and u32(h, 4)[0] == 124


def _pnm(p, h, n):  # "P" and a digit 1-6, then white space (Netpbm format specs)
    return len(h) >= 3 and h[1:2] in (b"1", b"2", b"3", b"4", b"5", b"6") and h[2] in b" \t\r\n"


def _epsf(p, h, n):
    return b"EPSF" in h.split(b"\n", 1)[0]


def _emf(p, h, n):  # ENHMETAHEADER: record type 1, signature " EMF" at 40 (MS-EMF 2.2.9)
    return h[40:44] == b" EMF"


def _wmf(p, h, n):  # METAHEADER: type 1/2, header size 9 words, version 0x0100 or 0x0300 (MS-WMF 2.2.2.15)
    return len(h) >= 6 and be16(h, 0)[0] in (0x0100, 0x0200) and u16(h, 2)[0] == 9 and u16(h, 4)[0] in (0x100, 0x300)


def _tiff(p, h, n):
    """Canon CR2 ('CR' 2.x at 8), DNG (DNGVersion tag 50706 in the first directory), Nikon/Sony/Olympus raw by the
    Make tag (271); any other is a TIFF (TIFF 6.0 spec, Adobe DNG spec, Canon CR2 notes)."""
    e = ">" if h[:2] == b"MM" else "<"
    if h[:2] == b"II" and h[8:10] == b"CR" and h[10] == 2:
        return "cr2"
    make = None
    try:
        ifd = struct.unpack_from(e + "I", h, 4)[0]
        for i in range(min(struct.unpack_from(e + "H", h, ifd)[0], 300)):
            off = ifd + 2 + 12 * i
            tag, typ, cnt, val = struct.unpack_from(e + "HHII", h, off)
            if tag == 50706:
                return "dng"
            if tag == 271 and typ == 2:
                raw = h[val:val + cnt] if cnt > 4 else h[off + 8:off + 8 + cnt]
                make = next((fmt for name, fmt in _MAKES if raw.strip(b"\0 ").upper().startswith(name)), None)
    except struct.error:
        pass
    return make or "tiff"


def _bigtiff(p, h, n):  # BigTIFF: version 43, offset size 8 (BigTIFF design notes)
    return h[2:4] in (b"+\x00", b"\x00+") and h[4:6] in (b"\x08\x00", b"\x00\x08")


def _bmff(p, h, n):
    """ISO base media: the major brand, else the first compatible brand that names a picture (ISO/IEC 14496-12,
    brands registered at mp4ra.org); an unregistered brand is a plain MP4."""
    brand = h[8:12]
    fmt = _BRANDS.get(brand) or _BRAND_PREFIX.get(brand[:3])
    if fmt == "heic" and brand in (b"mif1", b"msf1"):
        compat = {h[i:i + 4] for i in range(16, min(be32(h, 0)[0], len(h)) - 3, 4)}
        if compat & {b"avif", b"avis"}:
            return "avif"
    return fmt or "mp4"


def _riff(p, h, n):  # RIFF form type at 8 (Microsoft RIFF spec; WebP container spec; Corel RIFF forms CDR*)
    form = h[8:12]
    return _RIFF_FORMS.get(form) or ("cdr" if form[:3] == b"CDR" else False)


def _form(p, h, n):  # IFF FORM: AIFF / AIFC (Apple AIFF-C spec)
    return "aiff" if h[8:12] in (b"AIFF", b"AIFC") else False


def _frm8(p, h, n):  # DSDIFF: FRM8 chunk with form type "DSD " (DSDIFF 1.5 spec)
    return h[12:16] == b"DSD "


def _ogg(p, h, n):
    """The codec header in the first page: Vorbis, Opus, Theora (Ogg RFC 3533; Vorbis I, RFC 7845, Theora specs)."""
    body = h[27 + h[26]:] if len(h) > 27 else b""
    return next((fmt for mark, fmt in _OGG_CODECS if body.startswith(mark)), "ogg")


def _ebml(p, h, n):  # EBML DocType element (id 0x4282) says webm or matroska (RFC 8794, Matroska spec)
    i = h.find(b"\x42\x82", 4, 64)
    if i < 0 or i + 3 > len(h) or not h[i + 2] & 0x80:
        return "mkv"
    doc = h[i + 3:i + 3 + (h[i + 2] & 0x7F)]
    return "webm" if doc == b"webm" else "mkv"


_ASF_VIDEO = bytes.fromhex("C0EF19BC4D5BCF11A8FD00805F5C442B")  # ASF_Video_Media stream type (ASF spec 10.1)
_ASF_AUDIO = bytes.fromhex("409E69F84D5BCF11A8FD00805F5C442B")  # ASF_Audio_Media


def _asf(p, h, n):  # video stream -> wmv, audio only -> wma, else asf (Microsoft ASF specification)
    h = _more(p, h)
    return "wmv" if _ASF_VIDEO in h else "wma" if _ASF_AUDIO in h else "asf"


def _mpa(layer, name):
    """An MPEG audio frame header: 11 sync bits, version not reserved, the layer, a real bitrate and sample rate
    (ISO/IEC 11172-3 header layout); layer bits 00 with 12 sync bits is ADTS AAC (ISO/IEC 13818-7)."""
    def check(p, h, n):
        if len(h) < 4 or h[0] != 0xFF or h[1] & 0xE0 != 0xE0:
            return False
        if layer == 0:
            return h[1] & 0xF6 == 0xF0 and (h[2] >> 2) & 15 < 13
        return (h[1] >> 3) & 3 != 1 and (h[1] >> 1) & 3 == layer and h[2] >> 4 != 15 and (h[2] >> 2) & 3 != 3
    check.__name__ = name
    return check


def _iges(p, h, n):  # 80-column records: the sequence number in columns 74-80 is blank-padded or zero-padded
    return len(h) >= 81 and h[73:79] in (b" " * 6, b"0" * 6) and h[79:80] == b"1" and h[80:81] in (b"\r", b"\n")


def _ac3(p, h, n):  # AC-3 sync word 0B77, bsid 8 (up to 10), E-AC-3 16 (ATSC A/52)
    return len(h) >= 6 and (h[5] >> 3 <= 10 or h[5] >> 3 == 16)


def _au(p, h, n):  # Sun/NeXT .snd: data offset is at least the 24-byte header
    return len(h) >= 8 and be32(h, 4)[0] >= 24


def _ts(p, h, n):  # MPEG transport stream: sync byte 0x47 every 188 bytes (ISO/IEC 13818-1)
    return len(h) > 376 and h[188] == 0x47 and h[376] == 0x47


def _m2ts(p, h, n):  # Blu-ray .m2ts: a 4-byte time stamp before each 188-byte packet
    return len(h) > 388 and h[196] == 0x47 and h[388] == 0x47


def _palm(p, h, n):
    """Palm database types at 60: BOOKMOBI is Kindle, and a KF8 header (MOBI version 8) means azw3 (Palm database
    format, MobileRead wiki on the MOBI header)."""
    rec = be32(h, 78)[0] if len(h) >= 82 else 0
    if h[60:68] == b"BOOKMOBI" and 0 < rec and rec + 56 <= len(h) and h[rec + 16:rec + 20] == b"MOBI":
        return "azw3" if be32(h, rec + 16 + 36)[0] == 8 else "mobi"
    return True


def _stl_binary(p, h, n):  # 80-byte header, u32 triangle count, 50 bytes per triangle (STL, 3D Systems 1989)
    return len(h) >= 84 and u32(h, 80)[0] > 0 and n == 84 + 50 * u32(h, 80)[0]


def _glb(p, h, n):  # glTF 2.0 binary: magic "glTF", version 2 (Khronos glTF spec 2.0 section 4)
    return len(h) >= 8 and u32(h, 4)[0] == 2


def _3ds(p, h, n):  # MAIN3DS chunk 0x4D4D whose first child is the 0x0002 version chunk, length 10
    return h[6:12] == b"\x02\x00\x0a\x00\x00\x00"


def _sfnt(p, h, n):  # OpenType/TrueType table directory: 1..64 tables, searchRange a power of 2 times 16
    if len(h) < 12:
        return False
    tables = be16(h, 4)[0]
    return 1 <= tables <= 64 and be16(h, 6)[0] == 16 * (1 << (tables.bit_length() - 1))


def _lzh(p, h, n):  # LHA level 0-3 header: "-lh?-" or "-lz?-" at 2 (LHA header specs)
    return h[2:5] in (b"-lh", b"-lz") and h[6:7] == b"-"


def _lzma(p, h, n):  # .lzma alone: properties byte below 225, dictionary a power of two (LZMA SDK file format)
    if len(h) < 13 or h[0] >= 225:
        return False
    dic = u32(h, 1)[0]
    return dic > 0 and dic & (dic - 1) == 0 and (h[5:13] == b"\xff" * 8 or be64(h, 5)[0] < 1 << 40)


def _dbf(p, h, n):
    """dBASE: version byte, a valid last-update date, and the header ends with the 0x0D terminator at its stated
    length; Visual FoxPro (0x30-0x32) puts a 263-byte backlink after the terminator (dBASE III/IV file structure,
    Visual FoxPro table file structure)."""
    if len(h) < 32 or h[0] not in _DBF_VERSIONS or not 1 <= h[2] <= 12 or not 1 <= h[3] <= 31:
        return False
    head_len, rec_len = u16(h, 8)[0], u16(h, 10)[0]
    if head_len < 33 or rec_len < 2 or n < head_len or head_len > len(h):
        return head_len >= 33 and rec_len >= 2 and n >= head_len
    ends = (head_len - 1, head_len - 264) if h[0] in (0x30, 0x31, 0x32) else (head_len - 1,)
    return any(end >= 32 and h[end] == 0x0D for end in ends)


def _more(path, head, size=BIG_HEAD):
    """More of the file than the first 4 KB, when a container's answer lies further in (never more than size)."""
    if len(head) < HEAD or len(head) >= size:
        return head
    with open(path, "rb") as f:
        return f.read(size)


class _Zip:
    """A zip's entries, read from its local headers in the first 64 KB (so a damaged or cut-short archive still
    answers); the central directory is used only when the local headers do not reach the end (APPNOTE 4.3.7, 4.3.12)."""

    def __init__(self, path, buf):
        self.path, self.buf, self.zf = path, buf, None
        self.entries = []  # (name, method, data start, compressed size)
        pos = 0
        self.complete = False
        while len(self.entries) < 400 and pos + 30 <= len(buf) and buf[pos:pos + 4] == b"PK\x03\x04":
            flags, method = struct.unpack_from("<HH", buf, pos + 6)
            csize = u32(buf, pos + 18)[0]
            nlen, elen = struct.unpack_from("<HH", buf, pos + 26)
            start = pos + 30 + nlen + elen
            self.entries.append((buf[pos + 30:pos + 30 + nlen], method, start, csize))
            if flags & 8 and not csize:
                break
            pos = start + csize
        else:
            self.complete = len(self.entries) < 400 and buf[pos:pos + 2] == b"PK"
        self.names = [e[0] for e in self.entries]

    def central(self):
        """Switch to the central directory: the names of all entries. False when it can't be read."""
        import zipfile
        try:
            self.zf = zipfile.ZipFile(self.path)
            self.names = [i.filename.encode("utf-8") for i in self.zf.infolist()[:5000]]
        except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
            return False
        return True

    def read(self, name, limit=30000):
        if self.zf is not None:
            try:
                return self.zf.open(name.decode()).read(limit)
            except (KeyError, OSError, ValueError, RuntimeError, NotImplementedError, zlib.error):
                return None
        for entry, method, start, csize in self.entries:
            if entry == name:
                raw = self.buf[start:start + csize]
                if method == 0:
                    return raw[:limit]
                if method == 8:
                    try:
                        return zlib.decompressobj(-15).decompress(raw, limit)
                    except zlib.error:
                        return None
        return None


def _zip_kind(z):
    """ODF and EPUB name themselves in their mimetype file, OOXML and 3MF in [Content_Types].xml, the rest by what
    they hold (ODF 1.2 part 3, EPUB OCF 3.3, ECMA-376 part 2, 3MF core spec, Android, NuGet, wheel, VSIX specs)."""
    mime = z.read(b"mimetype", 120)
    if mime:
        for token, fmt in _MIMETYPES:
            if mime.startswith(token):
                return fmt
    types = z.read(b"[Content_Types].xml")
    if types:
        for token, fmt in _CONTENT_TYPES:
            if token in types:
                if fmt == "xps":
                    return "oxps" if b"openxps" in (z.read(b"_rels/.rels", 4000) or b"") else "xps"
                return fmt
    first = z.names[0] if z.names else b""
    for fmt, mode, token in _ZIP_NAMES:
        if mode == "f" and first.endswith(token):
            return fmt
        if mode == "e" and token in z.names:
            return fmt
        if mode == "p" and any(x.startswith(token) for x in z.names):
            return fmt
        if mode == "s" and any(x.endswith(token) for x in z.names):
            return fmt
    return None


def _zip(p, h, n):
    z = _Zip(p, _more(p, h))
    fmt = _zip_kind(z)
    if fmt is None and not z.complete and z.central():
        fmt = _zip_kind(z)
    if fmt is None and z.entries and z.entries[0][1] in (93, 95, 96, 97, 98):  # zstd, xz, jpeg, wavpack, ppmd
        return "zipx"
    return fmt or "zip"


def _guid(raw):
    a, b, c, d = struct.unpack("<IHH8s", raw)
    return f"{a:08X}-{b:04X}-{c:04X}-{d[:2].hex().upper()}-{d[2:].hex().upper()}"


def _cfb(path, h):
    """The root class id, the streams and storages (name -> start sector, size) of an OLE compound file, and the
    flag word of a Word document's FIB: the header, then the directory sectors chained through the FAT (MS-CFB 2.2,
    2.6). Reads at most 64 directory sectors."""
    shift = u16(h, 30)[0] if len(h) >= 512 else 0
    if shift not in (9, 12):
        return None, {}, None
    ss, per = 1 << shift, (1 << shift) // 4
    difat = struct.unpack_from("<109I", h, 76)
    found, root, flags = {}, None, None
    with open(path, "rb") as f:
        sec = u32(h, 48)[0]
        for _ in range(64):
            if sec >= 0xFFFFFFFA:
                break
            f.seek((sec + 1) * ss)
            buf = f.read(ss)
            for k in range(0, len(buf) - 127, 128):
                e = buf[k:k + 128]
                length = u16(e, 64)[0]
                if e[66] == 0 or not 2 <= length <= 64:
                    continue
                if e[66] == 5 and root is None:
                    root = _guid(e[80:96])
                size = struct.unpack_from("<Q", e, 120)[0] & (0xFFFFFFFF if shift == 9 else (1 << 64) - 1)
                found[e[:length - 2].decode("utf-16-le", "replace")] = (u32(e, 116)[0], size)
            i = sec // per
            if i >= 109 or difat[i] >= 0xFFFFFFFA:
                break
            f.seek((difat[i] + 1) * ss + (sec % per) * 4)
            nxt = f.read(4)
            if len(nxt) < 4:
                break
            sec = u32(nxt)[0]
        word = found.get("WordDocument")
        if word and word[1] >= 4096 and word[0] < 0xFFFFFFFA:  # FibBase flags at 10: bit 0 is fDot (MS-DOC 2.5.2)
            f.seek((word[0] + 1) * ss + 10)
            raw = f.read(2)
            flags = u16(raw)[0] if len(raw) == 2 else None
    return root, found, flags


def _ole(p, h, n):
    """Which Office program wrote it, by the streams it holds, else by the root class id (Windows Installer
    packages and patches are told apart that way); a Word template has the fDot flag set."""
    root, streams, flags = _cfb(p, h)
    for fmt, name in _OLE_STREAMS:
        if name in streams:
            return "dot" if fmt == "doc" and flags is not None and flags & 1 else fmt
    return next((fmt for fmt, guid in _OLE_CLSIDS if guid == root), False)


def _gz(p, h, n):  # a tar inside (ustar at 257 of the inflated start) makes it tar.gz
    try:
        return "tar.gz" if zlib.decompressobj(31).decompress(h, 600)[257:262] == b"ustar" else "gz"
    except zlib.error:
        return "gz"


def _bz2(p, h, n):
    if h[3:4] not in (b"1", b"2", b"3", b"4", b"5", b"6", b"7", b"8", b"9") or h[4:10] != b"1AY&SY":
        return False  # block magic 0x314159265359 (bzip2 format notes)
    import bz2
    try:
        return "tar.bz2" if bz2.BZ2Decompressor().decompress(h, 600)[257:262] == b"ustar" else "bz2"
    except (OSError, ValueError, EOFError):
        return "bz2"


def _xz(p, h, n):
    import lzma
    try:
        return "tar.xz" if lzma.LZMADecompressor().decompress(h, 600)[257:262] == b"ustar" else "xz"
    except (lzma.LZMAError, EOFError, ValueError):
        return "xz"


def _ar(p, h, n):  # a Debian package is an ar archive whose first member is debian-binary (deb(5))
    return "deb" if h[8:24].startswith(b"debian-binary") else "ar"


def _xar(p, h, n):  # a macOS installer package is a xar archive whose table of contents lists a Payload or more
    if len(h) < 28:
        return True
    head_len, toc = be16(h, 4)[0], be64(h, 8)[0]
    if toc > 1 << 20:
        return True
    try:
        xml = zlib.decompress(_more(p, h, head_len + toc)[head_len:head_len + toc])
    except zlib.error:
        return True
    return "pkg" if any(token in xml for token in _PKG_ENTRIES) else True


def _xml(text):
    """The kind of an XML file by its root element; any other root is plain xml, and only with an <?xml declaration."""
    pre = _PROLOG.match(text)
    root = _ROOT.match(text, pre.end() if pre else 0)
    if not root:
        return None
    name = root.group(2).decode("ascii", "replace")
    fmt = _XML_ROOTS.get(name) or _XML_ROOTS.get(name.lower())
    if fmt is None and name.lower() in _DOCBOOK_ROOTS and b"docbook" in text[:2048].lower():
        fmt = "dbk"
    return fmt or ("xml" if text.startswith(b"<?xml") else None)


_PROLOG = re.compile(rb"(?:\s|<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^>]*>)*", re.DOTALL)
_ROOT = re.compile(rb"<([\w.-]+:)?([\w.-]+)")


def _text(head):
    """Text formats by how they start (after a byte order mark and blank space), the XML ones by their root."""
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        head = head.decode("utf-16", "ignore").encode("utf-8")
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    upper = text[:40].upper()
    for fmt, start in _TEXT_STARTS:
        if upper.startswith(start):
            return fmt
    if text.startswith(b"<"):
        fmt = _xml(text)
        if fmt:
            return fmt
    for fmt, pattern in _TEXT_PATTERNS:
        if re.search(pattern, text):
            return fmt
    return None


def _scan(path, head, size):
    for row in SIGNATURES:
        fmt, offset, magic = row[:3]
        if head[offset:offset + len(magic)] != magic or offset + len(magic) > len(head):
            continue
        if len(row) > 3:
            try:
                got = row[3](path, head, size)
            except (struct.error, OSError, ValueError, IndexError, zlib.error):
                continue
            if not got:
                continue
            if got is not True:
                fmt = got
        return fmt
    return None


def _far(f, size):
    for fmt, offset, magic in FAR:
        pos = offset if offset >= 0 else size + offset
        if pos < 0 or pos + len(magic) > size:
            continue
        f.seek(pos)
        if f.read(len(magic)) == magic:
            return fmt
    return None


def sniff(path: str | Path) -> str | None:
    """The format key of a file from its content, or None. Never raises."""
    try:
        with open(path, "rb") as f:
            head = f.read(HEAD)
            if not head:
                return None
            size = os.fstat(f.fileno()).st_size
            fmt = _scan(path, head, size) or _far(f, size) or _text(head)
    except Exception:  # noqa: BLE001 - a damaged file is simply unknown
        return None
    return fmt if fmt in FORMATS else None


# >>> binary signatures
SIGNATURES = (
    # images
    ("png", 0, b"\x89PNG\r\n\x1a\n"),  # PNG spec 5.2
    ("jpg", 0, b"\xff\xd8\xff"),  # JPEG (ITU T.81) SOI plus a marker
    ("gif", 0, b"GIF87a"),  # GIF87a spec
    ("gif", 0, b"GIF89a"),  # GIF89a spec
    ("bmp", 0, b"BM", _bmp),  # Windows BMP: "BM" plus a known DIB header size
    ("tiff", 0, b"II*\x00", _tiff),  # TIFF 6.0 little endian (and raw formats built on it)
    ("tiff", 0, b"MM\x00*", _tiff),  # TIFF 6.0 big endian
    ("tiff", 0, b"II+\x00", _bigtiff),  # BigTIFF little endian
    ("tiff", 0, b"MM\x00+", _bigtiff),  # BigTIFF big endian
    ("rw2", 0, b"IIU\x00"),  # Panasonic RW2 header (Panasonic raw notes)
    ("orf", 0, b"IIRO"),  # Olympus ORF header
    ("orf", 0, b"IIRS"),  # Olympus ORF header (variant)
    ("orf", 0, b"MMOR"),  # Olympus ORF big endian header
    ("raf", 0, b"FUJIFILMCCD-RAW"),  # Fujifilm RAF header
    ("ico", 0, b"\x00\x00\x01\x00", _icon),  # ICO: ICONDIR type 1
    ("cur", 0, b"\x00\x00\x02\x00", _icon),  # CUR: ICONDIR type 2
    ("psd", 0, b"8BPS"),  # Adobe Photoshop file format spec
    ("jp2", 0, b"\x00\x00\x00\x0cjP  \r\n\x87\n"),  # JPEG 2000 part 1 signature box (ISO 15444-1)
    ("jp2", 0, b"\xff\x4f\xff\x51"),  # JPEG 2000 codestream SOC+SIZ
    ("jxl", 0, b"\xff\x0a"),  # JPEG XL codestream (ISO 18181-2)
    ("jxl", 0, b"\x00\x00\x00\x0cJXL \r\n\x87\n"),  # JPEG XL container signature box
    ("pcx", 0, b"\x0a", _pcx),  # ZSoft PCX header
    ("dds", 0, b"DDS ", _dds),  # DirectDraw Surface, Microsoft docs
    ("ppm", 0, b"P", _pnm),  # Netpbm P1-P6 (pbm, pgm, ppm)
    ("qoi", 0, b"qoif"),  # QOI spec
    ("icns", 0, b"icns"),  # Apple icon image format
    ("sgi", 0, b"\x01\xda"),  # SGI image file format 1.00
    ("emf", 0, b"\x01\x00\x00\x00", _emf),  # MS-EMF
    ("wmf", 0, b"\xd7\xcd\xc6\x9a"),  # placeable metafile key (MS-WMF 2.3.2.3)
    ("wmf", 0, b"\x01\x00", _wmf),  # METAHEADER, memory metafile (MS-WMF)
    ("wmf", 0, b"\x02\x00", _wmf),  # METAHEADER, disk metafile
    ("exr", 0, b"\x76\x2f\x31\x01"),  # OpenEXR file layout
    ("hdr", 0, b"#?RADIANCE"),  # Radiance picture format
    ("hdr", 0, b"#?RGBE"),  # Radiance RGBE
    ("xcf", 0, b"gimp xcf "),  # GIMP XCF specification
    ("eps", 0, b"\xc5\xd0\xd3\xc6"),  # EPS binary preview header (Adobe EPSF 3.0)
    ("webp", 0, b"RIFF", _riff),  # RIFF forms: WAVE, AVI, WEBP, CDR
    # video and audio
    ("mp4", 4, b"ftyp", _bmff),  # ISO base media brands (mp4, mov, m4a, 3gp, heic, avif, cr3, jp2)
    ("mkv", 0, b"\x1a\x45\xdf\xa3", _ebml),  # EBML header (RFC 8794)
    ("wmv", 0, bytes.fromhex("3026B2758E66CF11A6D900AA0062CE6C"), _asf),  # ASF header object GUID
    ("flv", 0, b"FLV\x01"),  # Adobe FLV spec
    ("mpg", 0, b"\x00\x00\x01\xba"),  # MPEG program stream pack header
    ("mpg", 0, b"\x00\x00\x01\xb3"),  # MPEG video sequence header
    ("ts", 0, b"G", _ts),  # MPEG transport stream
    ("ts", 4, b"G", _m2ts),  # 192-byte packet transport stream (m2ts)
    ("rm", 0, b".RMF"),  # RealMedia file format
    ("mxf", 0, bytes.fromhex("060E2B34020501010D010201")),  # SMPTE 377M partition pack key
    ("mp3", 0, b"ID3"),  # ID3v2 tag (id3.org)
    ("mp3", 0, b"\xff", _mpa(1, "layer3")),  # MPEG audio layer III frame
    ("mp2", 0, b"\xff", _mpa(2, "layer2")),  # MPEG audio layer II frame
    ("aac", 0, b"\xff", _mpa(0, "adts")),  # ADTS frame (ISO 13818-7)
    ("flac", 0, b"fLaC"),  # FLAC format spec (RFC 9639)
    ("ogg", 0, b"OggS", _ogg),  # Ogg page (RFC 3533)
    ("aiff", 0, b"FORM", _form),  # AIFF / AIFC
    ("ac3", 0, b"\x0b\x77", _ac3),  # ATSC A/52
    ("amr", 0, b"#!AMR\n"),  # RFC 4867 AMR file header
    ("amr", 0, b"#!AMR-WB\n"),  # RFC 4867 AMR-WB file header
    ("wv", 0, b"wvpk"),  # WavPack file format
    ("caf", 0, b"caff"),  # Apple Core Audio Format spec
    ("au", 0, b".snd", _au),  # Sun/NeXT audio header
    ("ape", 0, b"MAC "),  # Monkey's Audio header
    ("dsf", 0, b"DSD "),  # Sony DSF file format spec
    ("dff", 0, b"FRM8", _frm8),  # DSDIFF 1.5
    # documents, ebooks, drawings
    ("pdf", 0, b"%PDF-"),  # ISO 32000 header
    ("rtf", 0, b"{\\rtf"),  # RTF specification
    ("wpd", 0, b"\xffWPC"),  # WordPerfect document header
    ("djvu", 0, b"AT&TFORM"),  # DjVu spec
    ("eps", 0, b"%!PS", _epsf),  # EPSF in the first line (Adobe EPSF 3.0)
    ("ps", 0, b"%!PS"),  # PostScript DSC
    ("zip", 0, b"PK\x03\x04", _zip),  # ZIP local header (APPNOTE 4.3.7), refined by the entries
    ("zip", 0, b"PK\x05\x06", _zip),  # ZIP empty archive (end of central directory)
    ("zip", 0, b"PK\x07\x08", _zip),  # ZIP spanned archive marker
    ("doc", 0, bytes.fromhex("D0CF11E0A1B11AE1"), _ole),  # OLE compound file (MS-CFB), refined by its streams
    ("lit", 0, b"ITOLITLS"),  # Microsoft Reader LIT
    ("lrf", 0, b"L\x00R\x00F\x00\x00\x00"),  # Sony LRF header
    ("rb", 6, b"NUVO"),  # Rocket eBook
    ("tcr", 0, b"!!8-Bit!!"),  # Psion TCR
    ("snb", 0, b"SNBP000B"),  # Shanda Bambook
    ("chm", 0, b"ITSF"),  # CHM ITSF header
    ("mobi", 60, b"BOOKMOBI", _palm),  # Palm database type/creator
    ("pdb", 60, b"TEXtREAd"),  # Palm DOC
    ("pdb", 60, b"zTXTGPlm"),  # Palm zTXT
    ("pdb", 60, b"PNRdPPrs"),  # eReader
    # data and 3D
    ("sqlite", 0, b"SQLite format 3\x00"),  # SQLite file format
    ("plist", 0, b"bplist00"),  # Apple binary property list
    ("dcm", 128, b"DICM"),  # DICOM part 10 preamble
    ("stl", 0, b"", _stl_binary),  # binary STL: size = 84 + 50 * triangles
    ("ply", 0, b"ply\n"),  # PLY header
    ("ply", 0, b"ply\r\n"),  # PLY header, CRLF
    ("glb", 0, b"glTF", _glb),  # glTF binary
    ("fbx", 0, b"Kaydara FBX Binary  \x00"),  # FBX binary header
    ("blend", 0, b"BLENDER"),  # Blender file header
    ("usd", 0, b"PXR-USDC"),  # USD crate file
    ("abc", 0, b"Ogawa"),  # Alembic Ogawa archive
    ("3ds", 0, b"MM", _3ds),  # 3D Studio main chunk
    ("step", 0, b"ISO-10303-21;"),  # STEP Part 21
    ("iges", 72, b"S", _iges),  # IGES start section, first line: S in column 73, sequence number 1 (IGES 5.3)
    ("dxf", 0, b"AutoCAD Binary DXF\r\n\x1a\x00"),  # binary DXF sentinel
    # fonts
    ("ttf", 0, b"\x00\x01\x00\x00", _sfnt),  # sfnt 1.0 (TrueType outlines)
    ("ttf", 0, b"true", _sfnt),  # sfnt "true" (Apple)
    ("otf", 0, b"OTTO", _sfnt),  # OpenType CFF
    ("woff", 0, b"wOFF"),  # WOFF 1.0 (W3C)
    ("woff2", 0, b"wOF2"),  # WOFF2 (W3C)
    ("ttc", 0, b"ttcf"),  # TrueType collection header
    # archives, disk images
    ("7z", 0, b"7z\xbc\xaf\x27\x1c"),  # 7z format notes
    ("rar", 0, b"Rar!\x1a\x07\x00"),  # RAR 1.5-4 marker
    ("rar", 0, b"Rar!\x1a\x07\x01\x00"),  # RAR 5 marker
    ("gz", 0, b"\x1f\x8b\x08", _gz),  # RFC 1952, a tar inside makes it tar.gz
    ("bz2", 0, b"BZh", _bz2),  # bzip2 stream header, a tar inside makes it tar.bz2
    ("xz", 0, b"\xfd7zXZ\x00", _xz),  # xz file format, a tar inside makes it tar.xz
    ("zst", 0, b"\x28\xb5\x2f\xfd"),  # RFC 8878 frame magic
    ("lz4", 0, b"\x04\x22\x4d\x18"),  # LZ4 frame format
    ("z", 0, b"\x1f\x9d"),  # Unix compress
    ("lzma", 0, b"\x5d\x00\x00", _lzma),  # LZMA alone header
    ("tar", 257, b"ustar"),  # POSIX ustar magic (POSIX.1-1988)
    ("cab", 0, b"MSCF"),  # Microsoft Cabinet format
    ("arj", 0, b"\x60\xea"),  # ARJ technical info
    ("lzh", 0, b"", _lzh),  # LHA header
    ("wim", 0, b"MSWIM\x00\x00\x00"),  # WIM file format (Microsoft)
    ("cpio", 0, b"070701"),  # cpio newc
    ("cpio", 0, b"070702"),  # cpio newc with checksum
    ("cpio", 0, b"070707"),  # cpio odc
    ("cpio", 0, b"\xc7\x71"),  # cpio binary, little endian magic 070707 octal
    ("rpm", 0, b"\xed\xab\xee\xdb"),  # RPM file format lead
    ("ar", 0, b"!<arch>\n", _ar),  # ar archive, debian-binary first member makes it a deb
    ("xar", 0, b"xar!", _xar),  # XAR header, a Payload or Distribution entry makes it a pkg
    ("crx", 0, b"Cr24"),  # Chrome extension header
    ("squashfs", 0, b"hsqs"),  # SquashFS superblock
    ("squashfs", 0, b"sqsh"),  # SquashFS big endian
    ("vmdk", 0, b"KDMV"),  # VMDK sparse extent
    ("vmdk", 0, b"# Disk DescriptorFile"),  # VMDK text descriptor
    ("vdi", 0, b"<<< Oracle VM VirtualBox Disk Image >>>"),  # VDI pre-header
    ("vdi", 64, b"\x7f\x10\xda\xbe"),  # VDI signature
    ("qcow2", 0, b"QFI\xfb"),  # QCOW2 spec
    ("vhd", 0, b"conectix"),  # VHD footer copy at the start of dynamic disks
    ("vhdx", 0, b"vhdxfile"),  # VHDX spec
    ("apfs", 32, b"NXSB"),  # APFS container superblock
    ("dbf", 0, b"", _dbf),  # dBASE table
)
# <<<

# >>> far signatures
FAR = (
    ("hfs", 1024, b"H+"),  # HFS+ volume header
    ("hfs", 1024, b"HX"),  # HFSX volume header
    ("udf", 0x8001, b"BEA01"),  # UDF volume recognition sequence (ECMA-167)
    ("iso", 0x8001, b"CD001"),  # ISO 9660 primary volume descriptor
    ("dmg", -512, b"koly"),  # Apple disk image trailer
    ("vhd", -512, b"conectix"),  # VHD footer of fixed disks
    ("tga", -18, b"TRUEVISION-XFILE.\x00"),  # TGA 2.0 footer
)
# <<<

# >>> brands
_BRANDS = {
    b"heic": "heic", b"heix": "heic", b"hevc": "heic", b"heim": "heic", b"heis": "heic",  # HEIF (ISO 23008-12)
    b"hevm": "heic", b"hevs": "heic", b"mif1": "heic", b"msf1": "heic",  # HEIF image and sequence brands
    b"avif": "avif", b"avis": "avif",  # AVIF spec
    b"crx ": "cr3",  # Canon CR3
    b"jp2 ": "jp2",  # JPEG 2000 part 1
    b"qt  ": "mov",  # QuickTime file format
    b"M4A ": "m4a", b"M4B ": "m4b",  # Apple iTunes audio brands
    b"F4V ": "f4v",  # Adobe F4V
    b"3g2a": "3g2", b"3g2b": "3g2", b"3g2c": "3g2",  # 3GPP2 C.S0050
    b"M4V ": "m4v", b"M4VH": "m4v", b"M4VP": "m4v",  # Apple iTunes video brands
}
_BRAND_PREFIX = {b"3gp": "3gp", b"3ge": "3gp", b"3gg": "3gp"}  # 3GPP TS 26.244 brands
# <<<

# >>> forms
_RIFF_FORMS = {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp"}  # RIFF form types
_OGG_CODECS = ((b"OpusHead", "opus"), (b"\x80theora", "ogv"), (b"\x01video", "ogv"))
_MAKES = ((b"NIKON", "nef"), (b"SONY", "arw"), (b"OLYMPUS", "orf"), (b"OM DIGITAL", "orf"))  # TIFF Make tag
_DBF_VERSIONS = {0x02, 0x03, 0x04, 0x05, 0x30, 0x31, 0x32, 0x43, 0x63, 0x83, 0x8B, 0xCB, 0xF5, 0xFB}
# <<<

# >>> zip kinds
_MIMETYPES = (
    (b"application/epub+zip", "epub"),  # EPUB OCF 3.3
    (b"application/vnd.oasis.opendocument.text", "odt"),  # ODF 1.2 part 3, 3.2
    (b"application/vnd.oasis.opendocument.spreadsheet", "ods"),  # ODF 1.2 part 3
    (b"application/vnd.oasis.opendocument.presentation", "odp"),  # ODF 1.2 part 3
    (b"application/vnd.oasis.opendocument.graphics", "odg"),  # ODF 1.2 part 3
    (b"application/hwp+zip", "hwpx"),  # Hancom OWPML (HWPX)
)
_CONTENT_TYPES = (  # content types of the main part (ECMA-376 part 1, Office Open XML overview)
    (b"ms-word.document.macroEnabled.main", "docm"),
    (b"wordprocessingml.template.main", "dotx"),
    (b"wordprocessingml.document.main", "docx"),
    (b"ms-excel.sheet.binary.macroEnabled.main", "xlsb"),
    (b"ms-excel.sheet.macroEnabled.main", "xlsm"),
    (b"spreadsheetml.template.main", "xltx"),
    (b"spreadsheetml.sheet.main", "xlsx"),
    (b"ms-powerpoint.presentation.macroEnabled.main", "pptm"),
    (b"presentationml.slideshow.main", "ppsx"),
    (b"presentationml.template.main", "potx"),
    (b"presentationml.presentation.main", "pptx"),
    (b"ms-visio.drawing.main", "vsdx"),  # Visio package
    (b"3dmanufacturing-3dmodel+xml", "3mf"),  # 3MF core specification
    (b"xps-fixeddocumentsequence+xml", "xps"),  # ECMA-388 XPS (OpenXPS told apart by its relationships)
)
_ZIP_NAMES = (  # (format, how to match, token): e exact name, p prefix, s suffix of any, f suffix of the first entry
    ("usdz", "f", b".usdc"),  # USDZ: first file is a USD layer (Pixar USDZ spec)
    ("usdz", "f", b".usda"),  # USDZ ascii first layer
    ("usdz", "f", b".usd"),  # USDZ first layer
    ("war", "p", b"WEB-INF/"),  # Java servlet spec 10.6
    ("ear", "e", b"META-INF/application.xml"),  # Java EE application archive
    ("aab", "e", b"BundleConfig.pb"),  # Android App Bundle
    ("apk", "e", b"AndroidManifest.xml"),  # Android package
    ("vsix", "e", b"extension.vsixmanifest"),  # VS Code / Visual Studio extension
    ("nupkg", "s", b".nuspec"),  # NuGet package
    ("appx", "e", b"AppxManifest.xml"),  # Windows app package (OPC)
    ("appx", "e", b"AppxBundleManifest.xml"),  # Windows app bundle
    ("whl", "s", b".dist-info/WHEEL"),  # Python wheel (PEP 427)
    ("ipa", "p", b"Payload/"),  # iOS app archive
    ("xpi", "e", b"install.rdf"),  # Firefox add-on
    ("xpi", "e", b"META-INF/mozilla.rsa"),  # signed Firefox add-on
    ("kmz", "e", b"doc.kml"),  # KMZ main document (OGC KML 2.2)
    ("fbz", "s", b".fb2"),  # FictionBook inside a zip
    ("pmlz", "s", b".pml"),  # Palm markup inside a zip
    ("txtz", "e", b"index.txt"),  # text book (zipped text)
    ("cdr", "e", b"content/riffData.cdr"),  # CorelDRAW X4 and later
    ("key", "s", b".apxl"),  # Keynote '09
    ("key", "p", b"Index/Slide"),  # Keynote '13 and later (iWork archive)
    ("numbers", "p", b"Index/Tables/"),  # Numbers '13 and later
    ("numbers", "e", b"Index/CalculationEngine.iwa"),  # Numbers
    ("pages", "e", b"Index/Document.iwa"),  # Pages '13 and later
    ("jar", "e", b"META-INF/MANIFEST.MF"),  # JAR specification
)
# <<<

# >>> ole kinds
_OLE_STREAMS = (  # stream names (MS-DOC, MS-XLS, MS-PPT, MS-PUB, MS-OXMSG, Visio, HWP 5.0 file format)
    ("doc", "WordDocument"),
    ("xls", "Workbook"),
    ("xls", "Book"),
    ("ppt", "PowerPoint Document"),
    ("vsd", "VisioDocument"),
    ("pub", "Quill"),
    ("msg", "__properties_version1.0"),
    ("hwp", "DocInfo"),
)
_OLE_CLSIDS = (  # root class ids
    ("msi", "000C1084-0000-0000-C000-000000000046"),  # Windows Installer package
    ("msp", "000C1086-0000-0000-C000-000000000046"),  # Windows Installer patch
    ("doc", "00020906-0000-0000-C000-000000000046"),  # Word.Document.8
    ("xls", "00020820-0000-0000-C000-000000000046"),  # Excel.Sheet.8
    ("ppt", "64818D10-4F9B-11CF-86EA-00AA00B929E8"),  # PowerPoint.Show.8
)
_PKG_ENTRIES = (b"<name>Payload</name>", b"<name>Distribution</name>", b"<name>PackageInfo</name>")  # Apple xar pkg
# <<<

# >>> xml and text kinds
_XML_ROOTS = {
    "svg": "svg",  # SVG 1.1
    "gpx": "gpx",  # GPX 1.1
    "kml": "kml",  # KML 2.2
    "tt": "ttml",  # TTML 1.0
    "SAMI": "smi",  # SAMI 1.0
    "FictionBook": "fb2",  # FictionBook 2.0
    "COLLADA": "dae",  # COLLADA 1.5
    "plist": "plist",  # Apple property list DTD
    "html": "html",  # HTML / XHTML
}
_DOCBOOK_ROOTS = ("book", "article", "chapter", "set", "part", "reference", "refentry", "section")  # DocBook 4/5
_TEXT_STARTS = (  # upper-case starts
    ("vcf", b"BEGIN:VCARD"),  # RFC 6350
    ("ics", b"BEGIN:VCALENDAR"),  # RFC 5545
    ("vtt", b"WEBVTT"),  # W3C WebVTT
    ("yaml", b"%YAML"),  # YAML 1.2 directive
    ("usd", b"#USDA"),  # USD ascii
    ("xpm", b"/* XPM */"),  # XPM 3
    ("tex", b"\\DOCUMENTCLASS"),  # LaTeX
    ("tex", b"\\DOCUMENTSTYLE"),  # LaTeX 2.09
    ("org", b"#+TITLE:"),  # Org mode manual
    ("html", b"<!DOCTYPE HTML"),  # HTML living standard
    ("html", b"<HEAD"),
    ("html", b"<BODY"),
    ("html", b"<SCRIPT"),  # a page that opens with a script block
)
_TEXT_PATTERNS = (  # patterns for text kinds that start with something less fixed
    ("ass", rb"(?i)\A\[Script Info\][\s\S]*?(?:\[V4\+ Styles\]|ScriptType:\s*v4\.00\+)"),  # Advanced SubStation
    ("ssa", rb"(?i)\A\[Script Info\]"),  # SubStation Alpha
    ("srt", rb"\A\d+[ \t]*\r?\n\d\d:\d\d:\d\d[,.]\d{1,3}[ \t]+-->[ \t]+\d\d:\d\d:\d\d[,.]\d{1,3}"),  # SubRip cue
    ("sbv", rb"\A\d+:\d\d:\d\d\.\d{3},\d+:\d\d:\d\d\.\d{3}\r?\n"),  # YouTube SBV cue
    ("sub", rb"\A\{\d+\}\{\d+\}"),  # MicroDVD frame cue
    ("stl", rb"\Asolid\b[^\r\n]*\r?\n\s*facet\s+normal"),  # ascii STL
    ("obj", (rb"\A(?:#[^\n]*\n|mtllib[^\n]*\n|[og] [^\n]*\n|\s)*v[ \t]+-?[\d.eE+-]+"
             rb"[ \t]+-?[\d.eE+-]+[ \t]+-?[\d.eE+-]+")),
    ("off", rb"\A(?:ST)?C?N?4?n?OFF\s"),  # Geomview OFF
    ("dxf", rb"\A[ \t]*0[ \t]*\r?\n[ \t]*SECTION[ \t]*\r?\n"),  # ascii DXF (AutoCAD DXF reference)
    ("brep", rb"\A(?:DBRep_DrawableShape|CASCADE Topology V\d)"),  # OpenCASCADE BREP
    ("xbm", rb"\A(?:/\*[\s\S]*?\*/\s*)?#define\s+\w+_width\s+\d+"),  # X bitmap
    ("geojson", rb'\A\{[\s\S]*?"type"\s*:\s*"FeatureCollection"'),  # RFC 7946
    ("gltf", rb'\A\{[\s\S]*?"asset"\s*:\s*\{[^}]*"version"\s*:\s*"2'),  # glTF 2.0 asset
    ("ipynb", rb'\A\{[\s\S]*?"cell_type"'),  # Jupyter notebook JSON
    ("mht", (rb"\A(?:From:|Subject:|Date:|MIME-Version:|Snapshot-Content-Location:)[\s\S]*?"
             rb"Content-Type:\s*multipart/related[\s\S]*?Content-Location:")),  # MHTML (RFC 2557)
    ("eml", (rb"\A(?:Received|Return-Path|Delivered-To|Message-ID|From|Date|MIME-Version|Subject|To|X-[\w-]+):"
             rb"[^\n]*\n[\s\S]*?\n(?:From|To|Subject|Date|Message-ID):")),  # RFC 5322 headers
)
# <<<

# Formats that have no reliable signature (plain text, or a name-only format): never returned by sniff
LEFT_OUT = (
    "txt", "csv", "tsv", "json", "jsonl", "toml", "ini", "md", "rst", "adoc", "wiki", "typ", "textile", "ai", "pml",
    "img", "001", "r00", "br", "m4r", "mka", "vob", "rmvb", "wps", "man", "folder", "msix", "htmlz", "azw", "pps",
    "tar.lz4", "tar.zst", "cbz", "cbr", "cb7", "cbt",
)
