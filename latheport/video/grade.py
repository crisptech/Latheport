"""A clip's colour settings as one table (33 entries a side) that the graphics card looks every pixel up in.

The steps, in this order, on colours as the screen shows them (0 to 1): exposure, warmth and tint (as light, so a stop is
twice as much of it), contrast about the middle grey, highlights and shadows, the wheels for dark, middle and bright parts,
curves, saturation and vibrance, and a look from a .cube file."""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..photo import adjust

SIDE = 33
GREY = 0.46  # 18 % grey as the screen shows it
LUMA = np.array([0.2126, 0.7152, 0.0722])
NAMES = ("exposure", "contrast", "highlights", "shadows", "warmth", "tint", "saturation", "vibrance", "lift_hue", "lift_much", "lift",
         "gamma_hue", "gamma_much", "gamma", "gain_hue", "gain_much", "gain", "look_much")
RANGE = {"only_near": 15.0, "only_soft": 10.0}  # which colours are changed
NOTHING = {n: 100.0 if n in ("saturation", "look_much") else 0.0 for n in NAMES}
CURVES = ("rgb", "red", "green", "blue")

Curves = tuple[tuple[str, tuple[tuple[float, float], ...]], ...]


@lru_cache(maxsize=1)
def _grid() -> np.ndarray:
    g = np.linspace(0.0, 1.0, SIDE)
    b, gr, r = np.meshgrid(g, g, g, indexing="ij")
    return np.stack([r, gr, b], -1)


@lru_cache(maxsize=16)
def _look(path: str, _stamp: int) -> np.ndarray:
    """A .cube file's table, by blue, green, red (one for each colour alone: made into a whole one)."""
    v = adjust.lut_values(adjust.read_cube(Path(path).read_text("utf-8", errors="replace")))
    if v.ndim == 4:
        return v
    n = len(v)
    x = _grid() * (n - 1)
    i = np.minimum(x.astype(int), n - 2)
    out = np.empty(x.shape)
    for c in range(3):
        k = x[..., c] - i[..., c]
        out[..., c] = v[i[..., c], c] * (1 - k) + v[i[..., c] + 1, c] * k
    return out


def through(table: np.ndarray, rgb: np.ndarray) -> np.ndarray:
    """Colours looked up in a table by blue, green, red, between its entries on straight lines."""
    n = table.shape[0]
    x = np.clip(rgb, 0.0, 1.0) * (n - 1)
    i = np.minimum(x.astype(int), n - 2)
    k = x - i
    out = np.zeros(rgb.shape)
    for corner in range(8):
        d = [(corner >> c) & 1 for c in range(3)]
        w = np.ones(rgb.shape[:-1])
        for c in range(3):
            w = w * (k[..., c] if d[c] else 1 - k[..., c])
        out += w[..., None] * table[i[..., 2] + d[2], i[..., 1] + d[1], i[..., 0] + d[0]]
    return out


def _towards(hue: float, much: float) -> np.ndarray:
    """How much more or less of each colour a wheel turned this way adds, as bright as before."""
    v = np.array([math.cos(math.radians(hue - a)) for a in (0.0, 120.0, 240.0)]) * much / 100.0
    return v - v @ LUMA


def stamp(path: str) -> int:
    try:
        return Path(path).stat().st_mtime_ns
    except OSError:
        return 0


def wanted(values: dict[str, float], look: str = "", curves: Curves = ()) -> bool:
    """Whether these settings change anything."""
    return bool(curves) or any(values.get(n, d) != d for n, d in NOTHING.items() if n != "look_much" and not n.endswith("_hue")) or (
        bool(look) and values.get("look_much", 100.0) > 0)


def _lab(x: np.ndarray) -> np.ndarray:
    """Oklab: distances in it are about as large as they look."""
    lin = adjust._srgb_to_lin(x)
    lms = np.cbrt(lin @ np.array([[0.4122214708, 0.2119034982, 0.0883024619], [0.5363325363, 0.6806995451, 0.2817188376], [0.0514459929, 0.1073969566, 0.6299787005]]))
    return lms @ np.array([[0.2104542553, 1.9779984951, 0.0259040371], [0.7936177850, -2.4285922050, 0.7827717662], [-0.0040720468, 0.4505937099, -0.8086757660]])


def chosen(x: np.ndarray, only: tuple[float, ...], near: float, soft: float) -> np.ndarray:
    """How much colours belong to the range around one: 1 within `near` (0 to 100) of it, 0 from `soft` farther on. How bright
    they are counts a third."""
    d = (_lab(x) - _lab(np.array(only, np.float64))) * (0.35, 1.0, 1.0)
    far = np.sqrt((d * d).sum(-1)) / 0.4 * 100
    k = np.clip((near + max(soft, 1.0) - far) / max(soft, 1.0), 0.0, 1.0)
    return (k * k * (3 - 2 * k))[..., None]


def table(values: dict[str, float], look: str = "", curves: Curves = (), only: tuple[float, ...] | None = None, show: bool = False) -> np.ndarray:
    """The settings as float32 (SIDE, SIDE, SIDE, 4) by blue, green, red. ValueError or OSError for a look that can't be read.
    `only`: a colour; what isn't like it stays as it is, or, with `show`, turns grey."""
    v = {**NOTHING, **RANGE, **values}
    x = _grid()
    if v["exposure"] or v["warmth"] or v["tint"]:
        warm, tint = v["warmth"] / 100.0, v["tint"] / 100.0
        stops = np.array([0.6 * warm + 0.2 * tint, -0.4 * tint, -0.6 * warm + 0.2 * tint])
        stops = stops - math.log2(float(LUMA @ np.exp2(stops)))  # grey stays as bright
        x = adjust._lin_to_srgb(np.clip(adjust._srgb_to_lin(x) * np.exp2(v["exposure"] + stops), 0.0, 1.0))
    if v["contrast"]:
        k = 2.0 ** (v["contrast"] / 100.0 * 1.3)
        x = np.where(x < GREY, GREY * (x / GREY) ** k, 1.0 - (1.0 - GREY) * ((1.0 - x) / (1.0 - GREY)) ** k)
    if v["highlights"] or v["shadows"]:
        y = (x @ LUMA)[..., None]
        x = x + v["highlights"] / 100.0 * y * y * (1.0 - y) + v["shadows"] / 100.0 * y * (1.0 - y) ** 2
    if any(v[n] for n in ("lift", "lift_much", "gamma", "gamma_much", "gain", "gain_much")):
        lift = v["lift"] / 100.0 * 0.5 + _towards(v["lift_hue"], v["lift_much"]) * 0.5
        gain = 2.0 ** (v["gain"] / 100.0) * (1.0 + _towards(v["gain_hue"], v["gain_much"]))
        gamma = 2.0 ** -(v["gamma"] / 100.0 + _towards(v["gamma_hue"], v["gamma_much"]))
        x = np.clip(np.clip(x, 0.0, 1.0) + lift * (1.0 - np.clip(x, 0.0, 1.0)), 0.0, None) * np.maximum(gain, 0.0)
        x = np.clip(x, 0.0, 1.0) ** gamma
    x = np.clip(x, 0.0, 1.0)
    for name, points in curves:
        xs, ys = zip(*sorted(points), strict=True)
        if len(xs) < 2:
            continue
        which = range(3) if name == "rgb" else (CURVES.index(name) - 1,)
        for c in which:
            x[..., c] = np.clip(adjust._pchip(xs, ys, x[..., c]), 0.0, 1.0)
    if v["saturation"] != 100.0 or v["vibrance"]:
        y = (x @ LUMA)[..., None]
        colourful = (x.max(-1) - x.min(-1))[..., None]
        x = y + (x - y) * (v["saturation"] / 100.0) * (1.0 + v["vibrance"] / 100.0 * (1.0 - colourful))
        x = np.clip(x, 0.0, 1.0)
    if look and v["look_much"] > 0:
        k = v["look_much"] / 100.0
        x = x * (1.0 - k) + through(_look(look, stamp(look)), x) * k
    if only:
        k, was = chosen(_grid(), only, v["only_near"], v["only_soft"]), _grid()
        if show:
            was = 0.2 + 0.3 * np.repeat((was @ LUMA)[..., None], 3, -1)
        x = x * k + was * (1.0 - k)
    out = np.ones((SIDE, SIDE, SIDE, 4), np.float32)
    out[..., :3] = np.clip(x, 0.0, 1.0)
    return out
