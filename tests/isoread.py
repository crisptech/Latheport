"""Reading ISO images back for the tests and the benchmark: packport's reader, pycdlib's reader (a second opinion,
a dev dependency only), the old writer (pycdlib's) for comparing, and a checker written from ECMA-119."""

import hashlib
import struct
from pathlib import Path

from latheport.converters import archives
from latheport.errors import ConversionError

SECTOR = 2048


class Hasher:
    """Takes pycdlib's output file object and keeps a sha256 instead of the bytes."""

    def __init__(self):
        self.h = hashlib.sha256()
        self.n = 0

    def write(self, data) -> int:
        self.h.update(data)
        self.n += len(data)
        return len(data)

    def flush(self) -> None:
        pass


def sha_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


# ---- the old writer (pycdlib), as it was in archives.py before isowrite

def pycdlib_write(src: Path, dst: Path) -> None:
    import pycdlib
    iso = pycdlib.PyCdlib()
    vol = archives.re.sub(r"[^A-Z0-9_]", "_", archives.strip_ext(src).upper())[:32] or "CDROM"
    iso.new(interchange_level=3, joliet=3, rock_ridge="1.09", vol_ident=vol)
    try:
        def add(path: Path, iso_dir: str, joliet_dir: str, depth: int) -> None:
            used_iso: set[str] = set()
            used_joliet: set[str] = set()
            for p in sorted(path.iterdir()) if path.is_dir() else [path]:
                is_dir = p.is_dir()
                iso_path = f"{iso_dir}/{archives._iso_name(p.name, used_iso, is_dir)}"
                joliet_path = f"{joliet_dir}/{archives._joliet_name(p.name, used_joliet)}"
                if is_dir:
                    if depth >= 7:
                        raise ConversionError(f"{p.name} is nested too deep for an ISO; use zip or 7z")
                    iso.add_directory(iso_path, rr_name=p.name, joliet_path=joliet_path)
                    add(p, iso_path, joliet_path, depth + 1)
                else:
                    iso.add_file(str(p), iso_path + ";1", rr_name=p.name, joliet_path=joliet_path)
        add(src, "", "", 0)
        iso.write(str(dst))
    finally:
        iso.close()


# ---- what the folder holds, and what each tree of the image should list

def expected(src: Path) -> dict[str, dict[str, tuple]]:
    """{tree: {path: (is_dir, size, sha256 or None)}} for tree rr (the real names), joliet and iso (the names the
    writer makes, ISO names without ';1' and without a trailing dot)."""
    out: dict[str, dict] = {"rr": {}, "joliet": {}, "iso": {}}

    def walk(path: Path, prefixes: dict[str, str]) -> None:
        used_iso: set[str] = set()
        used_jol: set[str] = set()
        for p in sorted(path.iterdir()) if path.is_dir() else [path]:
            is_dir = p.is_dir()
            names = {"rr": p.name, "joliet": archives._joliet_name(p.name, used_jol),
                     "iso": archives._iso_name(p.name, used_iso, is_dir).removesuffix(".")}
            sub = {t: prefixes[t] + names[t] for t in out}
            info = (True, 0, None) if is_dir else (False, p.stat().st_size, sha_of(p))
            for t, listing in out.items():
                listing[sub[t]] = info
            if is_dir:
                walk(p, {t: sub[t] + "/" for t in out})
    walk(src, {t: "" for t in out})
    return out


# ---- the two readers

def read_packport(path: Path, tree: str) -> tuple[dict, str]:
    """(listing of one tree, the tree packport picks by itself)."""
    import packport
    arc = packport.open(path)
    picked = arc.mode
    descs = {}
    for k in range(16, 24):
        d = arc.source.read_at(k * SECTOR, SECTOR)
        if d[0] == 1:
            descs["iso"] = d
        elif d[0] == 2:
            descs["joliet"] = d
        elif d[0] == 255:
            break
    arc.members = []
    arc._read_tree("iso" if tree == "rr" else tree, descs["joliet" if tree == "joliet" else "iso"])
    if tree == "rr":
        arc.mode = "rr"
        arc.members = []
        arc._read_tree("rr", descs["iso"])
    out = {}
    for m in arc.members:
        if m.is_dir:
            out[m.name] = (True, 0, None)
        else:
            h = hashlib.sha256()
            with arc.open_member(m) as s:
                while chunk := s.read(1 << 20):
                    h.update(chunk)
            out[m.name] = (False, m.size, h.hexdigest())
    arc.close()
    return out, picked


def try_pycdlib(path: Path, tree: str):
    """What pycdlib reads, or None when it refuses the image (a reader that stops has also found the fault)."""
    try:
        return read_pycdlib(path, tree)
    except Exception:  # noqa: BLE001
        return None


def read_pycdlib(path: Path, tree: str) -> dict:
    import pycdlib
    iso = pycdlib.PyCdlib()
    iso.open(str(path))
    kw = {"rr": "rr_path", "joliet": "joliet_path", "iso": "iso_path"}[tree]
    out = {}

    def name_of(rec) -> str:
        if tree == "rr":
            return rec.rock_ridge.name().decode("utf-8")
        raw = rec.file_identifier()
        text = raw.decode("utf-16-be") if tree == "joliet" else raw.decode("ascii")
        text = text.split(";", 1)[0] if tree == "iso" else text
        return text.removesuffix(".") if tree == "iso" else text

    def real(rec) -> str:  # the identifier as pycdlib wants it back in a path
        raw = rec.file_identifier()
        if tree == "rr":
            return rec.rock_ridge.name().decode("utf-8")
        return raw.decode("utf-16-be") if tree == "joliet" else raw.decode("ascii")

    def walk(p: str, shown: str) -> None:
        for rec in iso.list_children(**{kw: p or "/"}):
            if rec is None or rec.is_dot() or rec.is_dotdot():
                continue
            here, label = f"{p}/{real(rec)}", f"{shown}{name_of(rec)}"
            if rec.is_dir():
                out[label] = (True, 0, None)
                walk(here, label + "/")
            else:  # pycdlib folds a file's extents into its first record, so the size is what it hands back
                h = Hasher()
                iso.get_file_from_iso_fp(h, **{kw: here})
                out[label] = (False, h.n, h.h.hexdigest())
    try:
        walk("", "")
    finally:
        iso.close()
    return out


# ---- the checker, from ECMA-119

def _both(b: bytes, at: int, width: int, what: str, problems: list) -> int:
    fmt = {2: "H", 4: "I"}[width]
    little = struct.unpack_from("<" + fmt, b, at)[0]
    big = struct.unpack_from(">" + fmt, b, at + width)[0]
    if little != big:
        problems.append(f"{what}: both-endian fields differ ({little} and {big})")
    return little


def _pad_key(units: list[int], n: int) -> list[int]:
    return units + [0x20] * (n - len(units))


def check(path: Path) -> list[str]:
    """Problems found in an image (an empty list when it keeps to ECMA-119, Joliet, SUSP and RRIP as read here)."""
    data = path.read_bytes() if path.stat().st_size < (256 << 20) else None
    problems: list[str] = []
    if data is None:
        raise ValueError("check() is for small images")
    if len(data) % SECTOR:
        problems.append("size is not a whole number of sectors")
    if data[:16 * SECTOR] != bytes(16 * SECTOR):
        problems.append("system area is not zero")
    descs, k = [], 16
    while True:
        d = data[k * SECTOR:(k + 1) * SECTOR]
        if len(d) < SECTOR or d[1:6] != b"CD001" or d[6] != 1:
            problems.append(f"sector {k}: no volume descriptor")
            break
        descs.append(d)
        k += 1
        if d[0] == 255:
            break
    types = [d[0] for d in descs]
    if types[:1] != [1] or types[-1:] != [255] or types.count(1) != 1 or types.count(2) != 1:
        problems.append(f"descriptor types are {types}")
    total_sectors = len(data) // SECTOR
    claimed: list[tuple[int, int, str]] = []  # (first sector, sectors, what)
    for d in descs:
        if d[0] not in (1, 2):
            continue
        side = "joliet" if d[0] == 2 else "iso"
        if d[0] == 2 and d[88:91] != b"%/E":
            problems.append("joliet: escape sequence is not %/E")
        if _both(d, 80, 4, f"{side} volume size", problems) != total_sectors:
            problems.append(f"{side}: volume space size is not the image's size")
        for at, w, want in ((120, 2, 1), (124, 2, 1), (128, 2, SECTOR)):
            if _both(d, at, w, f"{side} field {at}", problems) != want:
                problems.append(f"{side}: field {at} is not {want}")
        pt_size = _both(d, 132, 4, f"{side} path table size", problems)
        l_loc, m_loc = struct.unpack_from("<I", d, 140)[0], struct.unpack_from(">I", d, 148)[0]
        if struct.unpack_from("<I", d, 144)[0] or struct.unpack_from(">I", d, 152)[0]:
            problems.append(f"{side}: optional path tables set")
        root = d[156:190]
        if root[0] != 34 or root[32] != 1 or root[33] != 0:
            problems.append(f"{side}: root record is malformed")
        dirs = _walk_side(data, root, side, total_sectors, claimed, problems)
        tables = []
        for name, loc, fmt in (("L", l_loc, "<"), ("M", m_loc, ">")):
            raw = data[loc * SECTOR:loc * SECTOR + pt_size]
            claimed.append((loc, -(-pt_size // SECTOR), f"{side} {name} path table"))
            if data[loc * SECTOR + pt_size:(loc + -(-pt_size // SECTOR)) * SECTOR].strip(b"\0"):
                problems.append(f"{side} {name} path table: padding is not zero")
            ents, i = [], 0
            while i + 8 <= len(raw):
                ln, _, ext, parent = struct.unpack_from(f"{fmt}BBIH", raw, i)
                ident = raw[i + 8:i + 8 + ln]
                ents.append((ext, parent, ident))
                i += 8 + ln + (ln % 2)
            if i != len(raw):
                problems.append(f"{side} {name} path table: size does not end on an entry")
            tables.append(ents)
        if tables[0] != tables[1]:
            problems.append(f"{side}: L and M path tables list different things")
        _check_table(tables[0], dirs, side, problems)
    claimed.sort()
    end = 19
    for first, n, what in claimed:
        if n and first < end:
            problems.append(f"{what} at sector {first} overlaps the one before it")
        if first + n > total_sectors:
            problems.append(f"{what} runs past the end of the image")
        end = max(end, first + n)
    return problems


def _walk_side(data, root, side, total, claimed, problems):
    """Walk one tree, checking every directory and record; returns {extent: (identifier, parent extent)}."""
    dirs: dict[int, tuple[bytes, int]] = {}
    root_ext = struct.unpack_from("<I", root, 2)[0]
    if side == "iso":
        sp = _susp(data, root_ext * SECTOR, problems, claimed, True)
        if not any(sig == b"SP" for sig, _ in sp):
            problems.append("rock ridge: no SP entry in the root's '.' record")
        if not any(sig == b"ER" for sig, _ in sp):
            problems.append("rock ridge: no ER entry for the root")
    todo = [(root_ext, struct.unpack_from("<I", root, 10)[0], b"\0", root_ext)]
    seen = set()
    while todo:
        ext, size, ident, parent = todo.pop(0)
        if ext in seen:
            problems.append(f"{side}: directory extent {ext} reached twice")
            continue
        seen.add(ext)
        dirs[ext] = (ident, parent)
        claimed.append((ext, size // SECTOR, f"{side} directory {ident!r}"))
        if size % SECTOR or not size:
            problems.append(f"{side}: directory size {size} is not whole sectors")
        raw = data[ext * SECTOR:ext * SECTOR + size]
        i, recs = 0, []
        while i < len(raw):
            ln = raw[i]
            if ln == 0:
                boundary = (i // SECTOR + 1) * SECTOR
                if any(raw[i:boundary]):
                    problems.append(f"{side}: bytes after the last record of a sector are not zero")
                i = boundary
                continue
            if ln % 2:
                problems.append(f"{side}: record length {ln} is odd")
            if i // SECTOR != (i + ln - 1) // SECTOR:
                problems.append(f"{side}: a record crosses a sector")
            recs.append(raw[i:i + ln])
            i += ln
        if len(recs) < 2 or recs[0][32:34] != b"\1\0" or recs[1][32:34] != b"\1\1":
            problems.append(f"{side}: directory does not start with '.' and '..'")
            continue
        prev = None
        for r in recs:
            loc = _both(r, 2, 4, f"{side} extent", problems)
            length = _both(r, 10, 4, f"{side} length", problems)
            _both(r, 28, 2, f"{side} volume sequence", problems)
            nlen = r[32]
            if 33 + nlen + (nlen + 1) % 2 > len(r):
                problems.append(f"{side}: identifier overruns its record")
                continue
            ident_r = r[33:33 + nlen]
            if (nlen + 1) % 2 and r[33 + nlen:34 + nlen] != b"\0":
                problems.append(f"{side}: pad byte is not zero")
            flags = r[25]
            if flags & 0x7D:
                problems.append(f"{side}: unexpected flag bits {flags:#x}")
            if ident_r in (b"\0", b"\1"):
                continue
            if side == "iso":
                _check_iso_id(ident_r, bool(flags & 2), problems)
            elif nlen % 2:
                problems.append("joliet: identifier length is odd")
            key = _sort_key(ident_r, side)
            if prev is not None and key < prev:
                problems.append(f"{side}: records out of order at {ident_r!r}")
            prev = key
            if flags & 2:
                if loc * SECTOR + length > len(data):
                    problems.append(f"{side}: directory extent past the volume")
                todo.append((loc, length, ident_r, ext))
            elif length:
                n = -(-length // SECTOR)  # the two trees share a file's extent
                if not any(c[0] == loc and c[1] == n for c in claimed):
                    claimed.append((loc, n, f"file {ident_r!r}"))
            if side == "iso":
                _susp_area(data, r[33 + nlen + (1 - nlen % 2):], problems, claimed)
    return dirs


def _check_iso_id(ident: bytes, is_dir: bool, problems: list) -> None:
    text = ident.decode("ascii", "replace")
    if is_dir:
        ok = 0 < len(text) <= 31 and all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for c in text)
    else:
        name, _, ver = text.partition(";")
        stem, dot, ext = name.partition(".")
        ok = (ver == "1" and dot == "." and len(name) <= 30
              and all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for c in stem + ext))
    if not ok:
        problems.append(f"iso: identifier {text!r} is not a level 3 name")


def _sort_key(ident: bytes, side: str):
    if side == "joliet":
        units = list(struct.unpack(f">{len(ident) // 2}H", ident[:len(ident) // 2 * 2]))
        return _pad_key(units, 70)
    name, _, ver = ident.decode("ascii", "replace").partition(";")
    stem, _, ext = name.partition(".")
    return stem.ljust(32), ext.ljust(8), -int(ver or 0)


def _check_table(entries, dirs, side, problems):
    by_ext = {e: i + 1 for i, (e, _, _) in enumerate(entries)}
    if sorted(by_ext) != sorted(dirs):
        problems.append(f"{side} path table does not list the tree's directories")
        return
    levels = {}
    for n, (ext, parent, ident) in enumerate(entries, 1):
        if n == 1:
            levels[n] = 1
            if parent != 1 or ident != b"\0":
                problems.append(f"{side} path table: root entry is wrong")
            continue
        if not 1 <= parent < n:
            problems.append(f"{side} path table: entry {n} has parent {parent}")
            continue
        levels[n] = levels[parent] + 1
        if dirs[ext][1] != entries[parent - 1][0]:
            problems.append(f"{side} path table: entry {n}'s parent is not its directory's parent")
    prev = None
    for n, (ext, parent, ident) in enumerate(entries, 1):
        if n == 1 or n not in levels:
            continue
        key = (levels[n], parent, ident.decode("ascii").ljust(32) if side == "iso" else _sort_key(ident, side))
        if prev is not None and key < prev:
            problems.append(f"{side} path table: entry {n} is out of order")
        prev = key
    if max(levels.values(), default=1) > 8 and side == "iso":
        problems.append("iso: more than 8 levels")


def _susp(data, at, problems, claimed, root):
    """The entries in the system use area of the first record at `at` (the root's '.'), CE areas followed."""
    r = data[at:at + data[at]]
    nlen = r[32]
    return _susp_area(data, r[33 + nlen + (0 if nlen % 2 else 1):], problems, claimed)


def _susp_area(data, area, problems, claimed, depth=0):
    out = []
    i = 0
    while i + 4 <= len(area):
        sig, ln, ver = area[i:i + 2], area[i + 2], area[i + 3]
        if ln < 4 or i + ln > len(area):
            if any(area[i:]):
                problems.append(f"susp: entry {sig!r} has length {ln}")
            break
        body = area[i + 4:i + ln]
        out.append((sig, body))
        want = {b"SP": 7, b"CE": 28, b"RR": 5, b"PX": 36}.get(sig)
        if want and ln != want:
            problems.append(f"susp: {sig!r} length {ln}, expected {want}")
        if ver != 1:
            problems.append(f"susp: {sig!r} version {ver}")
        if sig == b"CE":
            blk, off, size = (struct.unpack_from("<I", body, p)[0] for p in (0, 8, 16))
            if off + size > SECTOR or depth > 3:
                problems.append("susp: a continuation area crosses its sector")
            else:
                out += _susp_area(data, data[blk * SECTOR + off:blk * SECTOR + off + size], problems, claimed, depth + 1)
                if (blk, 1, "ce") not in claimed:
                    claimed.append((blk, 1, "ce"))
        if sig == b"TF":
            flags = body[0]
            n = (flags & 0x7F).bit_count()
            if ln != 5 + n * (17 if flags & 0x80 else 7):
                problems.append("susp: TF length does not match its flags")
        i += ln
    return out
