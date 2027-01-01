"""Photoshop PSD and PSB files as plain data: read, change, write back without losing what isn't understood.

Written from Adobe's published "Photoshop File Formats Specification" only.

- `read` opens a file lazily: it reads the header, the resources and every layer record, and for each channel only
  remembers where its bytes are (offset, length, compression). Pixels are decoded when `Channel.pixels()` (or
  `Merged.pixels()`) is asked for, so opening a very large file costs a few reads.
- Everything the reader doesn't understand stays as raw `Block`s (adjustment layers, text, smart objects, effects,
  the document's own tagged blocks), in order, so `write` puts it back. A channel that was not changed is copied as the
  compressed bytes it was read as, never decoded and encoded again.
- Channels are raw, PackBits (RLE), ZIP and ZIP with prediction at 1, 8, 16 and 32 bits. In memory a plane is a native
  numpy array: uint8, uint16 or float32 (1-bit planes are uint8 holding 0 or 1). PackBits is decoded by Pillow's own
  "packbits" decoder (one call per plane) and encoded with numpy over blocks of rows.
- Every length and count read is checked against what is left of its section before anything is allocated, and a
  plane may not expand past what its compressed bytes can hold, so a small hostile file can't ask for a big
  allocation. Every failure is a `PsdError` (a ValueError).
- `write` puts the file together in a temporary file beside the target and replaces the target when it is whole.
"""

from __future__ import annotations

import contextlib
import io
import os
import struct
import tempfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

import numpy as np
from PIL import Image

try:  # pixport's compiled PackBits; without it NumPy and Pillow do the work, slower
    import pixport_native as _fast
    from pixport.errors import PixportError
    _fast = _fast if hasattr(_fast, "packbits_pack") else None
except ImportError:
    _fast, PixportError = None, ValueError

_open = open  # tests count what is read by swapping this

RAW, RLE, ZIP, ZIP_PREDICTED = 0, 1, 2, 3
BITMAP, GRAYSCALE, INDEXED, RGB, CMYK, MULTICHANNEL, DUOTONE, LAB = 0, 1, 2, 3, 4, 7, 8, 9
ICC_PROFILE, RESOLUTION_INFO = 1039, 1005
MAX_PSD, MAX_PSB = 30000, 300000

_MODES = (0, 1, 2, 3, 4, 7, 8, 9)
_RES_SIGS = (b"8BIM", b"MeSa", b"PHUT", b"AgHg", b"DCSR")
_LONG_KEYS = frozenset((b"LMsk", b"Lr16", b"Lr32", b"Layr", b"Mt16", b"Mt32", b"Mtrn", b"Alph", b"FMsk", b"lnk2",
                        b"FEid", b"FXid", b"PxSD"))
_HOLDERS = (b"Lr16", b"Lr32", b"Layr")  # blocks that hold the layer info of a document
_ADJUSTMENTS = frozenset((b"CgEd", b"brit", b"levl", b"curv", b"expA", b"vibA", b"hue ", b"hue2", b"blnc", b"blwh", b"phfl",
                          b"mixr", b"clrL", b"nvrt", b"post", b"thrs", b"grdm", b"selc"))
_FILLS = frozenset((b"SoCo", b"GdFl", b"PtFl"))
_SMART = frozenset((b"SoLd", b"SoLE", b"PlLd", b"plLd", b"lnk2", b"lnk3", b"lnkD"))
_SHAPE = frozenset((b"vmsk", b"vsms", b"vogk", b"vstk", b"vscg"))
_TEXT = frozenset((b"TySh", b"tySh"))
_NAME_LIMIT = 31  # the layer record's own (Pascal) name holds this many bytes; `luni` holds the whole name


class PsdError(ValueError):
    """A file that isn't a readable PSD or PSB (a short plain sentence says what is wrong)."""


# ---------------------------------------------------------------- where the bytes are

class _Source:
    """A file (or bytes) that channel data is read from later. A file that changed since it was opened is refused,
    because the remembered offsets would point at other bytes."""

    def __init__(self, path: str | os.PathLike[str] | None = None, data: bytes | None = None):
        self.data = data
        self.path = None if path is None else os.fspath(path)
        if data is not None:
            self.size = len(data)
            self.stamp = None
        else:
            st = os.stat(self.path)
            self.size = st.st_size
            self.stamp = (st.st_size, st.st_mtime_ns)

    def open(self):
        if self.data is not None:
            return io.BytesIO(self.data)
        st = os.stat(self.path)
        if (st.st_size, st.st_mtime_ns) != self.stamp:
            raise PsdError("the file changed after it was opened")
        return _open(self.path, "rb")

    def read(self, offset: int, length: int) -> bytes:
        with self.open() as f:
            f.seek(offset)
            out = f.read(length)
        if len(out) != length:
            raise PsdError("the file ends early")
        return out


@dataclass(frozen=True, eq=False)
class Payload:
    """A run of bytes in a source file, not read yet."""
    source: _Source
    offset: int
    length: int

    def read(self) -> bytes:
        return self.source.read(self.offset, self.length)

    def sub(self, start: int, length: int) -> Payload:
        return Payload(self.source, self.offset + start, length)


class _Stream:
    """A bounded cursor on a file or BytesIO: no read goes past `end`."""
    __slots__ = ("end", "f", "pos")

    def __init__(self, f, pos: int, end: int):
        self.f, self.pos, self.end = f, pos, end

    def left(self) -> int:
        return self.end - self.pos

    def take(self, n: int, what: str = "a field") -> bytes:
        if n < 0 or n > self.end - self.pos:
            raise PsdError(f"{what} runs past the end of its section")
        self.f.seek(self.pos)
        out = self.f.read(n)
        if len(out) != n:
            raise PsdError("the file ends early")
        self.pos += n
        return out

    def num(self, fmt: str, what: str = "a field"):
        return struct.unpack(">" + fmt, self.take(struct.calcsize(">" + fmt), what))[0]

    def skip(self, n: int, what: str = "a field") -> None:
        if n < 0 or n > self.end - self.pos:
            raise PsdError(f"{what} runs past the end of its section")
        self.pos += n

    def sub(self, n: int, what: str) -> _Stream:
        if n < 0 or n > self.end - self.pos:
            raise PsdError(f"{what} runs past the end of its section")
        out = _Stream(self.f, self.pos, self.pos + n)
        self.pos += n
        return out


# ---------------------------------------------------------------- pixels

def _row_bytes(width: int, depth: int) -> int:
    return (width + 7) // 8 if depth == 1 else width * depth // 8


_DTYPES = {1: np.uint8, 8: np.uint8, 16: np.uint16, 32: np.float32}


def _packbits_decode(data: bytes, total: int) -> np.ndarray:
    try:
        im = Image.frombytes("L", (total, 1), data, "packbits", "L")
    except (ValueError, OSError, SyntaxError) as e:
        raise PsdError("a compressed row is damaged") from e
    return np.frombuffer(im.tobytes(), np.uint8)


def _rle_decode(counts: np.ndarray, data: bytes, rb: int, h: int) -> np.ndarray:
    """(h, rb) bytes from the row byte counts and the PackBits rows that follow them."""
    total = int(counts.sum(dtype=np.uint64))
    if total > len(data):
        raise PsdError("the compressed rows run past the end of their data")
    if rb and (counts.astype(np.uint64) * 64 < rb).any():
        raise PsdError("a compressed row is too short for its width")
    step = max(1, (1 << 27) // max(rb, 1))  # rows per call, so one call never builds more than 128 MB
    if h <= step:
        return _packbits_decode(data[:total], h * rb).reshape(h, rb)
    cum = np.concatenate(([0], np.cumsum(counts, dtype=np.uint64))).astype(np.int64)
    out = np.empty((h, rb), np.uint8)
    for r in range(0, h, step):
        r2 = min(h, r + step)
        out[r:r2] = _packbits_decode(data[cum[r]:cum[r2]], (r2 - r) * rb).reshape(r2 - r, rb)
    return out


def _unpredict(rows: np.ndarray, w: int, depth: int) -> np.ndarray:
    """Undo the prediction of ZIP with prediction on (h, rb) bytes; returns the (h, rb) bytes."""
    h = rows.shape[0]
    if depth == 8:
        return np.cumsum(rows, axis=1, dtype=np.uint8)
    if depth == 16:
        words = np.cumsum(rows.view(">u2").astype(np.uint16), axis=1, dtype=np.uint16)
        return words.astype(">u2").view(np.uint8).reshape(h, 2 * w)
    if depth == 32:  # bytes of a row are stored as four planes (all first bytes, then all second ...) then delta coded
        planes = np.cumsum(rows, axis=1, dtype=np.uint8).reshape(h, 4, w)
        return np.ascontiguousarray(planes.transpose(0, 2, 1)).reshape(h, 4 * w)
    return rows


def _predict(rows: np.ndarray, w: int, depth: int) -> np.ndarray:
    h = rows.shape[0]
    if depth == 8:
        src = rows
    elif depth == 16:
        src = rows.view(">u2").astype(np.uint16)
    elif depth == 32:
        src = np.ascontiguousarray(rows.reshape(h, w, 4).transpose(0, 2, 1)).reshape(h, 4 * w)
    else:
        return rows
    out = src.copy()
    out[:, 1:] = src[:, 1:] - src[:, :-1]
    return out.astype(">u2").view(np.uint8).reshape(h, 2 * w) if depth == 16 else out


def _to_array(rows: np.ndarray, w: int, depth: int) -> np.ndarray:
    h = rows.shape[0]
    if depth == 1:
        return np.unpackbits(rows, axis=1)[:, :w].copy() if w else np.zeros((h, 0), np.uint8)
    if depth == 8:
        return rows.copy()
    if depth == 16:
        return rows.view(">u2").astype(np.uint16).reshape(h, w)
    return rows.view(">u4").astype(np.uint32).view(np.float32).reshape(h, w)


def _to_rows(arr: np.ndarray, depth: int) -> np.ndarray:
    h, w = arr.shape
    if depth == 1:
        return np.packbits(arr != 0, axis=1) if w else np.zeros((h, 0), np.uint8)
    arr = np.ascontiguousarray(arr)
    if depth == 8:
        return arr
    if depth == 16:
        return arr.astype(">u2").view(np.uint8).reshape(h, 2 * w)
    return arr.view(np.uint32).astype(">u4").view(np.uint8).reshape(h, 4 * w)


def _inflate(data: bytes, expected: int) -> bytes:
    if expected > 1032 * len(data) + 1024:  # deflate can't expand more than about 1032 to 1
        raise PsdError("a compressed plane is too short for its size")
    d = zlib.decompressobj()
    try:
        out = d.decompress(data, expected)
    except zlib.error as e:
        raise PsdError("a ZIP plane is damaged") from e
    if len(out) != expected:
        raise PsdError("a ZIP plane holds less than its size")
    return out


def _decode_plane(payload: bytes, comp: int, w: int, h: int, depth: int, psb: bool) -> np.ndarray:
    rb = _row_bytes(w, depth)
    if not h * rb:
        return np.zeros((h, w), _DTYPES[depth])
    if comp == RAW:
        if len(payload) < h * rb:
            raise PsdError("a raw plane is shorter than its size")
        rows = np.frombuffer(payload, np.uint8, h * rb).reshape(h, rb)
    elif comp == RLE:
        cb = 4 if psb else 2
        if h * cb > len(payload):
            raise PsdError("the row byte counts run past the end of their data")
        if _fast is not None:
            with contextlib.suppress(PixportError):  # damaged, or packed across its rows: read below as one run of bytes
                rows = _fast.packbits_unpack(payload, rb, h, psb)
                return rows if depth == 8 else _to_array(rows, w, depth)
        counts = np.frombuffer(payload, ">u4" if psb else ">u2", h)
        rows = _rle_decode(counts, payload[h * cb:], rb, h)
    elif comp in (ZIP, ZIP_PREDICTED):
        rows = np.frombuffer(_inflate(payload, h * rb), np.uint8).reshape(h, rb)
        if comp == ZIP_PREDICTED:
            rows = _unpredict(rows, w, depth)
    else:
        raise PsdError(f"compression {comp} isn't one the format has")
    return _to_array(rows, w, depth)


class _TooWide(Exception):
    """A row's compressed size doesn't fit the PSD row byte count (2 bytes)."""


def _packbits_rows(rows: np.ndarray) -> tuple[np.ndarray, bytes]:
    """PackBits of each row of (h, rb) bytes: (compressed size of every row, all the compressed bytes).

    Per block of rows: the bytes are cut into runs of equal bytes (never across a row); a run of 3 or more is a
    repeat item, other runs next to each other in a row make one literal item; an item is cut into chunks of at most
    128 bytes. Chunks, not bytes, get their header and place in the output (cumulative sums), and the literal bytes
    are moved in one masked assignment, so nothing loops over bytes."""
    h, rb = rows.shape
    counts = np.empty(h, np.int64)
    parts = []
    step = max(1, (1 << 20) // rb)
    for r in range(0, h, step):
        blk = rows[r:r + step]
        n = blk.size
        b = blk.reshape(-1)
        new_run = np.empty(n, bool)
        new_run[0] = True
        np.not_equal(b[1:], b[:-1], out=new_run[1:])
        new_run[::rb] = True
        starts = np.flatnonzero(new_run)
        lens = np.diff(starts, append=n)
        isrep = lens >= 3
        prev = np.empty(len(starts), bool)
        prev[0] = False
        prev[1:] = isrep[:-1]
        item_run = np.flatnonzero((starts % rb == 0) | isrep | (isrep != prev))
        ilen = np.add.reduceat(lens, item_run)
        irep = isrep[item_run]
        isrc = starts[item_run]
        nch = (ilen + 127) >> 7
        total = int(nch.sum())
        first = np.cumsum(nch) - nch
        citem = np.repeat(np.arange(len(item_run)), nch)
        ck = (np.arange(total) - first[citem]) << 7
        clen = np.minimum(128, ilen[citem] - ck)
        csrc = isrc[citem] + ck
        crep = irep[citem]
        csize = np.where(crep, 2, 1 + clen)
        cend = np.cumsum(csize)
        cpos = cend - csize
        out = np.empty(int(cend[-1]), np.uint8)
        out[cpos] = np.where(crep, (1 - clen) & 255, clen - 1)
        repos = cpos[crep] + 1
        out[repos] = b[csrc[crep]]
        slot = np.ones(len(out), bool)
        slot[cpos] = False
        slot[repos] = False
        out[slot] = b[np.repeat(~isrep, lens)]
        counts[r:r + step] = np.bincount(csrc // rb, weights=csize, minlength=len(blk)).astype(np.int64)
        parts.append(out.tobytes())
    return counts, b"".join(parts)


def _packed(rows: np.ndarray, psb: bool) -> bytes:
    """The row counts and the PackBits rows of (h, rb) bytes. _TooWide when a count doesn't fit."""
    if _fast is not None:
        got = _fast.packbits_pack(rows.tobytes(), rows.shape[1], psb)
        if got is None:
            raise _TooWide
        return got
    counts, data = _packbits_rows(rows)
    if not psb and int(counts.max()) > 0xFFFF:
        raise _TooWide
    return counts.astype(">u4" if psb else ">u2").tobytes() + data


def _encode_plane(arr: np.ndarray, comp: int, depth: int, psb: bool, level: int = 6) -> bytes:
    """What a channel holds after its compression code: row counts and PackBits rows, or raw, or a ZIP stream."""
    h, w = arr.shape
    rows = _to_rows(arr, depth)
    if not rows.size:
        return b"\0" * (h * (4 if psb else 2)) if comp == RLE else b""
    if comp == RAW:
        return rows.tobytes()
    if comp == RLE:
        return _packed(rows, psb)
    if comp in (ZIP, ZIP_PREDICTED):
        return zlib.compress((_predict(rows, w, depth) if comp == ZIP_PREDICTED else rows).tobytes(), level)
    raise ValueError(f"compression {comp} isn't one the format has")


def _check_array(arr: np.ndarray, w: int, h: int, depth: int) -> np.ndarray:
    arr = np.asarray(arr)
    if arr.shape != (h, w):
        raise ValueError(f"pixels are {arr.shape[::-1]} but the plane is {(w, h)}")
    if arr.dtype != _DTYPES[depth]:
        raise ValueError(f"{depth}-bit planes hold {np.dtype(_DTYPES[depth])}, not {arr.dtype}")
    return arr


def _same(a: np.ndarray, b: np.ndarray) -> bool:
    """Equal planes; float planes equal by bits, so NaNs match themselves."""
    if a.shape != b.shape:
        return False
    if a.dtype == np.float32:
        return bool(np.array_equal(a.view(np.uint32), b.view(np.uint32)))
    return bool(np.array_equal(a, b))


# ---------------------------------------------------------------- the data model

class Rect(NamedTuple):
    top: int
    left: int
    bottom: int
    right: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


class Block(NamedTuple):
    """A tagged block (key, raw data) the reader doesn't take apart."""
    key: bytes
    data: bytes
    sig: bytes = b"8BIM"


class Resource(NamedTuple):
    """An image resource: id, Pascal name, raw data."""
    id: int
    name: str
    data: bytes
    sig: bytes = b"8BIM"


@dataclass(frozen=True)
class Resolution:
    """Resolution info (resource 1005): pixels per inch (unit 1) or per cm (unit 2), and the units to show sizes in."""
    h: float
    v: float
    h_unit: int = 1
    v_unit: int = 1
    width_unit: int = 1
    height_unit: int = 1

    def pack(self) -> bytes:
        return struct.pack(">IHHIHH", round(self.h * 65536), self.h_unit, self.width_unit, round(self.v * 65536),
                           self.v_unit, self.height_unit)

    @staticmethod
    def unpack(data: bytes) -> Resolution:
        h, hu, wu, v, vu, tu = struct.unpack(">IHHIHH", data[:16])
        return Resolution(h / 65536, v / 65536, hu, vu, wu, tu)


@dataclass(frozen=True, eq=False)
class Channel:
    """One plane of a layer or a mask: `id` is 0.. for colours, -1 transparency, -2 layer mask, -3 real mask.
    Holds its compressed bytes where they were read (decoded by `pixels`) or, once changed, an array."""
    id: int
    width: int
    height: int
    depth: int
    compression: int = RLE
    payload: Payload | None = None
    array: np.ndarray | None = None
    psb: bool = False  # the row byte counts of RLE data are 4 bytes wide

    def pixels(self) -> np.ndarray:
        """(height, width): uint8, uint16 or float32 (1-bit: uint8 of 0 and 1). A new array each time."""
        if self.array is not None:
            return self.array.copy()
        if self.payload is None:
            return np.zeros((self.height, self.width), _DTYPES[self.depth])
        return _decode_plane(self.payload.read(), self.compression, self.width, self.height, self.depth, self.psb)

    def with_pixels(self, arr: np.ndarray, compression: int = RLE) -> Channel:
        arr = _check_array(arr, self.width, self.height, self.depth)
        return replace(self, array=arr.copy(), payload=None, compression=compression)

    def __eq__(self, other) -> bool:
        return (isinstance(other, Channel) and (self.id, self.width, self.height, self.depth)
                == (other.id, other.width, other.height, other.depth) and _same(self.pixels(), other.pixels()))

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, eq=False)
class Merged:
    """The flattened picture at the end of the file: all planes, one compression."""
    width: int
    height: int
    depth: int
    channels: int
    compression: int = RLE
    payload: Payload | None = None
    array: np.ndarray | None = None  # (channels, height, width)
    psb: bool = False

    def _rb(self) -> int:
        return _row_bytes(self.width, self.depth)

    def plane(self, i: int) -> np.ndarray:
        """Plane i as (height, width). RAW and RLE data decode only that plane; ZIP decodes all."""
        if not 0 <= i < self.channels:
            raise IndexError(i)
        if self.array is not None:
            return self.array[i].copy()
        w, h, rb = self.width, self.height, self._rb()
        if self.payload is None or not h * rb:
            return np.zeros((h, w), _DTYPES[self.depth])
        if self.compression == RAW:
            return _decode_plane(self.payload.sub(i * h * rb, h * rb).read(), RAW, w, h, self.depth, self.psb)
        if self.compression == RLE:
            cb = 4 if self.psb else 2
            table = self.channels * h * cb
            if table > self.payload.length:
                raise PsdError("the row byte counts run past the end of their data")
            counts = np.frombuffer(self.payload.sub(0, table).read(), ">u4" if self.psb else ">u2")
            counts = counts.reshape(self.channels, h)
            before = int(counts[:i].sum(dtype=np.uint64))
            mine = int(counts[i].sum(dtype=np.uint64))
            if table + before + mine > self.payload.length:
                raise PsdError("the compressed rows run past the end of their data")
            data = self.payload.sub(table + before, mine).read()
            return _decode_plane(counts[i].tobytes() + data, RLE, w, h, self.depth, self.psb)
        return self.pixels()[i]

    def pixels(self) -> np.ndarray:
        """(channels, height, width)."""
        if self.array is not None:
            return self.array.copy()
        w, h, rb = self.width, self.height, self._rb()
        if self.payload is None or not h * rb * self.channels:
            return np.zeros((self.channels, h, w), _DTYPES[self.depth])
        if self.compression in (ZIP, ZIP_PREDICTED):
            raw = np.frombuffer(_inflate(self.payload.read(), self.channels * h * rb), np.uint8)
            out = np.empty((self.channels, h, w), _DTYPES[self.depth])
            for i in range(self.channels):
                rows = raw[i * h * rb:(i + 1) * h * rb].reshape(h, rb)
                if self.compression == ZIP_PREDICTED:
                    rows = _unpredict(rows, w, self.depth)
                out[i] = _to_array(rows, w, self.depth)
            return out
        return np.stack([self.plane(i) for i in range(self.channels)])

    def with_pixels(self, arr: np.ndarray, compression: int = RLE) -> Merged:
        arr = np.asarray(arr)
        if arr.shape != (self.channels, self.height, self.width):
            raise ValueError(f"pixels are {arr.shape} but the merged image is "
                             f"{(self.channels, self.height, self.width)}")
        if arr.dtype != _DTYPES[self.depth]:
            raise ValueError(f"{self.depth}-bit planes hold {np.dtype(_DTYPES[self.depth])}, not {arr.dtype}")
        return replace(self, array=arr.copy(), payload=None, compression=compression)

    def __eq__(self, other) -> bool:
        return (isinstance(other, Merged) and (self.width, self.height, self.depth, self.channels)
                == (other.width, other.height, other.depth, other.channels)
                and _same(self.pixels(), other.pixels()))

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True)
class Mask:
    """A layer mask: rectangle, colour outside it, flags (bit 0 position relative to layer, 1 disabled, 3 from
    rendering, 4 parameters follow), and the parameters when there are some (density 0..255, feather in pixels)."""
    rect: Rect
    default_color: int = 0
    flags: int = 0
    density: int | None = None
    feather: float | None = None
    vector_density: int | None = None
    vector_feather: float | None = None


@dataclass(frozen=True)
class LayerMasks:
    """The user mask (channel -2) and, when there is a vector mask too, the real user mask (channel -3); `tail` keeps
    padding or bytes the reader has no field for."""
    user: Mask
    real: Mask | None = None
    tail: bytes = b""


@dataclass(frozen=True)
class Group:
    """The section divider (`lsct`, or `lsdk`): kind 0 any other layer, 1 open folder, 2 closed folder, 3 the divider
    that ends a folder (it sits below the folder's contents). `blend` is the folder's own blend key, `subtype` 0 normal
    or 1 scene group."""
    kind: int
    blend: bytes | None = None
    subtype: int | None = None
    tag: bytes = b"lsct"

    @property
    def is_start(self) -> bool:
        return self.kind in (1, 2)

    @property
    def is_end(self) -> bool:
        return self.kind == 3

    def pack(self) -> bytes:
        out = struct.pack(">I", self.kind)
        if self.blend is not None or self.subtype is not None:
            out += b"8BIM" + (self.blend or b"pass")
        if self.subtype is not None:
            out += struct.pack(">I", self.subtype)
        return out


@dataclass(frozen=True)
class Layer:
    """One layer record with its channels. `blocks` are the additional layer blocks nothing here takes apart, in the
    order they were read; the name (`luni`), fill opacity (`iOpa`) and the section divider are fields instead."""
    name: str
    rect: Rect = field(default_factory=lambda: Rect(0, 0, 0, 0))
    channels: tuple[Channel, ...] = ()
    blend: bytes = b"norm"
    opacity: int = 255
    fill_opacity: int = 255
    clipping: bool = False
    visible: bool = True
    transparency_protected: bool = False
    extra_flags: int = 0  # the other bits of the flags byte
    masks: LayerMasks | None = None
    blending_ranges: bytes = b""
    group: Group | None = None
    blocks: tuple[Block, ...] = ()
    tail: bytes = b""  # bytes after the last block that aren't one
    legacy_name: bytes | None = field(default=None, compare=False)
    lifted_at: tuple[tuple[int, bytes], ...] = field(default=(), compare=False)  # where luni, iOpa, lsct stood

    def channel(self, id: int) -> Channel | None:
        return next((c for c in self.channels if c.id == id), None)

    def block(self, key: bytes) -> Block | None:
        return next((b for b in self.blocks if b.key == key), None)

    @property
    def kind(self) -> str:
        """"pixels", "group_start", "group_end", "adjustment:<key>", "text", "shape" or "smart_object"."""
        if self.group is not None:
            if self.group.is_start:
                return "group_start"
            if self.group.is_end:
                return "group_end"
        keys = {b.key for b in self.blocks}
        if keys & _SMART:
            return "smart_object"
        if keys & _TEXT:
            return "text"
        adj = sorted(keys & _ADJUSTMENTS)
        if adj:
            return "adjustment:" + adj[0].decode("latin-1").strip()
        fill = sorted(keys & _FILLS)
        if keys & _SHAPE:
            return "shape"
        if fill:
            return "adjustment:" + fill[0].decode("latin-1")
        return "pixels"


@dataclass(frozen=True)
class Document:
    width: int
    height: int
    depth: int
    mode: int
    channels: int
    version: int = 1  # 1 PSD, 2 PSB
    resources: tuple[Resource, ...] = ()
    color_mode_data: bytes = b""
    global_mask: bytes = b""
    blocks: tuple[Block, ...] = ()
    merged: Merged | None = None
    layers: tuple[Layer, ...] = ()  # bottom to top
    merged_transparency: bool = False  # the first alpha channel of the merged image is its transparency
    tail: bytes = b""
    layer_holder: bytes = field(default=b"", compare=False)  # block the layers were read from (Lr16, Lr32, Layr)

    def resource(self, id: int) -> Resource | None:
        return next((r for r in self.resources if r.id == id), None)

    def with_resource(self, id: int, data: bytes | None, name: str = "") -> Document:
        """The document with resource `id` set to `data` (in place if it is there, else last), or removed if None."""
        out, done = [], False
        for r in self.resources:
            if r.id != id:
                out.append(r)
            elif data is not None and not done:
                out.append(r._replace(data=data))
                done = True
        if data is not None and not done:
            out.append(Resource(id, name, data))
        return replace(self, resources=tuple(out))

    @property
    def icc_profile(self) -> bytes | None:
        r = self.resource(ICC_PROFILE)
        return None if r is None else r.data

    def with_icc_profile(self, profile: bytes | None) -> Document:
        return self.with_resource(ICC_PROFILE, profile)

    @property
    def resolution(self) -> Resolution | None:
        r = self.resource(RESOLUTION_INFO)
        if r is None or len(r.data) < 16:
            return None
        return Resolution.unpack(r.data)

    def with_resolution(self, res: Resolution | None) -> Document:
        return self.with_resource(RESOLUTION_INFO, None if res is None else res.pack())


class Node(NamedTuple):
    """A layer in a tree: `children` is None for a plain layer, a tuple (bottom to top) for a group, whose own record
    is `layer` and whose closing divider record is `end`."""
    layer: Layer
    children: tuple[Node, ...] | None = None
    end: Layer | None = None

    @property
    def is_group(self) -> bool:
        return self.children is not None


def tree(layers: Iterable[Layer]) -> tuple[Node, ...]:
    """The flat list (bottom to top) as nested groups, without recursion. A divider that is never closed, or a
    folder without its divider, is a PsdError."""
    stack: list[tuple[Layer, list[Node]]] = []
    top: list[Node] = []
    for lay in layers:
        cur = stack[-1][1] if stack else top
        if lay.group is not None and lay.group.is_end:
            stack.append((lay, []))
        elif lay.group is not None and lay.group.is_start:
            if not stack:
                raise PsdError("a folder has no divider below it")
            end, kids = stack.pop()
            (stack[-1][1] if stack else top).append(Node(lay, tuple(kids), end))
        else:
            cur.append(Node(lay))
    if stack:
        raise PsdError("a folder divider is never closed")
    return tuple(top)


def flatten(nodes: Iterable[Node]) -> tuple[Layer, ...]:
    """The tree back as the flat list, bottom to top."""
    out: list[Layer] = []
    todo: list = list(reversed(tuple(nodes)))
    while todo:
        item = todo.pop()
        if isinstance(item, Layer):
            out.append(item)
        elif item.children is None:
            out.append(item.layer)
        else:
            if item.end is not None:
                out.append(item.end)
            todo.append(item.layer)
            todo.extend(reversed(item.children))
    return tuple(out)


# ---------------------------------------------------------------- reading

def _decode_name(raw: bytes) -> str:
    return raw.decode("latin-1")


def _read_blocks(s: _Stream, psb: bool, holders: list | None = None) -> tuple[list, bytes]:
    """Tagged blocks up to the end of `s`; what follows the last whole block is returned as raw bytes. Blocks of
    layer info (when `holders` is a list) are noted as (index in the blocks, key, sig, offset, length), not read."""
    blocks: list = []
    while s.left() >= 12:
        save = s.pos
        sig = s.take(4)
        if sig not in (b"8BIM", b"8B64"):
            s.pos = save
            break
        key = s.take(4)
        n = s.num("Q" if psb and key in _LONG_KEYS else "I", "a block length")
        if n > s.left():
            raise PsdError("a block runs past the end of its section")
        if holders is not None and key in _HOLDERS:
            holders.append((len(blocks), key, sig, s.pos, n))
            blocks.append(None)
            s.skip(n)
        else:
            blocks.append(Block(key, s.take(n), sig))
    return blocks, s.take(s.left())


def _parse_masks(md: bytes) -> LayerMasks | None:
    if not md:
        return None
    if len(md) < 18:
        raise PsdError("the layer mask data is too short")
    t, l_, b, r, dc, fl = struct.unpack_from(">iiiiBB", md)
    pos = 18
    dens = feather = vdens = vfeather = None
    if fl & 16:
        if pos >= len(md):
            raise PsdError("the mask parameters run past the end of the mask data")
        pf = md[pos]
        pos += 1
        need = (pf & 1) + 8 * bool(pf & 2) + bool(pf & 4) + 8 * bool(pf & 8)
        if pos + need > len(md):
            raise PsdError("the mask parameters run past the end of the mask data")
        if pf & 1:
            dens = md[pos]
            pos += 1
        if pf & 2:
            (feather,) = struct.unpack_from(">d", md, pos)
            pos += 8
        if pf & 4:
            vdens = md[pos]
            pos += 1
        if pf & 8:
            (vfeather,) = struct.unpack_from(">d", md, pos)
            pos += 8
    user = Mask(Rect(t, l_, b, r), dc, fl, dens, feather, vdens, vfeather)
    real = None
    if len(md) - pos >= 18:
        rf, rbg, rt, rl, rb_, rr = struct.unpack_from(">BBiiii", md, pos)
        real = Mask(Rect(rt, rl, rb_, rr), rbg, rf)
        pos += 18
    return LayerMasks(user, real, md[pos:])


def _pack_masks(m: LayerMasks | None) -> bytes:
    if m is None:
        return b""
    u = m.user
    params = (u.density, u.feather, u.vector_density, u.vector_feather)
    flags = u.flags | 16 if any(p is not None for p in params) else u.flags
    out = struct.pack(">iiiiBB", *u.rect, u.default_color, flags)
    if flags & 16:
        out += bytes([sum(1 << i for i, p in enumerate(params) if p is not None)])
        for i, p in enumerate(params):
            if p is not None:
                out += struct.pack(">d", p) if i in (1, 3) else bytes([p])
    if m.real is not None:
        out += struct.pack(">BBiiii", m.real.flags, m.real.default_color, *m.real.rect)
    return out + m.tail


def _lift(blocks: list[Block]) -> tuple[dict, list[Block], tuple]:
    """Takes luni, iOpa and lsct/lsdk out of the block list (first of each); returns what they say, the rest, and
    where each stood."""
    got: dict = {}
    keep: list[Block] = []
    at: list[tuple[int, bytes]] = []
    for i, b in enumerate(blocks):
        d = b.data
        try:
            if b.key == b"luni" and "name" not in got and len(d) >= 4:
                (n,) = struct.unpack_from(">I", d)
                if 4 + 2 * n <= len(d):
                    got["name"] = d[4:4 + 2 * n].decode("utf-16-be", "surrogatepass").removesuffix("\0")
                    at.append((i, b.key))
                    continue
            elif b.key == b"iOpa" and "fill" not in got and len(d) >= 1:
                got["fill"] = d[0]
                at.append((i, b.key))
                continue
            elif b.key in (b"lsct", b"lsdk") and "group" not in got and len(d) >= 4:
                kind, blend, sub = struct.unpack_from(">I", d)[0], None, None
                if len(d) >= 12:
                    if d[4:8] != b"8BIM":
                        raise ValueError
                    blend = d[8:12]
                    if len(d) >= 16:
                        sub = struct.unpack_from(">I", d, 12)[0]
                if kind > 3:
                    raise ValueError
                got["group"] = Group(kind, blend, sub, b.key)
                at.append((i, b.key))
                continue
        except (ValueError, struct.error):
            pass
        keep.append(b)
    return got, keep, tuple(at)


def _read_record(s: _Stream, psb: bool, depth: int) -> tuple[dict, list[tuple[int, int]]]:
    top, left, bottom, right, nch = struct.unpack(">iiiiH", s.take(18, "a layer record"))
    size = 10 if psb else 6
    if nch * size > s.left():
        raise PsdError("a layer's channel list runs past the end of the layer info")
    raw = s.take(nch * size)
    chans = [struct.unpack_from(">hQ" if psb else ">hI", raw, i * size) for i in range(nch)]
    fixed = s.take(16, "a layer record")
    if fixed[:4] != b"8BIM":
        raise PsdError("a layer record has no blend signature")
    key, opacity, clip, flags, _, extra_len = struct.unpack(">4sBBBBI", fixed[4:])
    ex = _Stream(io.BytesIO(s.take(extra_len, "a layer's extra data")), 0, extra_len)
    masks = _parse_masks(ex.take(ex.num("I", "the mask size"), "the layer mask data"))
    ranges = ex.take(ex.num("I", "the blending ranges size"), "the blending ranges") if ex.left() >= 4 else b""
    legacy = b""
    if ex.left():
        n = ex.num("B")
        legacy = ex.take(min(n, ex.left()), "the layer name")
        ex.skip(min(ex.left(), -(n + 1) % 4))
    blocks, tail = _read_blocks(ex, psb)
    got, rest, at = _lift(blocks)
    name = got.get("name")
    if name is None:
        name = _decode_name(legacy)
    rec = {"name": name, "rect": Rect(top, left, bottom, right), "blend": key, "opacity": opacity,
           "fill_opacity": got.get("fill", 255), "clipping": bool(clip), "visible": not flags & 2,
           "transparency_protected": bool(flags & 1), "extra_flags": flags & ~3, "masks": masks,
           "blending_ranges": ranges, "group": got.get("group"), "blocks": tuple(rest), "tail": tail,
           "legacy_name": legacy, "lifted_at": at}
    return rec, [(c, n) for c, n in chans]


def _read_layers(s: _Stream, source: _Source, psb: bool, depth: int) -> tuple[tuple[Layer, ...], bool]:
    """Layer count, records and channel data locations of a layer info (without its length) held in `s`."""
    if s.left() < 2:
        return (), False
    count = s.num("h")
    n = abs(count)
    if n * 34 > s.left():
        raise PsdError("the layer count is more than the layer info can hold")
    recs = [_read_record(s, psb, depth) for _ in range(n)]
    layers = []
    for rec, chans in recs:
        masks = rec["masks"]
        out = []
        for cid, length in chans:
            if length < 2:
                raise PsdError("a channel is shorter than its compression code")
            if length > s.left():
                raise PsdError("a channel runs past the end of the layer info")
            comp = s.num("H")
            if comp > 3:
                raise PsdError(f"compression {comp} isn't one the format has")
            r = rec["rect"]
            if cid == -2 and masks is not None:
                r = masks.user.rect
            elif cid == -3 and masks is not None:
                r = (masks.real or masks.user).rect
            out.append(Channel(cid, r.width, r.height, depth, comp, Payload(source, s.pos, length - 2), None, psb))
            s.skip(length - 2)
        layers.append(Layer(channels=tuple(out), **rec))
    return tuple(layers), count < 0


def read(src: str | os.PathLike[str] | bytes) -> Document:
    """The document in a PSD or PSB file (or in bytes). Reads the structure only; pixels are decoded on demand."""
    if isinstance(src, (bytes, bytearray, memoryview)):
        source = _Source(data=bytes(src))
    else:
        source = _Source(path=src)
    with source.open() as f:
        return _read(f, source)


def _read(f, source: _Source) -> Document:
    s = _Stream(f, 0, source.size)
    if s.take(4, "the header") != b"8BPS":
        raise PsdError("this isn't a Photoshop file")
    version = s.num("H")
    if version not in (1, 2):
        raise PsdError(f"version {version} isn't one this reads")
    psb = version == 2
    s.skip(6, "the header")
    channels, height, width, depth, mode = struct.unpack(">HIIHH", s.take(14, "the header"))
    limit = MAX_PSB if psb else MAX_PSD
    if not 1 <= channels <= 56:
        raise PsdError(f"{channels} channels isn't one the format allows")
    if not (1 <= width <= limit and 1 <= height <= limit):
        raise PsdError(f"a size of {width} x {height} is outside what a {'PSB' if psb else 'PSD'} can hold")
    if depth not in (1, 8, 16, 32):
        raise PsdError(f"{depth} bits per channel isn't one the format has")
    if mode not in _MODES:
        raise PsdError(f"colour mode {mode} isn't one the format has")
    color_mode = s.take(s.num("I", "the colour mode size"), "the colour mode data")

    res = s.sub(s.num("I", "the resources size"), "the image resources")
    resources = []
    while res.left():
        sig = res.take(4, "an image resource")
        if sig not in _RES_SIGS:
            raise PsdError("an image resource has a signature that isn't one the format has")
        rid = res.num("H")
        n = res.num("B")
        name = res.take(n, "a resource name")
        res.skip((n + 1) % 2)
        size = res.num("I", "a resource size")
        data = res.take(size, "a resource")
        res.skip(size % 2)
        resources.append(Resource(rid, _decode_name(name), data, sig))

    lm_len = s.num("Q" if psb else "I", "the layer and mask size")
    lm = s.sub(lm_len, "the layer and mask section")
    layers: tuple[Layer, ...] = ()
    merged_alpha = False
    blocks: list = []
    gmask = b""
    tail = b""
    holder = b""
    if lm.left():
        li = lm.sub(lm.num("Q" if psb else "I", "the layer info size"), "the layer info")
        direct = li.left() > 0
        if direct:
            layers, merged_alpha = _read_layers(li, source, psb, depth)
        if lm.left() >= 4:
            gmask = lm.take(lm.num("I", "the global mask size"), "the global layer mask info")
            holders: list = []
            blocks, tail = _read_blocks(lm, psb, holders)
            use = None if direct and layers else (holders[0] if holders else None)
            for h in holders:
                idx, key, sig, off, n = h
                if h is use:
                    sub = _Stream(f, off, off + n)
                    layers, merged_alpha = _read_layers(sub, source, psb, depth)
                    holder = key
                    blocks[idx] = None
                else:
                    blocks[idx] = Block(key, source.read(off, n), sig)
            blocks = [b for b in blocks if b is not None]
    merged = None
    if s.left() >= 2:
        comp = s.num("H")
        if comp > 3:
            raise PsdError(f"compression {comp} isn't one the format has")
        merged = Merged(width, height, depth, channels, comp, Payload(source, s.pos, s.left()), None, psb)
    return Document(width, height, depth, mode, channels, version, tuple(resources), color_mode, gmask, tuple(blocks),
                    merged, layers, merged_alpha, tail, holder)


# ---------------------------------------------------------------- writing

class _Parts:
    """Output as a list of bytes and Payloads (copied from their file as the output is written)."""

    def __init__(self):
        self.items: list = []
        self.size = 0

    def add(self, item) -> None:
        self.items.append(item)
        self.size += item.length if isinstance(item, Payload) else len(item)

    def extend(self, other: _Parts) -> None:
        self.items.extend(other.items)
        self.size += other.size


def _need(cond: bool, text: str) -> None:
    if not cond:
        raise ValueError(text)


def _fits(n: int, psb: bool, what: str) -> None:
    if not psb and n > 0xFFFFFFFF:
        raise ValueError(f"{what} is too big for a PSD (over 4 GB); save it as a PSB")


def _pascal(raw: bytes, multiple: int) -> bytes:
    data = bytes([len(raw)]) + raw
    return data + b"\0" * (-len(data) % multiple)


def _legacy_name(layer: Layer) -> bytes:
    """The Pascal name written in the record: the one it was read with while the name still starts as that, else the
    name cut to what the record holds."""
    if layer.legacy_name is not None:
        old = _decode_name(layer.legacy_name)
        if old and layer.name.startswith(old) or old == layer.name:
            return layer.legacy_name
    return layer.name.encode("latin-1", "replace")[:_NAME_LIMIT]


def _pack_block(b: Block, psb: bool) -> bytes:
    _need(len(b.key) == 4 and len(b.sig) == 4, "a block key and signature are four bytes")
    data = b.data + b"\0" * (len(b.data) % 2)
    _fits(len(data), psb, f"block {b.key!r}")
    size = struct.pack(">Q" if psb and b.key in _LONG_KEYS else ">I", len(data))
    return b.sig + b.key + size + data


def _layer_blocks(layer: Layer) -> list[Block]:
    made: dict[bytes, Block] = {}
    name = layer.name
    plain = _decode_name(_legacy_name(layer)) == name
    at = {k: i for i, k in layer.lifted_at}
    if not plain or b"luni" in at:
        raw = name.encode("utf-16-be", "surrogatepass")
        made[b"luni"] = Block(b"luni", struct.pack(">I", len(raw) // 2) + raw)
    if layer.fill_opacity != 255 or b"iOpa" in at:
        made[b"iOpa"] = Block(b"iOpa", bytes([layer.fill_opacity]))
    if layer.group is not None:
        made[layer.group.tag] = Block(layer.group.tag, layer.group.pack())
    full = list(layer.blocks)
    for i, k in sorted(layer.lifted_at):
        if k in made:
            full.insert(min(i, len(full)), made.pop(k))
    full.extend(made.values())
    return full


def _recount(p: Payload, h: int, psb_from: bool, psb_to: bool, planes: int = 1) -> list:
    """RLE data with its row byte counts re-written at the other width, without decoding any rows."""
    table = planes * h * (4 if psb_from else 2)
    if table > p.length:
        raise PsdError("the row byte counts run past the end of their data")
    counts = np.frombuffer(p.sub(0, table).read(), ">u4" if psb_from else ">u2")
    if not psb_to and counts.size and int(counts.max()) > 0xFFFF:
        raise ValueError("a row is too long for a PSD's row byte count; save it as a PSB")
    return [counts.astype(">u4" if psb_to else ">u2").tobytes(), p.sub(table, p.length - table)]


def _channel_parts(c: Channel, psb: bool, level: int) -> tuple[int, list]:
    """(compression, [bytes or Payload]) a channel is written as."""
    if c.array is None and c.payload is not None:
        if c.compression == RLE and c.psb != psb:
            return RLE, _recount(c.payload, c.height, c.psb, psb)
        return c.compression, [c.payload]
    arr = c.array if c.array is not None else np.zeros((c.height, c.width), _DTYPES[c.depth])
    try:
        return c.compression, [_encode_plane(arr, c.compression, c.depth, psb, level)]
    except _TooWide:
        return ZIP, [_encode_plane(arr, ZIP, c.depth, psb, level)]


def _pack_layer_info(layers: tuple[Layer, ...], d: Document, psb: bool, level: int) -> _Parts:
    """Layer count, records and channel data (no length), padded to a multiple of 4."""
    recs = _Parts()
    data = _Parts()
    for lay in layers:
        _need(len(lay.blend) == 4, "a blend key is four bytes")
        for v, what in ((lay.opacity, "opacity"), (lay.fill_opacity, "fill opacity")):
            _need(isinstance(v, int) and 0 <= v <= 255, f"a layer's {what} is 0 to 255")
        _need(all(-2**31 <= v < 2**31 for v in lay.rect), "a layer's rectangle is outside what the file can hold")
        _need(len(lay.channels) <= 65535, "a layer has too many channels")
        ids = [c.id for c in lay.channels]
        _need(len(set(ids)) == len(ids), "a layer has two channels with the same id")
        m = lay.masks
        info = b""
        for c in lay.channels:
            _need(c.depth == d.depth, "a channel's depth isn't the document's")
            r = lay.rect
            if c.id == -2 and m is not None:
                r = m.user.rect
            elif c.id == -3 and m is not None:
                r = (m.real or m.user).rect
            _need((c.width, c.height) == (r.width, r.height), f"a channel's size isn't its rectangle's "
                  f"(layer {lay.name!r}, channel {c.id})")
            _need(-32768 <= c.id <= 32767, "a channel id is a signed 16-bit number")
            comp, parts = _channel_parts(c, psb, level)
            n = 2 + sum(p.length if isinstance(p, Payload) else len(p) for p in parts)
            _fits(n, psb, "a channel")
            info += struct.pack(">hQ" if psb else ">hI", c.id, n)
            data.add(struct.pack(">H", comp))
            for p in parts:
                data.add(p)
        flags = int(lay.transparency_protected) | (0 if lay.visible else 2) | (lay.extra_flags & ~3 & 0xFF)
        mdata = _pack_masks(m)
        extra = (struct.pack(">I", len(mdata)) + mdata + struct.pack(">I", len(lay.blending_ranges))
                 + lay.blending_ranges + _pascal(_legacy_name(lay), 4)
                 + b"".join(_pack_block(b, psb) for b in _layer_blocks(lay)) + lay.tail)
        recs.add(struct.pack(">iiiiH", *lay.rect, len(lay.channels)) + info + b"8BIM" + lay.blend
                 + bytes([lay.opacity, int(lay.clipping), flags, 0]) + struct.pack(">I", len(extra)) + extra)
    out = _Parts()
    out.add(struct.pack(">h", -len(layers) if d.merged_transparency else len(layers)))
    out.extend(recs)
    out.extend(data)
    out.add(b"\0" * (-out.size % 4))
    return out


def _pack_merged(d: Document, psb: bool, level: int) -> _Parts:
    m = d.merged
    out = _Parts()
    if m is None:
        return out
    _need((m.width, m.height, m.depth, m.channels) == (d.width, d.height, d.depth, d.channels),
          "the merged image isn't the document's size, depth and channel count")
    comp = m.compression
    if m.array is None and m.payload is not None:
        out.add(struct.pack(">H", comp))
        if comp == RLE and m.psb != psb:
            for p in _recount(m.payload, m.height, m.psb, psb, m.channels):
                out.add(p)
        else:
            out.add(m.payload)
        return out
    arr = m.array if m.array is not None else np.zeros((m.channels, m.height, m.width), _DTYPES[m.depth])
    planes = [_to_rows(arr[i], m.depth) for i in range(m.channels)]
    if comp == RLE:
        try:
            enc = [memoryview(_packed(p, psb)) for p in planes]
        except _TooWide:
            comp = ZIP
        else:
            out.add(struct.pack(">H", RLE))
            table = m.height * (4 if psb else 2)  # all the planes' row counts come first
            for p in [p[:table] for p in enc] + [p[table:] for p in enc]:
                out.add(p)
            return out
    out.add(struct.pack(">H", comp))
    if comp == RAW:
        for p in planes:
            out.add(p.tobytes())
    else:
        pre = [_predict(p, m.width, m.depth) if comp == ZIP_PREDICTED else p for p in planes]
        out.add(zlib.compress(b"".join(p.tobytes() for p in pre), level))
    return out


def _validate(d: Document) -> None:
    _need(d.version in (1, 2), "the version is 1 (PSD) or 2 (PSB)")
    psb = d.version == 2
    limit = MAX_PSB if psb else MAX_PSD
    _need(d.depth in (1, 8, 16, 32), "the depth is 1, 8, 16 or 32 bits")
    _need(d.mode in _MODES, "the colour mode isn't one the format has")
    _need(1 <= d.channels <= 56, "a document has 1 to 56 channels")
    _need(1 <= d.width <= limit and 1 <= d.height <= limit,
          f"a {'PSB' if psb else 'PSD'} is at most {limit} pixels each way"
          + ("" if psb else " (use a PSB for bigger)"))
    _need(len(d.layers) <= 32767, "a file holds at most 32767 layers")
    for r in d.resources:
        _need(0 <= r.id <= 0xFFFF and len(r.name.encode("latin-1", "replace")) <= 255 and len(r.sig) == 4,
              "an image resource id is 0 to 65535 and its name at most 255 bytes")
    _need(not d.layer_holder or d.layer_holder in _HOLDERS, "the layer holder isn't one the format has")


def _copy(out, parts: _Parts) -> None:
    open_files: dict = {}
    try:
        for item in parts.items:
            if not isinstance(item, Payload):
                out.write(item)
                continue
            f = open_files.get(id(item.source))
            if f is None:
                f = open_files[id(item.source)] = item.source.open()
            f.seek(item.offset)
            left = item.length
            while left:
                block = f.read(min(left, 1 << 22))
                if not block:
                    raise PsdError("the file ends early")
                out.write(block)
                left -= len(block)
    finally:
        for f in open_files.values():
            f.close()


def write(document: Document, path: str | os.PathLike[str], *, reopen: bool = False, level: int = 6) -> Document | None:
    """Writes the document as a PSD or PSB (by `document.version`) at `path`: to a temporary file beside it, replaced
    over `path` once whole, so a failure leaves what was there. Raises ValueError for what the format can't hold.

    Unchanged channels, the merged image, resources and blocks are copied as they are. Changed ones are encoded with
    the compression they carry (RLE falls back to ZIP for a PSD plane whose compressed rows don't fit 2-byte counts).
    A document read from `path` points into that file, so after writing over it use the document `reopen=True`
    returns (the file as just written): the old one refuses to read from a file that changed."""
    d = document
    _validate(d)
    psb = d.version == 2
    path = Path(path)
    holder = d.layer_holder or {16: b"Lr16", 32: b"Lr32"}.get(d.depth, b"")
    header = (b"8BPS" + struct.pack(">H", d.version) + b"\0" * 6
              + struct.pack(">HIIHH", d.channels, d.height, d.width, d.depth, d.mode))
    res = b"".join(
        r.sig + struct.pack(">H", r.id) + _pascal(r.name.encode("latin-1", "replace"), 2)
        + struct.pack(">I", len(r.data)) + r.data + b"\0" * (len(r.data) % 2) for r in d.resources)
    layer_info = _pack_layer_info(d.layers, d, psb, level) if d.layers else _Parts()
    blocks = _Parts()
    if d.layers and holder:
        _fits(layer_info.size, psb, "the layers")
        key = holder
        head = b"8BIM" + key + struct.pack(">Q" if psb and key in _LONG_KEYS else ">I", layer_info.size)
        blocks.add(head)
        blocks.extend(layer_info)
        layer_info = _Parts()
    for b in d.blocks:
        blocks.add(_pack_block(b, psb))
    blocks.add(d.tail)
    lm = _Parts()
    lw = ">Q" if psb else ">I"
    lm.add(struct.pack(lw, layer_info.size))
    lm.extend(layer_info)
    lm.add(struct.pack(">I", len(d.global_mask)) + d.global_mask)
    lm.extend(blocks)
    _fits(lm.size, psb, "the layer and mask section")
    _need(len(d.color_mode_data) <= 0xFFFFFFFF, "the colour mode data is too big")
    merged = _pack_merged(d, psb, level)
    fd, name = tempfile.mkstemp(".tmp", ".saving-", path.parent)
    part = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(header + struct.pack(">I", len(d.color_mode_data)) + d.color_mode_data
                      + struct.pack(">I", len(res)) + res + struct.pack(lw, lm.size))
            _copy(out, lm)
            _copy(out, merged)
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return read(path) if reopen else None
