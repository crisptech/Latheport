"""Writing ISO 9660 discs: our own writer, so no LGPL package is needed.

One image holds two trees over the same file data: the primary tree (ECMA-119, interchange level 3 names, with
Rock Ridge 1.09 entries that keep the real names, modes and times for Linux and macOS) and the Joliet tree
(UCS-2 big-endian names up to 64 characters, for Windows). Layout, in 2048-byte sectors: the system area (16), the
primary and Joliet volume descriptors and the terminator, both trees' path tables (little- and big-endian), both
trees' directories, the Rock Ridge continuation areas, then every file's data, each starting on a sector.

File data is copied in 1 MB chunks and never held whole. A file over 4 GiB is written as several extents of one
record each (the multi-extent flag, which level 3 allows)."""

from __future__ import annotations

import shutil
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import cancel
from ..errors import ConversionError
from ..safety import MARGIN, Refused, _size

SECTOR = 2048
MAX_EXTENT = 0xFFFFF800     # the largest extent a record holds (a multiple of the sector size)
CHUNK = 1 << 20
MAX_DIRS = 0xFFFF           # the path table numbers a directory's parent in 16 bits
FIRST_1900 = -2208988800

RRIP_ID = b"RRIP_1991A"
RRIP_DESCRIPTION = b"THE ROCK RIDGE INTERCHANGE PROTOCOL PROVIDES SUPPORT FOR POSIX FILE SYSTEM SEMANTICS"
RRIP_SOURCE = (b"PLEASE CONTACT DISC PUBLISHER FOR SPECIFICATION SOURCE.  SEE PUBLISHER IDENTIFIER IN PRIMARY "
               b"VOLUME DESCRIPTOR FOR CONTACT INFORMATION.")


@dataclass(eq=False)
class Node:
    """One file or folder to put on the disc: its name in each tree (ISO without the ";1"), the real name for
    Rock Ridge, and where its data is."""
    iso: str
    joliet: str
    rr: str
    path: Path
    is_dir: bool
    kids: list[Node] = field(default_factory=list)
    size: int = 0
    mtime: float = 0.0
    atime: float = 0.0
    start: int = 0


def both32(n: int) -> bytes:
    return struct.pack("<I", n) + struct.pack(">I", n)


def both16(n: int) -> bytes:
    return struct.pack("<H", n) + struct.pack(">H", n)


def _gmtime(ts: float) -> time.struct_time:
    try:
        return time.gmtime(max(ts, FIRST_1900))
    except (OverflowError, OSError, ValueError):
        return time.gmtime(0)


def date7(ts: float) -> bytes:
    t = _gmtime(ts)
    return bytes([min(t.tm_year - 1900, 255), t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, min(t.tm_sec, 59), 0])


def date17(ts: float) -> bytes:
    t = _gmtime(ts)
    clock = f"{t.tm_hour:02d}{t.tm_min:02d}{min(t.tm_sec, 59):02d}"
    return f"{min(t.tm_year, 9999):04d}{t.tm_mon:02d}{t.tm_mday:02d}{clock}00".encode() + b"\0"


def record(loc: int, size: int, flags: int, ident: bytes, sysuse: bytes, ts: float) -> bytes:
    """A directory record (ECMA-119 9.1): even length, the system use area after the identifier's pad byte."""
    rec = (b"\0\0" + both32(loc) + both32(size) + date7(ts) + bytes([flags, 0, 0]) + both16(1)
           + bytes([len(ident)]) + ident + (b"\0" if len(ident) % 2 == 0 else b"") + sysuse)
    if len(rec) % 2:
        rec += b"\0"
    if len(rec) > 255:
        raise ConversionError("A name is too long for an ISO")
    return bytes([len(rec)]) + rec[1:]


def pack_records(records: list[bytes]) -> bytes:
    """Records packed into sectors; none crosses a sector's end (the rest of that sector is zeros)."""
    out = bytearray()
    for r in records:
        if len(out) % SECTOR + len(r) > SECTOR:
            out += bytes(-len(out) % SECTOR)
        out += r
    out += bytes(-len(out) % SECTOR)
    return bytes(out)


def _text(s: str, n: int, joliet: bool) -> bytes:
    if joliet:
        raw = s.encode("utf-16-be")[:n]
        return raw + (b"\0 " * n)[:n - len(raw)]
    return s.encode("ascii")[:n].ljust(n, b" ")


class _Side:
    """The primary tree or the Joliet tree: its names, its order, its path table order."""

    def __init__(self, joliet: bool, root: Node):
        self.joliet = joliet
        self.sorted: dict[Node, list[Node]] = {}
        self.dirs: list[Node] = [root]
        self.parent: dict[Node, Node] = {root: root}
        parent_no = {root: 1}
        self.extent: dict[Node, tuple[int, int]] = {}  # directory -> (first sector, bytes)
        i = 0
        while i < len(self.dirs):  # breadth first: by level, then parent's number, then name (ECMA-119 9.4)
            d = self.dirs[i]
            self.sorted[d] = sorted(d.kids, key=self.key)
            for k in self.sorted[d]:
                if k.is_dir:
                    self.dirs.append(k)
                    parent_no[k] = i + 1
                    self.parent[k] = d
            i += 1
        if len(self.dirs) > MAX_DIRS:
            raise ConversionError(f"An ISO holds at most {MAX_DIRS:,} folders; this has {len(self.dirs):,}. "
                                  "Use zip or 7z")
        self.table_parent = parent_no  # a directory's number is its place in dirs, from 1

    def ident(self, n: Node) -> bytes:
        if self.joliet:
            return n.joliet.encode("utf-16-be")
        return n.iso.encode("ascii") + (b"" if n.is_dir else b";1")

    def key(self, n: Node):
        """ECMA-119 9.3: the name, then the extension, each padded with spaces; Joliet: its code units."""
        if self.joliet:
            raw = n.joliet.encode("utf-16-be")
            units = struct.unpack(f">{len(raw) // 2}H", raw)
            return units + (0x20,) * (70 - len(units))
        if n.is_dir:
            return n.iso.ljust(32), "".ljust(8)
        stem, _, ext = n.iso.rpartition(".")
        return stem.ljust(32), ext.ljust(8)

    def table(self, big: bool) -> bytes:
        pack = ">" if big else "<"
        out = bytearray()
        for d in self.dirs:
            ident = b"\0" if d is self.dirs[0] else self.ident(d)
            out += struct.pack(f"{pack}BBIH", len(ident), 0, self.extent[d][0], self.table_parent[d])
            out += ident + (b"\0" if len(ident) % 2 else b"")
        return bytes(out)


class _Plan:
    """The Rock Ridge entries of one record: those that fit in it, and those that go to a continuation area."""

    def __init__(self, inline: bytes, ce: bytes):
        self.inline, self.ce = inline, ce
        self.at = (0, 0)  # (sector, offset) of the continuation area


def _entries(node: Node, mode: str) -> list[bytes]:
    """Rock Ridge 1.09: SP (the root's "."), RR, PX, TF, NM (a real name), ER (the root's ".")."""
    links = 2 + sum(1 for k in node.kids if k.is_dir) if node.is_dir else 1
    flags = 0x81 | (0x08 if mode == "name" else 0)
    out = []
    if mode == "root":
        out.append(b"SP" + bytes([7, 1, 0xBE, 0xEF, 0]))
    out.append(b"RR" + bytes([5, 1, flags]))
    out.append(b"PX" + bytes([36, 1]) + both32(0o040755 if node.is_dir else 0o100644) + both32(links)
               + both32(0) + both32(0))
    out.append(b"TF" + bytes([19, 1, 0x06]) + date7(node.mtime) + date7(node.atime))
    if mode == "name":
        rest = node.rr.encode("utf-8")
        while True:
            cut = min(len(rest), 250)
            while cut < len(rest) and (rest[cut] & 0xC0) == 0x80:  # not inside a character
                cut -= 1
            part, rest = rest[:cut], rest[cut:]
            out.append(b"NM" + bytes([5 + len(part), 1, 1 if rest else 0]) + part)
            if not rest:
                break
    if mode == "root":
        body = bytes([len(RRIP_ID), len(RRIP_DESCRIPTION), len(RRIP_SOURCE), 1])
        out.append(b"ER" + bytes([8 + len(RRIP_ID) + len(RRIP_DESCRIPTION) + len(RRIP_SOURCE), 1]) + body
                   + RRIP_ID + RRIP_DESCRIPTION + RRIP_SOURCE)
    return out


def _split(entries: list[bytes], room: int) -> _Plan:
    """Whole entries in the record while they fit (leaving 28 bytes for a CE entry if more must follow)."""
    used = 0
    for i, e in enumerate(entries):
        if used + sum(len(x) for x in entries[i:]) <= room:
            return _Plan(b"".join(entries), b"")
        if used + len(e) + 28 > room:
            rest = b"".join(entries[i:])
            if len(rest) > SECTOR:
                raise ConversionError("A name is too long for an ISO")
            return _Plan(b"".join(entries[:i]), rest)
        used += len(e)
    return _Plan(b"".join(entries), b"")


class _Writer:
    def __init__(self, root: Node, volume: str):
        self.root, self.volume = root, volume
        self.iso, self.jol = _Side(False, root), _Side(True, root)
        self.plans: dict[tuple[Node, str], _Plan] = {}
        self.now = time.time()

    def plan(self, node: Node, mode: str, base: int) -> _Plan:
        key = (node, mode)
        if key not in self.plans:
            self.plans[key] = _split(_entries(node, mode), 254 - base)
        return self.plans[key]

    def sysuse(self, node: Node, mode: str, ident: bytes) -> bytes:
        base = 33 + len(ident) + (1 if len(ident) % 2 == 0 else 0)
        plan = self.plan(node, mode, base)
        if not plan.ce:
            return plan.inline
        return plan.inline + b"CE" + bytes([28, 1]) + both32(plan.at[0]) + both32(plan.at[1]) + both32(len(plan.ce))

    def dir_bytes(self, side: _Side, d: Node) -> list[bytes]:
        recs = []
        parent = side.parent[d]
        for ident, target in ((b"\0", d), (b"\1", parent)):
            sec, size = side.extent.get(target, (0, 0))
            mode = "root" if target is self.root and ident == b"\0" else "dot"
            su = b"" if side.joliet else self.sysuse(target, mode, ident)
            recs.append(record(sec, size, 2, ident, su, target.mtime))
        for k in side.sorted[d]:
            ident = side.ident(k)
            su = b"" if side.joliet else self.sysuse(k, "name", ident)
            if k.is_dir:
                sec, size = side.extent.get(k, (0, 0))
                recs.append(record(sec, size, 2, ident, su, k.mtime))
                continue
            count = max(1, -(-k.size // MAX_EXTENT))
            for i in range(count):
                length = min(MAX_EXTENT, k.size - i * MAX_EXTENT)
                recs.append(record(k.start + i * (MAX_EXTENT // SECTOR), length, 0x80 if i < count - 1 else 0,
                                   ident, su, k.mtime))
        return recs

    def descriptor(self, side: _Side, total: int, tables: tuple[int, int, int]) -> bytes:
        j = side.joliet
        d = bytearray(SECTOR)
        d[0:7] = bytes([2 if j else 1]) + b"CD001\1"
        d[8:40] = _text("", 32, j)
        d[40:72] = _text(self.volume[:16] if j else self.volume, 32, j)
        d[80:88] = both32(total)
        if j:
            d[88:91] = b"%/E"
        d[120:124] = both16(1)
        d[124:128] = both16(1)
        d[128:132] = both16(SECTOR)
        d[132:140] = both32(tables[0])
        d[140:144] = struct.pack("<I", tables[1])
        d[148:152] = struct.pack(">I", tables[2])
        sec, size = side.extent[self.root]
        d[156:190] = record(sec, size, 2, b"\0", b"", self.root.mtime)
        for at, n in ((190, 128), (318, 128), (446, 128), (574, 128), (702, 37), (739, 37), (776, 37)):
            d[at:at + n] = _text("", n, j)
        for at, ts in ((813, self.now), (830, self.now)):
            d[at:at + 17] = date17(ts)
        for at in (847, 864):
            d[at:at + 17] = b"0" * 16 + b"\0"
        d[881] = 1
        return bytes(d)

    def layout(self) -> tuple[int, list[Node], bytearray, tuple]:
        """Place everything; returns the sector count, the files in data order, the continuation areas' bytes and
        the path tables' (size, L sector, M sector) for the primary and the Joliet tree."""
        sec = 19
        tables = {}
        for side in (self.iso, self.jol):  # directory extents are not known yet, so only the sizes are
            for d in side.dirs:
                side.extent[d] = (0, 0)
            size = len(side.table(False))
            tables[side.joliet] = (size, sec, sec + -(-size // SECTOR))
            sec += 2 * -(-size // SECTOR)
        for side in (self.iso, self.jol):
            for d in side.dirs:
                n = len(pack_records(self.dir_bytes(side, d))) // SECTOR
                side.extent[d] = (sec, n * SECTOR)
                sec += n
        ce_start, off = sec, 0
        needs = [p for p in self.plans.values() if p.ce]
        end = ce_start
        for p in needs:
            if off + len(p.ce) > SECTOR:
                end, off = end + 1, 0
            p.at = (end, off)
            off += len(p.ce) + len(p.ce) % 2
        ce = bytearray()
        if needs:
            ce = bytearray((end - ce_start + 1) * SECTOR)
            for p in needs:
                pos = (p.at[0] - ce_start) * SECTOR + p.at[1]
                ce[pos:pos + len(p.ce)] = p.ce
            sec = end + 1
        files = []
        empty_at = self.iso.extent[self.root][0]
        for d in self.iso.dirs:
            for k in self.iso.sorted[d]:
                if not k.is_dir:
                    files.append(k)
                    k.start = sec if k.size else empty_at
                    sec += -(-k.size // SECTOR)
        if sec > 0xFFFFFFFF:
            raise ConversionError("An ISO holds at most 8 TB; use zip or 7z")
        return sec, files, ce, (tables[False], tables[True])


def _stat(node: Node) -> None:
    st = node.path.stat()
    node.mtime, node.atime = st.st_mtime, st.st_atime
    node.size = 0 if node.is_dir else st.st_size
    for k in node.kids:
        _stat(k)


def write(dst: Path, kids: list[Node], volume: str, when: Path) -> None:
    """An ISO at dst holding kids (names already made, see archives._write_iso) under one root; `when` dates it."""
    root = Node("", "", "", when, True, kids)
    _stat(root)
    w = _Writer(root, volume)
    total, files, ce, tables = w.layout()
    free = shutil.disk_usage(dst.parent).free - MARGIN
    if total * SECTOR > free:
        raise Refused(f"{dst.name} would be {_size(total * SECTOR)}, more than the {_size(free)} free on that drive")
    cancel.expect(total * SECTOR, "writing")
    try:
        with dst.open("wb") as out:
            def put(data: bytes) -> None:
                out.write(data)
                cancel.moved(len(data))

            put(bytes(16 * SECTOR))
            (iso_size, iso_l, iso_m), (jol_size, jol_l, jol_m) = tables
            put(w.descriptor(w.iso, total, (iso_size, iso_l, iso_m)))
            put(w.descriptor(w.jol, total, (jol_size, jol_l, jol_m)))
            put(b"\xff" + b"CD001\1" + bytes(SECTOR - 7))
            for side in (w.iso, w.jol):
                for big in (False, True):
                    table = side.table(big)
                    put(table + bytes(-len(table) % SECTOR))
            for side in (w.iso, w.jol):
                for d in side.dirs:
                    put(pack_records(w.dir_bytes(side, d)))
                    cancel.check()
            put(bytes(ce))
            for f in files:
                if not f.size:
                    continue
                with f.path.open("rb") as fin:
                    left = f.size
                    while left:
                        chunk = fin.read(min(CHUNK, left))
                        if not chunk:
                            raise ConversionError(f"{f.path.name} changed while the disc image was being written")
                        put(chunk)
                        left -= len(chunk)
                        cancel.check()
                put(bytes(-f.size % SECTOR))
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
