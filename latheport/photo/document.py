"""An open picture: pixport's Canvas (the layers, mixed live) with what a file holds besides, and reading and writing.

- `Picture.open(path)` reads PSD and PSB with their layers, this editor's own .lpphoto, camera RAW, EXR, HDR and every
  picture Pillow opens (16 bits a channel where the file has them).
- `save(picture, path)` writes PSD or PSB, .lpphoto, or the layers mixed as PNG, TIFF, JPEG and the rest.

A PSD layer of a kind this editor can only show as pixels (text, smart objects, styles) keeps its raw blocks: as long as
its pixels aren't changed it is saved as it was read. `Picture.told` says in plain words what a file had that isn't
shown or kept.

An .lpphoto is a ZIP anyone can read: `picture.json` (size, bits, the layers with their settings, bottom first) and, for
each layer with pixels, `<number>.npy`, a NumPy array of rows x columns x 4 (red, green, blue, alpha, not multiplied) or
x 1 for `<number>-mask.npy`, whose corner lies at the layer's "at". `profile.icc` is the colour profile when there is one,
`details.exif` the photo's Exif details, `look.png` the picture as it looks, for programs that only want to show it."""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import struct
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple, Self

import numpy as np

from . import psd

TYPES = {8: np.uint8, 16: np.uint16, 32: np.float32}
FULL = {8: 255, 16: 65535, 32: 1}
OWN = ".lpphoto"
VERSION = 1  # of the .lpphoto layout
BAND = 512  # rows mixed at a time when a file is written
MOST_PIXELS = 1 << 30  # of a picture opened or made
MOST_STEPS = 500
Progress = Callable[[float], None] | None


class PhotoError(ValueError):
    """A picture that can't be opened or saved; the text is for the user."""


def canvas_type() -> Any:
    """pixport's Canvas. PhotoError when the compiled part isn't there."""
    try:
        from pixport.paint import Canvas
    except Exception as e:
        raise PhotoError("The photo editor needs pixport-native, which isn't installed") from e
    return Canvas


class Selection(NamedTuple):
    """What is selected: shares 0..1 (float32, rows x columns) with their corner at x, y; nothing outside them."""
    x: int
    y: int
    mask: np.ndarray

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.mask.shape[1], self.mask.shape[0]

    def within(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        """The shares in a box."""
        out = np.zeros((h, w), np.float32)
        x0, y0 = max(x, self.x), max(y, self.y)
        x1, y1 = min(x + w, self.x + self.mask.shape[1]), min(y + h, self.y + self.mask.shape[0])
        if x0 < x1 and y0 < y1:
            out[y0 - y:y1 - y, x0 - x:x1 - x] = self.mask[y0 - self.y:y1 - self.y, x0 - self.x:x1 - self.x]
        return out

    def tidy(self, width: int, height: int) -> Selection | None:
        """Cut to the picture and to where something is selected; None when nothing is."""
        x0, y0 = max(0, self.x), max(0, self.y)
        m = self.mask[y0 - self.y:max(0, height - self.y), x0 - self.x:max(0, width - self.x)]
        if not m.size:
            return None
        rows, cols = np.flatnonzero(m.any(1)), np.flatnonzero(m.any(0))
        if not len(rows):
            return None
        m = m[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
        return Selection(x0 + int(cols[0]), y0 + int(rows[0]), np.ascontiguousarray(m, np.float32))


def combined(a: Selection | None, b: Selection | None, how: str) -> Selection | None:
    """`b` in place of a, added to it, taken from it or only where both are ("new", "add", "subtract", "both")."""
    if how == "new" or (a is None and how == "add"):
        return b
    if a is None or b is None:
        return None if how == "both" else a
    if how == "both":
        x, y = max(a.x, b.x), max(a.y, b.y)
        w = min(a.x + a.mask.shape[1], b.x + b.mask.shape[1]) - x
        h = min(a.y + a.mask.shape[0], b.y + b.mask.shape[0]) - y
        return None if w <= 0 or h <= 0 else Selection(x, y, np.minimum(a.within(x, y, w, h), b.within(x, y, w, h)))
    if how == "subtract":
        return Selection(a.x, a.y, np.minimum(a.mask, 1 - b.within(*a.box)))
    x, y = min(a.x, b.x), min(a.y, b.y)
    w = max(a.x + a.mask.shape[1], b.x + b.mask.shape[1]) - x
    h = max(a.y + a.mask.shape[0], b.y + b.mask.shape[0]) - y
    return Selection(x, y, np.maximum(a.within(x, y, w, h), b.within(x, y, w, h)))


@dataclass
class Kept:
    """A PSD layer as it was read, and how the canvas had it then: while nothing differs, it is saved from here."""
    layer: psd.Layer
    end: psd.Layer | None = None
    stamps: tuple[int | None, int | None] = (None, None)
    at: tuple[int, int] = (0, 0)
    mask_at: tuple[int, int] = (0, 0)


@dataclass
class Picture:
    canvas: Any
    path: Path | None = None
    icc: bytes | None = None
    dpi: float = 72.0
    linear: bool = False  # the numbers are linear light (EXR, HDR, a 32-bit PSD)
    told: list[str] = field(default_factory=list)  # what opening couldn't show or keep
    source: psd.Document | None = None  # the PSD it came from: its resources and other blocks are kept
    kept: dict[int, Kept] = field(default_factory=dict)  # by the number in a layer's note ("psd")
    selection: Selection | None = None  # what edits reach; None: everything
    _done: list[Selection | None] = field(default_factory=list)  # what was selected before each step
    _undone: list[Selection | None] = field(default_factory=list)
    now: object = field(default_factory=object)  # another one after every step, undo and redo
    exif: bytes | None = None  # the photo's details (date, camera, place), without the turn: the picture is upright

    @property
    def size(self) -> tuple[int, int]:
        return self.canvas.width, self.canvas.height

    @property
    def bits(self) -> int:
        return self.canvas.bits

    @classmethod
    def new(cls, width: int, height: int, bits: int = 8, paper: tuple[float, float, float] | None = (1.0, 1.0, 1.0),
            dpi: float = 72.0) -> Picture:
        """An empty picture with one layer: filled with `paper`, or clear (None)."""
        _fits(width, height)
        c = canvas_type()(width, height, bits)
        p = cls(c, dpi=dpi)
        n = c.add("pixels", name="Background" if paper else "Layer 1")
        if paper:
            c.flood(n, paper, 0, 0, width, height)
        return p

    @classmethod
    def open(cls, path: str | os.PathLike[str], progress: Progress = None) -> Picture:
        path = Path(path)
        try:
            with open(path, "rb") as f:
                head = f.read(32)
        except OSError as e:
            raise PhotoError(f"Can't open {path.name}: {e.strerror or e}") from None
        step = progress or (lambda f: None)
        if head[:4] == b"8BPS":
            return _from_psd(cls, path, step)
        if head[:2] == b"PK" and path.suffix.lower() == OWN:
            return _from_own(cls, path, step)
        pixels, icc, dpi, linear = load(path)
        step(0.7)
        p = cls.from_pixels(pixels, "Background", icc, dpi, linear)
        p.path, p.exif = path, details_of(path)
        return p

    @classmethod
    def from_pixels(cls, pixels: np.ndarray, name: str = "Layer 1", icc: bytes | None = None, dpi: float = 72.0,
                    linear: bool = False) -> Picture:
        h, w = pixels.shape[:2]
        _fits(w, h)
        bits = {np.dtype(t): b for b, t in TYPES.items()}[pixels.dtype]
        c = canvas_type()(w, h, bits)
        c.put(c.add("pixels", name=name), 0, 0, rgba(pixels))
        return cls(c, icc=icc, dpi=dpi, linear=linear)

    # ---- steps: the canvas keeps the layers of each, the selection is kept beside them

    def step(self, said: str, same: str = "") -> None:
        """What follows is one step for `undo`; steps in a row with the same `same` are one."""
        before = len(self.canvas.steps()[0])
        self.canvas.step(said, same)
        self.now = object()
        self._undone.clear()
        if len(self.canvas.steps()[0]) > before:
            self._done.append(self.selection)
        if len(self._done) > MOST_STEPS:
            self.canvas.keep_steps(MOST_STEPS)
            del self._done[:len(self._done) - MOST_STEPS]

    def undo(self) -> str | None:
        said = self.canvas.undo()
        self.now = object()
        if said is not None:
            self._undone.append(self.selection)
            self._choose(self._done.pop())
        return said

    def redo(self) -> str | None:
        said = self.canvas.redo()
        self.now = object()
        if said is not None:
            self._done.append(self.selection)
            self._choose(self._undone.pop())
        return said

    def select(self, selection: Selection | None, said: str = "Select") -> None:
        """Selects, as a step."""
        selection = selection and selection.tidy(*self.size)
        if selection is None and self.selection is None:
            return
        self.step(said)
        self._choose(selection)

    def _choose(self, selection: Selection | None) -> None:
        self.selection = selection
        if selection is None:
            self.canvas.select(None)
        else:
            self.canvas.select(selection.mask, selection.x, selection.y)

    # ---- the layers

    def layers(self) -> Iterator[tuple[dict, int]]:
        """(layer, how deep in groups) from the top down, as a list shows them."""
        def walk(nodes, depth):
            for n in reversed(nodes):
                yield n, depth
                if "layers" in n:
                    yield from walk(n["layers"], depth + 1)
        return walk(self.canvas.layers(), 0)

    def layer(self, number: int) -> dict | None:
        return next((n for n, _ in self.layers() if n["id"] == number), None)

    def place(self, number: int) -> tuple[int | None, int]:
        """(the group a layer is in, its index there from the bottom)."""
        def look(nodes, group):
            for i, n in enumerate(nodes):
                if n["id"] == number:
                    return group, i
                if "layers" in n and (found := look(n["layers"], n["id"])):
                    return found
            return None
        found = look(self.canvas.layers(), None)
        if found is None:
            raise KeyError(number)
        return found

    def flat(self, progress: Progress = None, only: list[int] | None = None, level: int = 0) -> np.ndarray:
        """The layers mixed, in the picture's own type: rows x columns x 4."""
        c = self.canvas
        w, h = ((c.width - 1) >> level) + 1, ((c.height - 1) >> level) + 1
        if progress is None:
            return c.flat(0, 0, w, h, level, only or [], own=True)
        out = np.empty((h, w, 4), TYPES[self.bits])
        for y in range(0, h, BAND):
            part = c.flat(0, y, w, min(BAND, h - y), level, only or [], own=True)
            out[y:y + BAND] = part
            progress((y + len(part)) / h)
        return out


def snapshot(p: Picture) -> Picture:
    """The picture as it is now, for another thread to read while this one changes."""
    return replace(p, canvas=p.canvas.snapshot(), told=[], kept=dict(p.kept), _done=[], _undone=[])


def note_of(layer: dict) -> dict:
    """What the editor keeps with a layer (settings of an adjustment, a text, where it came from)."""
    if not layer["note"]:
        return {}
    note = json.loads(layer["note"])
    return note if isinstance(note, dict) else {}


def to_type(x: np.ndarray, bits: int) -> np.ndarray:
    """Floats 0..1 as the samples of a picture of `bits`."""
    if bits == 32:
        return x.astype(np.float32, copy=False)
    return np.floor(np.clip(x, 0, 1) * np.float32(FULL[bits]) + np.float32(0.5)).astype(TYPES[bits])


def rgba(x: np.ndarray) -> np.ndarray:
    """Grey, grey and alpha or colour samples as red, green, blue and alpha, in one piece."""
    x = x[:, :, None] if x.ndim == 2 else x
    if x.shape[2] == 4:
        return np.ascontiguousarray(x)
    out = np.empty((*x.shape[:2], 4), x.dtype)
    out[..., :3] = x[..., :3] if x.shape[2] == 3 else x[..., :1]
    out[..., 3] = x[..., 1] if x.shape[2] == 2 else (1 if x.dtype == np.float32 else np.iinfo(x.dtype).max)
    return out


def _fits(w: int, h: int) -> None:
    if not (0 < w <= psd.MAX_PSB and 0 < h <= psd.MAX_PSB):
        raise PhotoError("A picture is 1 to 300,000 pixels each way")
    if w * h > MOST_PIXELS:
        raise PhotoError(f"{w:,} x {h:,} is more than this editor opens ({MOST_PIXELS // 1_000_000:,} megapixels)")


# ---------------------------------------------------------------- pictures without layers

# Exif tags that tell how a TIFF holds its pixels (size, bits, strips, tiles, profile...): not the photo's
EXIF = 1058  # the PSD resource with the photo's details
_LAYOUT = (*range(254, 260), 262, 266, 273, *range(277, 285), 296, 317, 318, 319, 320, *range(322, 326), 330, 338, 339, 340, 341,
           347, *range(512, 522), *range(529, 533), 700, 33723, 34377, 34675, 37724)


def details_of(file: Path | bytes) -> bytes | None:
    """The Exif details of a picture file (or as they lie in one), its turn taken out; None without any."""
    from PIL import Image

    from ..converters.images import enable_heif
    try:
        if isinstance(file, bytes):
            exif = Image.Exif()
            exif.load(file)
        else:
            enable_heif()
            with Image.open(file) as img:
                exif = img.getexif()
                exif.get_ifd(0x8769), exif.get_ifd(0x8825)  # read now: the file closes
        for tag in _LAYOUT:
            exif.pop(tag, None)
        if exif.pop(0x0112, None) is None and not len(exif):
            return None
        return exif.tobytes().removeprefix(b"Exif\0\0") if len(exif) else None
    except Exception:  # noqa: BLE001 - damaged details, or a kind Pillow doesn't know: the picture itself opened
        return None


def _details(p: Picture) -> bytes | None:
    """What is saved of them: with the size the picture has now."""
    if not p.exif:
        return None
    from PIL import Image
    exif = Image.Exif()
    exif.load(p.exif)
    inner = exif.get_ifd(0x8769)
    for tag, n in zip((0xA002, 0xA003), p.size, strict=True):
        if tag in inner:
            inner[tag] = n
    return exif.tobytes().removeprefix(b"Exif\0\0")


def load(path: Path) -> tuple[np.ndarray, bytes | None, float, bool]:
    """(samples, colour profile, dots per inch, whether they are linear light) of any other picture."""
    import pixport
    from pixport.errors import PixportError
    with contextlib.suppress(PixportError, OSError):
        kind = pixport.detect(path)
        if kind == "png" and (got := _png(path)) is not None:
            return got
        if pixport.formats()[kind]["read"]:
            try:
                img = pixport.read(path, max_pixels=MOST_PIXELS)
            except PixportError as e:
                if kind not in ("heic", "heif", "hif", "jxl"):  # Pillow may still open those
                    raise PhotoError(str(e)) from None
            else:
                return _from_pixport(img)
    return _with_pillow(path)


def _png(path: Path) -> tuple[np.ndarray, bytes | None, float, bool] | None:
    """The usual kinds of PNG, all their bits; None for the others."""
    from PIL import Image
    from pixport import png
    got = png.read(path, MOST_PIXELS)
    if got is None:
        return None
    x, info = got
    dpi, turned = info.get("dpi", (72.0,))[0], 1
    if "exif" in info:
        exif = Image.Exif()
        with contextlib.suppress(Exception):  # damaged details: the picture is shown as it lies
            exif.load(info["exif"])
            turned = exif.get(0x0112, 1)
    return _upright(x, turned) if turned != 1 else x, info.get("icc") or None, dpi if 1 <= dpi <= 30000 else 72.0, False


def _from_pixport(img: Any) -> tuple[np.ndarray, bytes | None, float, bool]:
    dpi = img.metadata.get("dpi") or 72.0
    dpi = float(dpi[0] if isinstance(dpi, (tuple, list)) else dpi)
    if img.format in ("exr", "hdr"):
        x = np.nan_to_num(np.asarray(img.pixels, np.float32), nan=0.0, posinf=65504.0, neginf=0.0)
        return rgba(x), None, dpi, True
    deep = img.pixels.dtype != np.uint8 and img.metadata.get("bits", 16) > 8
    return rgba(img.to_srgb(16 if deep else 8)), img.display_icc(), dpi, False


def _with_pillow(path: Path) -> tuple[np.ndarray, bytes | None, float, bool]:
    from PIL import Image, ImageOps

    from ..converters.images import enable_heif
    enable_heif()
    try:
        with Image.open(path) as img:
            _fits(*img.size)
            icc = img.info.get("icc_profile") or None
            dpi = img.info.get("dpi") or (72.0, 72.0)
            dpi = float(dpi[0]) if 1 <= float(dpi[0]) <= 30000 else 72.0
            if _sixteen(img, path) and (deep := _deep(path, img.size)) is not None:
                return _upright(deep, img.getexif().get(0x0112, 1)), icc, dpi, False
            x, icc = _samples(ImageOps.exif_transpose(img), icc)
            return rgba(x), icc, dpi, False
    except PhotoError:
        raise
    except Exception as e:  # noqa: BLE001 - a damaged file fails in many ways
        raise PhotoError(f"{path.name} isn't a picture this editor can open ({e or type(e).__name__})") from None


def _samples(img: Any, icc: bytes | None) -> tuple[np.ndarray, bytes | None]:
    """A Pillow image's samples, 8 bits or 16, and the profile that still describes them."""
    if img.mode.startswith("I;16") or img.mode in ("I", "F"):
        x = np.asarray(img)
        return (x.astype(np.uint16) if x.dtype != np.float32 else to_type(x / max(1.0, float(x.max())), 16)), icc
    if img.mode == "CMYK":
        return np.asarray(_from_cmyk(img, icc)), None
    if img.mode not in ("L", "LA", "RGB", "RGBA"):
        if img.mode not in ("P", "PA", "1"):
            icc = None  # it is for the colours the file had
        img = img.convert("RGBA" if img.mode in ("P", "PA") or "transparency" in img.info else "RGB")
    elif "transparency" in img.info:
        img = img.convert("RGBA")
    return np.asarray(img), icc


def _from_cmyk(img: Any, icc: bytes | None) -> Any:
    from PIL import ImageCms
    if icc:
        with contextlib.suppress(ImageCms.PyCMSError, OSError, ValueError):
            return ImageCms.profileToProfile(img, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile("sRGB"),
                                             outputMode="RGB")
    return img.convert("RGB")


def _sixteen(img: Any, path: Path) -> bool:
    """Whether a file has 16 bits a channel that Pillow would cut to 8."""
    if img.format == "PNG":
        with open(path, "rb") as f:
            head = f.read(26)
        return head[12:16] == b"IHDR" and head[24] == 16 and head[25] != 0
    if img.format == "TIFF":
        bits = img.tag_v2.get(258, ())
        return len(bits) > 1 and bits[0] == 16
    return False


def _deep(path: Path, size: tuple[int, int]) -> np.ndarray | None:
    """The 16-bit samples of a PNG or TIFF, read by FFmpeg; None when it can't."""
    from .. import engines
    exe = engines.find("ffmpeg")
    if not exe:
        return None
    w, h = size
    try:
        r = subprocess.run([exe, "-v", "error", "-nostdin", "-i", str(path), "-frames:v", "1", "-f", "rawvideo",
                            "-pix_fmt", "rgba64le", "-"], capture_output=True, timeout=300, check=False,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode or len(r.stdout) != w * h * 8:
        return None
    return np.frombuffer(r.stdout, "<u2").reshape(h, w, 4)


def _upright(x: np.ndarray, turned: int) -> np.ndarray:
    """Samples turned as the Exif orientation says."""
    if turned in (5, 6, 7, 8):
        x = x.transpose(1, 0, 2)
    if turned in (3, 4, 7, 8):
        x = x[::-1] if turned in (4, 8) else x[::-1, ::-1]
    if turned in (2, 6):
        x = x[:, ::-1]
    return np.ascontiguousarray(x)


# ---------------------------------------------------------------- PSD and PSB

_NOT_LAYERED = {psd.BITMAP: "black and white", psd.INDEXED: "indexed colour", psd.CMYK: "CMYK", psd.LAB: "Lab",
                psd.MULTICHANNEL: "multichannel", psd.DUOTONE: "duotone"}


def _from_psd(cls: type[Picture], path: Path, step: Callable[[float], None]) -> Picture:
    try:
        doc = psd.read(path)
        res = doc.resolution
        dpi = float(res.h) if res and 1 <= res.h <= 30000 else 72.0
        if doc.mode not in (psd.RGB, psd.GRAYSCALE) or doc.depth == 1:
            x, icc, _, _ = _with_pillow(path)
            p = cls.from_pixels(x, "Background", icc, dpi)
            p.told.append(f"A {_NOT_LAYERED.get(doc.mode, 'special')} picture: opened as RGB in one layer")
            p.path = path
            return p
        _fits(doc.width, doc.height)
        c = canvas_type()(doc.width, doc.height, doc.depth)
        p = cls(c, path, doc.icc_profile, dpi, doc.depth == 32, source=doc)
        p.exif = details_of(got.data) if (got := doc.resource(EXIF)) else None
        if not doc.layers:
            if doc.merged is None:
                raise PhotoError(f"{path.name} holds no picture")
            n = c.add("pixels", name="Background")
            c.put(n, 0, 0, _planes([doc.merged.plane(i) for i in range(min(doc.merged.channels, 4))], doc.mode,
                                   doc.merged_transparency or (doc.channels >= 4 and doc.mode == psd.RGB and _is_alpha(doc))))
            return p
        with _Ahead(doc) as ahead:
            _walk(p, doc, psd.tree(doc.layers), step, ahead)
        return p
    except psd.PsdError as e:
        raise PhotoError(f"{path.name}: {e}") from None


def _is_alpha(doc: psd.Document) -> bool:
    """Whether a flat file's fourth channel is the picture's transparency (a saved selection is named otherwise)."""
    names = doc.resource(1006)
    return names is not None and names.data[1:13] == b"Transparency"


def _walk(p: Picture, doc: psd.Document, nodes: tuple[psd.Node, ...], step: Callable[[float], None], ahead: _Ahead) -> None:
    """Puts the tree into the canvas, without recursion (a hostile file can nest thousands deep)."""
    todo: list[tuple[psd.Node, int | None, int]] = [(n, None, 0) for n in reversed(nodes)]
    done = 0
    flat: set[str] = set()
    while todo:
        node, group, depth = todo.pop()
        done += 1
        step(done / max(1, len(doc.layers)))
        if depth > 100:
            raise PhotoError("Groups are nested more than 100 deep")
        number = _layer_in(p, doc, node, group, flat, ahead)
        if node.children is not None:
            todo.extend((n, number, depth + 1) for n in reversed(node.children))
    words = {"text": "Text layers are shown as pixels", "smart_object": "Smart objects are shown as pixels",
             "shape": "Shape layers are shown as pixels", "style": "Layer styles aren't shown",
             "adjustment": "Some adjustment layers aren't shown", "vector": "Vector masks aren't shown"}
    p.told += [words[k] + "; they are saved as they were unless you change them" for k in words if k in flat]


def _planes(planes: list[np.ndarray], mode: int, alpha: bool) -> np.ndarray:
    n = 1 if mode == psd.GRAYSCALE else 3
    if len(planes) < n:
        raise PhotoError("A channel of the picture is missing")
    full = 1.0 if planes[0].dtype == np.float32 else np.iinfo(planes[0].dtype).max
    out = np.empty((*planes[0].shape, 4), planes[0].dtype)
    for i in range(3):
        out[..., i] = planes[min(i, n - 1)]
    out[..., 3] = planes[n] if alpha and len(planes) > n else full
    if out.dtype == np.float32:
        np.nan_to_num(out, copy=False, nan=0.0, posinf=65504.0, neginf=0.0)
    return out


def _layer_pixels(lay: psd.Layer, mode: int) -> np.ndarray:
    got = [lay.channel(i) for i in (*((0,) if mode == psd.GRAYSCALE else (0, 1, 2)), -1)]
    if any(ch is None for ch in got[:-1]):
        raise PhotoError(f"The layer {lay.name!r} has a channel missing")
    return _planes([ch.pixels() for ch in got if ch is not None], mode, got[-1] is not None)


class _Ahead:
    """Reads the layers' pixels on several threads, a few layers ahead of the one that is asked for."""
    MOST = 64 << 20  # pixels read ahead at most, together with one layer more

    def __init__(self, doc: psd.Document):
        self.mode = doc.mode
        self.next = iter([lay for lay in doc.layers if lay.rect.width and lay.rect.height and lay.channel(0) is not None])
        self.made: dict[int, tuple[Any, int]] = {}  # by the layer's id()
        self.held = 0
        self.pool = ThreadPoolExecutor(max(1, min(8, (os.cpu_count() or 1) - 1)))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.pool.shutdown(cancel_futures=True)

    def _one_more(self) -> bool:
        lay = next(self.next, None)
        if lay is None:
            return False
        many = lay.rect.width * lay.rect.height
        self.made[id(lay)] = self.pool.submit(_layer_pixels, lay, self.mode), many
        self.held += many
        return True

    def pixels(self, lay: psd.Layer) -> np.ndarray:
        while id(lay) not in self.made or self.held < self.MOST:
            if not self._one_more():
                break
        job, many = self.made.pop(id(lay), (None, 0))
        self.held -= many
        return job.result() if job else _layer_pixels(lay, self.mode)


def _layer_in(p: Picture, doc: psd.Document, node: psd.Node, group: int | None, flat: set[str], ahead: _Ahead) -> int:
    c, lay = p.canvas, node.layer
    note: dict[str, Any] = {}
    if node.children is not None:
        blend = (lay.group.blend if lay.group and lay.group.blend else lay.blend)
        number = c.add("pass" if blend == b"pass" else "group", name=lay.name, group=group)
    else:
        kind, _, key = lay.kind.partition(":")
        blend = lay.blend
        made = _adjustment(lay, key.encode("latin-1")) if kind == "adjustment" else None
        if made:
            (engine, values), note["adjust"] = made
            number = c.add(engine, values, name=lay.name, group=group)
        else:
            number = c.add("pixels", name=lay.name, group=group)
            h, w = lay.rect.height, lay.rect.width
            if w and h and lay.channel(0) is not None:
                c.put(number, lay.rect.left, lay.rect.top, ahead.pixels(lay))
            if kind != "pixels":
                flat.add(kind)
    if {b.key for b in lay.blocks} & {b"lfx2", b"lrFX", b"lmfx", b"lfxs"}:
        flat.add("style")
    if lay.kind != "shape" and {b.key for b in lay.blocks} & {b"vmsk", b"vsms"}:
        flat.add("vector")
    mask_at = (0, 0)
    m = lay.masks.user if lay.masks else None
    pixels = lay.channel(-2)
    if m is not None and pixels is not None:
        share = 1.0 if m.density is None else m.density / 255
        outside = 1 - share + share * m.default_color / 255
        c.set_mask(number, outside)
        if m.rect.width and m.rect.height:
            x = pixels.pixels()[..., None]
            if share < 1:
                x = to_type(1 - share + share * (x / np.float32(FULL[p.bits])), p.bits)
            c.put(number, m.rect.left, m.rect.top, np.ascontiguousarray(x), mask=True)
        c.set(number, masked=not m.flags & 2)
    with contextlib.suppress(ValueError):  # a blend mode nobody knows shows as Normal
        c.set(number, mode="normal" if blend == b"pass" else blend.decode("latin-1"))
    key = len(p.kept)
    c.set(number, opacity=lay.opacity / 255, fill=lay.fill_opacity / 255, shown=lay.visible, clipped=lay.clipping,
          note=json.dumps({**note, "psd": key}))
    now = _find(c.layers(), number)
    p.kept[key] = Kept(lay, node.end, (now.get("stamp"), now.get("mask_stamp")), now.get("at", (0, 0)),
                       now.get("mask_at", mask_at))
    return number


def _find(nodes: list[dict], number: int) -> dict:
    todo = list(nodes)
    while todo:
        n = todo.pop()
        if n["id"] == number:
            return n
        todo.extend(n.get("layers", ()))
    raise KeyError(number)


def _adjustment(lay: psd.Layer, key: bytes) -> tuple[tuple[str, Any], list] | None:
    """((engine kind, values), [our kind, its settings]) of an adjustment layer; None for one we can't show."""
    from . import adjust
    block = next((b for b in lay.blocks if b.key.strip() == key.strip()), None)
    if block is None:
        return None
    try:
        got = adjust.from_psd(block.key, block.data)
        return None if got is None else (adjust.engine(*got), list(got))
    except ValueError:
        return None


def save_psd(p: Picture, path: str | os.PathLike[str], progress: Progress = None) -> list[str]:
    """Writes every layer as a PSD (or PSB, by the name's ending). Returns what couldn't be kept, in plain words."""
    path = Path(path)
    step = progress or (lambda f: None)
    big = path.suffix.lower() == ".psb"
    w, h = p.size
    if not big and max(w, h) > psd.MAX_PSD:
        raise PhotoError("A PSD is at most 30,000 pixels each way: save it as a PSB")
    said: list[str] = []
    grey = p.source is not None and p.source.mode == psd.GRAYSCALE and _all_grey(p)
    out: list[psd.Layer] = []
    total = max(1, sum(1 for _ in p.layers()))
    left_out: list[str] = []

    def record(n: dict) -> psd.Layer | None:
        note = note_of(n)
        if note.get("made", {}).get("as") == "source":
            return None
        kept = p.kept.get(note.get("psd"))
        same = kept is not None and kept.stamps[0] == n.get("stamp")
        base = kept.layer if kept else psd.Layer("")
        keeps = kept is not None and (n["kind"] in ("group", "pass") or (same and "adjust" not in note))
        lay = replace(base, name=n["name"], opacity=round(n["opacity"] * 255), fill_opacity=round(n["fill"] * 255),
                      visible=n["shown"], clipping=n["clipped"], blend=_key(n))
        channels: list[psd.Channel] = []
        if n["kind"] in ("group", "pass"):
            channels = [ch for ch in lay.channels if ch.id >= -1]
        elif "adjust" in note:
            from . import adjust
            blocks = adjust.to_psd(*note["adjust"])
            if blocks is None:
                left_out.append(n["name"])
                return None
            own = [b for b in lay.blocks if b.key not in psd._ADJUSTMENTS]
            lay = replace(lay, rect=psd.Rect(0, 0, 0, 0), blocks=(*(psd.Block(*b) for b in blocks), *own))
            channels = [psd.Channel(i, 0, 0, p.bits, psd.RAW, array=np.empty((0, 0), TYPES[p.bits])) for i in (-1, 0, 1, 2)]
        elif n["kind"] == "pixels" and keeps:
            dx, dy = n["at"][0] - kept.at[0], n["at"][1] - kept.at[1]
            r = lay.rect
            lay = replace(lay, rect=psd.Rect(r.top + dy, r.left + dx, r.bottom + dy, r.right + dx))
            channels = [ch for ch in lay.channels if ch.id >= -1]
            if (dx or dy) and lay.kind in ("text", "shape", "smart_object"):
                lay = replace(lay, blocks=_only_pixels(lay.blocks))  # they hold their own place
        elif n["kind"] in ("pixels", "fill"):
            lay = replace(lay, blocks=_only_pixels(lay.blocks))
            x, left, top = _pixels_of(p, n)
            lay = replace(lay, rect=psd.Rect(top, left, top + x.shape[0], left + x.shape[1]))
            ids = (-1, 0) if grey else (-1, 0, 1, 2)
            channels = [_channel(i, x[..., 3 if i < 0 else i], p.bits) for i in ids]
        else:
            left_out.append(n["name"])
            return None
        masks, extra = _mask_of(p, n, kept)
        return replace(lay, channels=(*channels, *extra), masks=masks)

    def walk(nodes: list[dict]) -> None:
        for n in nodes:
            lay = record(n)
            step(min(0.6, 0.6 * len(out) / total))
            if lay is None:
                continue
            if "layers" in n:
                kept = p.kept.get(note_of(n).get("psd"))
                out.append(kept.end if kept and kept.end else psd.Layer("</Layer group>", group=psd.Group(3), channels=_none(p)))
                walk(n["layers"])
                old = lay.group
                lay = replace(lay, group=psd.Group(old.kind if old else 1, _key(n, inner=True), old.subtype if old else None,
                                                   old.tag if old else b"lsct"), channels=lay.channels or _none(p))
            out.append(lay)
    walk(p.canvas.layers())
    whole = p.flat(lambda f: step(0.6 + 0.2 * f))
    clear = bool((whole[..., 3] != FULL[p.bits]).any())
    planes = [whole[..., i] for i in ((0,) if grey else (0, 1, 2))] + ([whole[..., 3]] if clear else [])
    doc = p.source or psd.Document(w, h, p.bits, psd.RGB, 3)
    if doc.mode == psd.GRAYSCALE and not grey:
        doc = replace(doc, mode=psd.RGB)
        doc = doc.with_icc_profile(None)  # it was one for grey
    merged = psd.Merged(w, h, p.bits, len(planes), psd.RLE, array=np.stack(planes))
    doc = replace(doc, width=w, height=h, depth=p.bits, version=2 if big else 1, channels=len(planes), layers=tuple(out),
                  merged=merged, merged_transparency=clear, layer_holder=b"" if p.bits == 8 else doc.layer_holder)
    if p.icc != doc.icc_profile and not (doc.icc_profile is None and grey):
        doc = doc.with_icc_profile(p.icc)
    if p.exif and not doc.resource(EXIF):
        doc = doc.with_resource(EXIF, _details(p))
    doc = doc.with_resolution(replace(doc.resolution, h=p.dpi, v=p.dpi) if doc.resolution else psd.Resolution(p.dpi, p.dpi))
    try:
        psd.write(doc, path)
    except psd.PsdError as e:
        raise PhotoError(f"Can't save it: {e}") from None
    step(1.0)
    notes = [note_of(n) for n, _ in p.layers()]
    if any({"text", "shape", "style", "filters", "file", "vector"} & n.keys() for n in notes):
        said.append("Text, shapes, styles and filters are saved as pixels: keep a .lpphoto to change them later")
    if left_out:
        said.append("Photoshop has no such adjustment, left out of the file: " + ", ".join(left_out))
    return said


def _key(n: dict, inner: bool = False) -> bytes:
    """A layer's blend mode as Photoshop's key; a group that passes through says so in both its records."""
    if n["kind"] == "pass" and inner:
        return b"pass"
    keys = dict(canvas_type().modes())
    return keys[n["mode"]].encode("latin-1")


def _only_pixels(blocks: tuple[psd.Block, ...]) -> tuple[psd.Block, ...]:
    """The blocks a layer can keep once its pixels are others: not the text or object they were drawn from."""
    gone = psd._TEXT | psd._SHAPE | psd._SMART | psd._FILLS
    return tuple(b for b in blocks if b.key not in gone)


def _none(p: Picture) -> tuple[psd.Channel, ...]:
    """The four empty channels a record without pixels has."""
    return tuple(psd.Channel(i, 0, 0, p.bits, psd.RAW, array=np.empty((0, 0), TYPES[p.bits])) for i in (-1, 0, 1, 2))


def _channel(i: int, x: np.ndarray, bits: int) -> psd.Channel:
    h, w = x.shape
    return psd.Channel(i, w, h, bits, psd.RLE if bits == 8 else psd.ZIP_PREDICTED, array=np.ascontiguousarray(x))


def _all_grey(p: Picture) -> bool:
    c = p.canvas
    for n, _ in p.layers():
        if n["kind"] == "pixels" and (b := c.bounds(n["id"])):
            x = c.get(n["id"], *b)
            if (x[..., 0] != x[..., 1]).any() or (x[..., 1] != x[..., 2]).any():
                return False
        elif n["kind"] == "fill" and len(set(n["values"][:3])) > 1:
            return False
    return True


def _pixels_of(p: Picture, n: dict) -> tuple[np.ndarray, int, int]:
    """(samples, left, top) of what a layer holds, without clear rows and columns round it."""
    if n["kind"] == "fill":
        w, h = p.size
        return np.broadcast_to(to_type(np.array(n["values"], np.float32), p.bits), (h, w, 4)), 0, 0
    box = p.canvas.bounds(n["id"])
    if box is None:
        return np.empty((0, 0, 4), TYPES[p.bits]), 0, 0
    x = p.canvas.get(n["id"], *box)
    rows, cols = np.flatnonzero(x[..., 3].any(1)), np.flatnonzero(x[..., 3].any(0))
    if not len(rows):
        return np.empty((0, 0, 4), TYPES[p.bits]), 0, 0
    return x[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1], box[0] + int(cols[0]), box[1] + int(rows[0])


def _mask_of(p: Picture, n: dict, kept: Kept | None) -> tuple[psd.LayerMasks | None, list[psd.Channel]]:
    if not n["mask"]:
        # a vector mask's own pixels (-3) stay with it
        old = [ch for ch in kept.layer.channels if ch.id < -1] if kept and kept.stamps[1] is None else []
        return (kept.layer.masks if old else None), old
    flags = 0 if n["masked"] else 2
    if kept and kept.stamps[1] == n["mask_stamp"] and kept.layer.masks:
        m = kept.layer.masks
        dx, dy = n["mask_at"][0] - kept.mask_at[0], n["mask_at"][1] - kept.mask_at[1]
        r = m.user.rect
        user = replace(m.user, rect=psd.Rect(r.top + dy, r.left + dx, r.bottom + dy, r.right + dx),
                       flags=m.user.flags & ~2 | flags)
        return replace(m, user=user), [ch for ch in kept.layer.channels if ch.id < -1]
    outside = 255 if n["mask_outside"] >= 0.5 else 0
    box = p.canvas.bounds(n["id"], mask=True) or (0, 0, 0, 0)
    if 0 < n["mask_outside"] < 1:  # Photoshop has black or white outside: the whole picture's worth goes in
        box = (0, 0, *p.size)
    x = p.canvas.get(n["id"], *box, mask=True)[..., 0] if box[2] else np.empty((0, 0), TYPES[p.bits])
    user = psd.Mask(psd.Rect(box[1], box[0], box[1] + box[3], box[0] + box[2]), outside, flags)
    return psd.LayerMasks(user), [_channel(-2, x, p.bits)]


# ---------------------------------------------------------------- the editor's own file

def save_own(p: Picture, path: str | os.PathLike[str], progress: Progress = None) -> None:
    from .drawn import settled
    c = p.canvas
    w, h = p.size
    step = progress or (lambda f: None)
    total = max(1, sum(1 for _ in p.layers()))
    done = [0]

    def clean(n: dict) -> dict:
        out = {k: n[k] for k in ("name", "kind", "mode", "opacity", "fill", "shown", "clipped")}
        note = {k: v for k, v in settled(n).items() if k != "psd"}
        if note:
            out["settings"] = note
        if n["kind"] in ("fill", "matrix", "hsl"):
            out["values"] = n["values"]
        if n["mask"]:
            out["mask"] = {"outside": n["mask_outside"], "used": n["masked"]}
        if "layers" in n:
            out["layers"] = [clean(k) for k in n["layers"]]
        out["number"] = n["id"]
        return out

    def arrays(z: zipfile.ZipFile, nodes: list[dict], described: list[dict]) -> None:
        for n, d in zip(nodes, described):
            for mask in (False, True):
                if not (n["mask"] if mask else n["kind"] == "pixels") or (box := c.bounds(n["id"], mask=mask)) is None:
                    continue
                (d["mask"] if mask else d)["at"] = [box[0], box[1]]
                with z.open(f"{n['id']}{'-mask' if mask else ''}.npy", "w", force_zip64=True) as f:
                    x = c.get(n["id"], *box, mask=mask)
                    np.lib.format.write_array_header_1_0(f, np.lib.format.header_data_from_array_1_0(x))
                    for y in range(0, len(x), BAND):
                        f.write(x[y:y + BAND].data)
            done[0] += 1
            step(0.9 * done[0] / total)
            if "layers" in n:
                arrays(z, n["layers"], d["layers"])

    def write(part: Path) -> None:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            nodes = c.layers()
            described = [clean(n) for n in nodes]
            arrays(z, nodes, described)
            about = {"format": "Latheport photo", "version": VERSION, "width": w, "height": h, "bits": p.bits, "dpi": p.dpi,
                     "linear": p.linear, "layers": described}
            z.writestr("picture.json", json.dumps(about, indent=1, ensure_ascii=False))
            if p.icc:
                z.writestr("profile.icc", p.icc)
            if p.exif:
                z.writestr("details.exif", _details(p))
            buf = io.BytesIO()
            look(p, 1024).save(buf, "PNG")
            z.writestr("look.png", buf.getvalue(), zipfile.ZIP_STORED)
    _whole(Path(path), write)
    step(1.0)


def _from_own(cls: type[Picture], path: Path, step: Callable[[float], None]) -> Picture:
    try:
        with zipfile.ZipFile(path) as z:
            about = json.loads(_read(z, "picture.json", 64 << 20))
            if about.get("format") != "Latheport photo":
                raise PhotoError(f"{path.name} isn't one of this editor's pictures")
            if int(about["version"]) > VERSION:
                raise PhotoError(f"{path.name} was saved by a newer Latheport")
            w, h, bits = int(about["width"]), int(about["height"]), int(about["bits"])
            _fits(w, h)
            c = canvas_type()(w, h, bits)
            icc = _read(z, "profile.icc", 64 << 20) if "profile.icc" in z.namelist() else None
            p = cls(c, path, icc, float(about.get("dpi", 72)), bool(about.get("linear")))
            p.exif = details_of(_read(z, "details.exif", 64 << 20)) if "details.exif" in z.namelist() else None
            todo = [(d, None, 0) for d in reversed(about["layers"])]
            count = 0
            numbers: dict[int, int] = {}
            while todo:
                d, group, depth = todo.pop()
                if depth > 100:
                    raise PhotoError("Groups are nested more than 100 deep")
                note = _checked(d.get("settings") or {})
                kind, values = d["kind"], d.get("values")
                if "adjust" in note:
                    from . import adjust
                    name, settings = note["adjust"]
                    note["adjust"] = [name, adjust.clean(name, settings)]
                    kind, values = adjust.engine(*note["adjust"])
                n = c.add(kind, values, name=str(d["name"]), group=group)
                number = int(d["number"])
                numbers[number] = n
                if kind == "pixels" and "at" in d:
                    c.put(n, *map(int, d["at"]), _array(z, f"{number}.npy", bits, 4))
                if mask := d.get("mask"):
                    c.set_mask(n, float(mask["outside"]))
                    if "at" in mask:
                        c.put(n, *map(int, mask["at"]), _array(z, f"{number}-mask.npy", bits, 1), mask=True)
                    c.set(n, masked=bool(mask["used"]))
                c.set(n, mode=d["mode"], opacity=float(d["opacity"]), fill=float(d["fill"]), shown=bool(d["shown"]),
                      clipped=bool(d["clipped"]), note=json.dumps(note) if note else "")
                count += 1
                step(min(1.0, count / max(1, len(z.namelist()))))
                todo.extend((k, n, depth + 1) for k in reversed(d.get("layers", ())))
            from .drawn import relink
            relink(p, numbers)
            return p
    except PhotoError:
        raise
    except (OSError, zipfile.BadZipFile, KeyError, TypeError, ValueError, AttributeError, EOFError, RecursionError,
            struct.error, NotImplementedError) as e:
        raise PhotoError(f"{path.name} is damaged ({e or type(e).__name__})") from None


def _are_numbers(v: Any, many: int) -> bool:
    return isinstance(v, list) and len(v) == many and all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)


def _checked(note: dict[str, Any]) -> dict[str, Any]:
    """A layer's settings as a file has them, when they can be used."""
    if not isinstance(note, dict):
        raise PhotoError("A layer's settings aren't laid out as they should be")
    if "filters" in note:
        from . import effects
        note["filters"] = [[name, effects.clean(name, s)] for name, s in note["filters"]]
    for key in ("text", "shape", "style", "made", "file", "vector"):
        s = note.get(key, {})
        if not isinstance(s, dict) or not _are_numbers(s.get("matrix") or [0.0] * 9, 9):
            raise PhotoError("A layer's settings aren't laid out as they should be")
        if key != "file" and not all(_are_numbers(part, 3) for part in s.get("path", ())):
            raise PhotoError("A layer's settings aren't laid out as they should be")
    if "file" in note:
        from . import linked
        s = note["file"]
        if not isinstance(s.get("path"), str) or not linked.local(s["path"]):
            del note["file"]  # its pixels stay
        elif s.get("raw") is not None:
            s["raw"] = linked.clean(s["raw"])
    return note


def _read(z: zipfile.ZipFile, name: str, most: int) -> bytes:
    with z.open(name) as f:
        data = f.read(most + 1)
    if len(data) > most:
        raise PhotoError(f"{name} in the file is too big")
    return data


def _array(z: zipfile.ZipFile, name: str, bits: int, channels: int) -> np.ndarray:
    with z.open(name) as f:
        if np.lib.format.read_magic(f) != (1, 0):
            raise PhotoError(f"{name} in the file isn't laid out as it should be")
        shape, fortran, dtype = np.lib.format.read_array_header_1_0(f)
        if fortran or dtype != TYPES[bits] or len(shape) != 3 or shape[2] != channels:
            raise PhotoError(f"{name} in the file isn't laid out as it should be")
        _fits(shape[1], shape[0])
        row = shape[1] * channels * dtype.itemsize
        if z.getinfo(name).file_size < shape[0] * row:  # before room is made for it
            raise PhotoError(f"{name} in the file is cut short")
        out = np.empty(shape, dtype)
        for y in range(0, shape[0], BAND):
            part = f.read(row * min(BAND, shape[0] - y))
            out[y:y + BAND] = np.frombuffer(part, dtype).reshape(-1, *shape[1:])
        return out


# ---------------------------------------------------------------- everything else

@dataclass(frozen=True)
class Kind:
    name: str
    ext: str
    bits: int = 8

    @property
    def filter(self) -> str:
        return f"{self.name} (*.{self.ext})"


KINDS = (Kind("Latheport photo, layers kept", "lpphoto", 32), Kind("Photoshop, layers kept", "psd", 32),
         Kind("Photoshop large document, layers kept", "psb", 32), Kind("PNG", "png", 16), Kind("JPEG", "jpg"),
         Kind("TIFF", "tiff", 16), Kind("WebP", "webp"), Kind("AVIF", "avif"), Kind("HEIC", "heic"),
         Kind("JPEG XL", "jxl", 16), Kind("OpenEXR", "exr", 32), Kind("Radiance HDR", "hdr", 32), Kind("BMP", "bmp"),
         Kind("GIF", "gif"), Kind("Targa", "tga"), Kind("PDF", "pdf"))
FILTERS = ";;".join(k.filter for k in KINDS)
SAME = {"jpeg": "jpg", "tif": "tiff", "jpe": "jpg"}


def kind_of(path: str | os.PathLike[str]) -> Kind:
    ext = Path(path).suffix.lower().lstrip(".")
    for k in KINDS:
        if k.ext == SAME.get(ext, ext):
            return k
    raise PhotoError(f"A name that ends in .{ext or '?'} isn't one the photo editor writes")


DETAILED = ("jpg", "png", "webp", "avif", "heic", "jxl")  # the kinds the photo's details are written in


def save(p: Picture, path: str | os.PathLike[str], progress: Progress = None, quality: int = 92) -> list[str]:
    """Writes the picture as its name ends. Returns what the file couldn't keep, in plain words."""
    path, kind = Path(path), kind_of(path)
    if kind.ext == "lpphoto":
        save_own(p, path, progress)
        return []
    if kind.ext in ("psd", "psb"):
        return save_psd(p, path, progress)
    said = ["The layers are mixed into one"] if sum(1 for _ in p.layers()) > 1 else []
    if p.exif and (kind.ext not in DETAILED or kind.ext == "jpg" and len(p.exif) > 65_000):  # a JPEG's most is 64 KB
        said.append(f"The photo's details (date, camera, place) aren't in the {kind.name}")
    x = p.flat(lambda f: progress(f * 0.5) if progress else None)
    if kind.ext in ("exr", "hdr", "png", "tiff") or kind.ext == "jxl" and p.bits > 8:
        _whole(path, lambda part: _with_pixport(p, x, part, kind.ext, quality))
    else:
        if p.bits > 8:
            said.append(f"A {kind.name} has 8 bits a channel: the picture's {p.bits} are rounded to it")
        _whole(path, lambda part: _save_pillow(p, x, part, kind.ext, quality, said))
    if progress:
        progress(1.0)
    return said


def encoded(p: Picture, x: np.ndarray, bits: int) -> np.ndarray:
    """The picture's samples at 8 or 16 bits, linear light with the sRGB curve put on."""
    if p.bits == bits:
        return x
    f = x.astype(np.float32) / FULL[p.bits]
    if p.linear:
        from pixport.image import linear_to_srgb
        f[..., :3] = linear_to_srgb(np.clip(f[..., :3], 0, 1))
    return to_type(f, bits)


def _with_pixport(p: Picture, x: np.ndarray, part: Path, ext: str, quality: int) -> None:
    import pixport
    meta: dict[str, Any] = {"dpi": (p.dpi, p.dpi), "bits": p.bits}
    if ext in ("exr", "hdr"):
        f = x.astype(np.float32) / FULL[p.bits]
        img = pixport.Image(f if ext == "exr" else f[..., :3], "linear" if p.linear else "srgb", meta)
        pixport.write(img, part, ext)
        return
    icc = p.icc if p.icc and not p.linear else None
    solid = not (x[..., 3] != FULL[p.bits]).any()
    y = encoded(p, x, 8 if p.bits == 8 and ext != "jxl" else 16)
    y = np.ascontiguousarray(y[..., :3]) if solid else y
    if ext in ("png", "tiff"):
        from pixport import png, tiffwrite
        part.write_bytes(png.encode(y, exif=_details(p), icc=icc, dpi=p.dpi) if ext == "png" else tiffwrite.encode(y, icc=icc, dpi=p.dpi))
        return
    if icc:
        meta["icc"] = icc
    if p.exif:
        meta["exif"] = _details(p)
    pixport.write(pixport.Image(y.astype(np.float32) / 65535, "srgb", meta), part, ext, quality=quality)


def _save_pillow(p: Picture, x: np.ndarray, part: Path, ext: str, quality: int, said: list[str]) -> None:
    from PIL import Image

    from ..converters import images
    y = encoded(p, x, 8)
    solid = not (y[..., 3] != 255).any()
    if not solid and ext in ("jpg", "bmp", "pdf"):
        said.append("Clear parts are white in this format")
        a = y[..., 3:].astype(np.float32) / 255
        y = np.concatenate([np.round(y[..., :3] * a + 255 * (1 - a)).astype(np.uint8), y[..., 3:]], -1)
        solid = True
    img = Image.fromarray(np.ascontiguousarray(y[..., :3] if solid else y))
    info: dict[str, Any] = {}
    if p.icc and not p.linear and ext in ("jpg", "png", "webp", "tiff", "avif", "heic"):
        info["icc_profile"] = p.icc
    if ext in ("jpg", "png", "tiff", "bmp"):
        info["dpi"] = (p.dpi, p.dpi)
    if ext in ("jpg", "webp", "avif", "heic"):
        info["quality"] = quality
        if p.exif and (ext != "jpg" or len(p.exif) <= 65_000):
            info["exif"] = b"Exif\0\0" + _details(p)
    if ext == "jxl":
        _with_pixport(p, x, part, ext, quality)
        return
    images.save_image(img, part, ext, info=info)


def look(p: Picture, most: int) -> Any:
    """The picture as a Pillow image at most `most` pixels each way (8 bits)."""
    from PIL import Image
    level = 0
    while max(p.size) >> (level + 1) >= most and level + 1 < p.canvas.LEVELS:
        level += 1
    x = encoded(p, p.flat(level=level), 8)
    img = Image.fromarray(x)
    img.thumbnail((most, most), Image.Resampling.LANCZOS)
    return img


def _whole(path: Path, write: Callable[[Path], None]) -> None:
    """Writes beside the file and puts it in place when whole: a save that fails leaves what was there."""
    try:
        fd, name = tempfile.mkstemp(path.suffix, ".saving-", path.parent)
    except OSError as e:
        raise PhotoError(f"Can't write in that folder: {e.strerror or e}") from None
    os.close(fd)
    part = Path(name)
    try:
        write(part)
        os.replace(part, path)
    except PhotoError:
        part.unlink(missing_ok=True)
        raise
    except OSError as e:
        part.unlink(missing_ok=True)
        raise PhotoError(f"Can't save it: {e.strerror or e}") from None
    except BaseException:
        part.unlink(missing_ok=True)
        raise
