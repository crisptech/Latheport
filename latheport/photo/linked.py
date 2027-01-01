"""Layers made from a file: linked pictures, which follow their file when it changes, and camera RAW files, developed anew
from the sensor's own numbers whenever a setting changes.

The settings are in the layer's note as {"file": {"path", "seen": [time, size], "raw": {...} or None, "matrix"}}."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from .adjust import Field
from .document import FULL, PhotoError, Picture, load, to_type

RAW = ("dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf", "pef")
FIELDS = (Field("exposure", "Exposure", -5, 5, 0, 0.05, "EV"), Field("temperature", "Warmth", -100, 100, 0, 1), Field("tint", "Tint", -100, 100, 0, 1),
          Field("highlights", "Highlights", -100, 100, 0, 1), Field("shadows", "Shadows", -100, 100, 0, 1), Field("contrast", "Contrast", -100, 100, 0, 1),
          Field("colour", "Colour", -100, 100, 0, 1))
WHITE = (("camera", "As shot"), ("daylight", "Daylight"), ("auto", "Automatic"))

_lock = threading.Lock()
_held: dict[str, Any] = {}  # the file read last: key and what it holds


def defaults() -> dict[str, Any]:
    return {"white": "camera", **{f.name: f.default for f in FIELDS}}


def clean(s: Any) -> dict[str, Any]:
    """RAW settings as they can be used; ValueError when they can't."""
    if not isinstance(s, dict):
        raise ValueError("The settings of a RAW layer aren't laid out as they should be")  # noqa: TRY004 - as the others here
    out = defaults()
    for f in FIELDS:
        v = s.get(f.name, f.default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v):
            raise ValueError(f"{f.label} isn't a number")
        out[f.name] = min(f.high, max(f.low, float(v)))
    if s.get("white") in dict(WHITE):
        out["white"] = s["white"]
    return out


def is_raw(path: str | Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in RAW


def local(path: str) -> bool:
    """Whether a path is on a drive of this PC. A picture from somebody else may name any path, and only looking at one
    on a server would sign this PC in there."""
    return len(path) > 2 and path[1] == ":" and path[2] in "\\/" and path[0].isascii() and path[0].isalpha()


def seen(path: str) -> list[int] | None:
    """What tells one state of the file from another; None when it isn't there."""
    try:
        s = Path(path).stat()
    except (OSError, ValueError):
        return None
    return [s.st_mtime_ns, s.st_size]


def about(path: str | Path) -> dict[str, Any]:
    """The settings of a layer made from a file."""
    path = str(Path(path).absolute())
    return {"path": path, "seen": seen(path), "raw": defaults() if is_raw(path) else None}


def pixels(s: dict[str, Any], bits: int, linear: bool) -> np.ndarray:
    """The file's picture in the samples of a document, developed as the settings say."""
    path = Path(s["path"])
    if not local(str(path)):
        raise PhotoError("A linked picture has to be on a drive of this PC")
    key = (str(path), tuple(seen(str(path)) or ()), s["raw"] is not None)
    if len(key[1]) == 0:
        raise PhotoError(f"{path.name} isn't there any more")
    with _lock:
        if _held.get("key") != key:
            _held.clear()
            _held.update(key=key, what=_raw(path) if s["raw"] is not None else _flat(path))
        what = _held["what"]
    if s["raw"] is not None:
        x, was = developed(what, s["raw"]), (16, False)
    else:
        x, was = what
    if was == (bits, linear):
        return x
    f = x.astype(np.float32) / FULL[was[0]]
    if was[1] != linear:
        from pixport.image import linear_to_srgb, srgb_to_linear
        f[..., :3] = srgb_to_linear(f[..., :3]) if linear else linear_to_srgb(np.clip(f[..., :3], 0, 1))
    return to_type(f, bits)


def _flat(path: Path) -> tuple[np.ndarray, tuple[int, bool]]:
    if path.suffix.lower() in (".psd", ".psb", ".lpphoto"):
        p = Picture.open(path)
        return p.flat(), (p.bits, p.linear)
    x, _, _, linear = load(path)
    return x, ({"uint8": 8, "uint16": 16}.get(x.dtype.name, 32), linear)


def _raw(path: Path) -> Any:
    import pixport
    from pixport import raw
    from pixport.errors import PixportError
    try:
        return raw.decode(path, pixport.detect(path))
    except (PixportError, KeyError, OSError) as e:
        raise PhotoError(f"{path.name}: {e}") from None


def developed(data: Any, s: dict[str, Any]) -> np.ndarray:
    """A RAW file's picture: rows x columns x 4, 16 bits. White balance and exposure work on the sensor's numbers, the rest
    on the finished picture. With every setting at 0 it is what opening the file gives."""
    from pixport.raw.develop import daylight_wb, develop
    s = clean(s)
    white = s["white"]
    warm, tint = 2 ** (s["temperature"] / 100), 2 ** (s["tint"] / 200)
    gain = None
    if white != "camera" or warm != 1 or tint != 1:  # as bright as it was, whatever the white is
        if "gain" not in data.metadata:
            data.metadata["gain"] = develop(data).metadata["gain"]
        gain = data.metadata["gain"]
    if white != "auto" and (warm != 1 or tint != 1):
        wb = (daylight_wb(data.cam_xyz) if white == "daylight" else None) or data.wb
        data, white = replace(data, wb=(wb[0] * warm * tint, wb[1] / tint, wb[2] / warm * tint)), "camera"
    img = develop(data, white_balance=white, bright=2 ** s["exposure"], gain=gain)
    x = np.asarray(img.to_srgb(16))[..., :3]
    if any(s[k] for k in ("highlights", "shadows", "contrast", "colour")):
        x = _finished(x.astype(np.float32) / 65535, s)
    out = np.full((*x.shape[:2], 4), 65535, np.uint16)
    out[..., :3] = x if x.dtype == np.uint16 else to_type(x, 16)
    return out


def curve(s: dict[str, Any], x: np.ndarray) -> np.ndarray:
    """Where each lightness goes. It always rises, so nothing turns over."""
    y = x + s["shadows"] / 100 * 0.9 * x * (1 - x) ** 3 + s["highlights"] / 100 * 0.9 * x ** 3 * (1 - x)
    return y + s["contrast"] / 100 * (y * y * (3 - 2 * y) - y)


def _finished(x: np.ndarray, s: dict[str, Any]) -> np.ndarray:
    grid = np.linspace(0, 1, 4097, dtype=np.float32)
    table = curve(s, grid)
    for y in range(0, len(x), 256):  # in strips that stay in the processor's cache
        part = x[y:y + 256]
        light = part @ np.array([0.2126, 0.7152, 0.0722], np.float32)
        now = np.interp(light, grid, table).astype(np.float32)
        part *= (now / np.maximum(light, 1e-5))[..., None]
        if s["colour"]:
            part += (part - now[..., None]) * (s["colour"] / 100)
    return np.clip(x, 0, 1, out=x)
