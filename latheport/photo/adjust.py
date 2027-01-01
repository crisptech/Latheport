"""The photo editor's adjustments: what a user sets (curves, levels, ...) turned into one of the canvas's five
adjustment layers, and to and from Photoshop's adjustment blocks. NumPy and the standard library only.

    KINDS[key] -> Kind(title, fields)          in the order of Photoshop's Image > Adjustments menu
    defaults(kind) -> dict                      plain JSON-able params
    clean(kind, params) -> dict                 fills in, clamps, ValueError (a short plain sentence) if unusable
    engine(kind, params) -> (engine kind, values)   for Canvas.add: "tables", "matrix", "mapped", "cube" or "hsl"
    from_psd(key, data) / to_psd(kind, params)  Photoshop blocks (see "Photoshop blocks" below)
    read_cube(text) / write_cube(values, title)  Adobe / IRIDAS .cube LUT files

Values are RGB 0..1 as stored (usually sRGB encoded). Photoshop's own formulas aren't public. These were found by
measuring: 124 adjustment layers made in Photoshop 24.2 over one test picture and compared level by level
(tests/data/photoshop_adjustments.json holds samples of them), vibrance by the whole colour cube at 16 bits
(photoshop_vibrance.json). All come within a few levels of 255.

Formulas (x is a channel value, L = 0.3 R + 0.59 G + 0.11 B on the encoded values):
  brightness  tables: measured curves (_BRIGHT, _CONTRAST), brightness first; with "legacy" straight lines about 127,
              the brightness added before a contrast above 0 and after one below 0
  levels      tables: t = clip((x - in_black) / (in_white - in_black)); out = out_black + t^(1/gamma) (out_white - out_black);
              a channel's own row first, then the master row
  curves      tables: natural cubic spline through the points (it may overshoot them), kept within 0..1 and flat beyond
              the first and last point; a channel's own curve first, then the master curve
  exposure    tables: y = (x^2.2 2^exposure + offset)^(1 / (2.2 gamma))
  vibrance    cube, in linear light, v first (-1..1), with t = min / max, s = 1 - t, m = 1 - (1 - 16 max)^2 below max = 1/16
              (else 1) and f = (2t - 3t^2 + 2t^3 - t^4) (1 - max) m: c' = (max + (c - max) g) k.
              v < 0: g = (1 + v/4) (1 + v (1 - m s (1 + s) / 2)), k = 1 + v f
              v > 0: g = 1 / (1 - u m t (1 - min) 5/6 (1 - 17/35 p)), k = 1 + u f / 4, u = v (1 - (1 - v) p), where
              p = (1 - s^2) times how much the hue is skin's: 1 from 0 to 30 degrees, down to 0 at 45 and at 300.
              Then saturation: Y + (c - Y) (1 + saturation), Y = 0.288 R + 0.712 G. Within 0.2 of a level of 255 at 14
              settings of 44,129 colours each, measured at 16 bits
  hue         hsl for the master sliders; else cube: each range's weight is 1 between its two inner hues and falls to 0 at
              the outer two; lightness first (towards the pixel's own largest or smallest channel for a range, white or
              black for the master), then the hues added up and the saturations' gains multiplied
  balance     tables: black point -shadows below 0, white point 255 - highlights above 0, then a power of
              2^-((midtones + shadows / 2 + highlights / 2) / 100); preserve luminosity takes the largest slider from the
              shadows, the smallest from the highlights and the middle of both ends from the midtones, and leaves the
              shadows and highlights out of the power
  black_white cube: grey = min + (max - min) w(hue), w the six weights/100 interpolated linearly in hue
              between red, yellow, green, cyan, blue, magenta; a tint is that colour brought to the grey's L
  photo_filter cube: XYZ (D50) each times 1 - d + d f, d = density/100, f the colour's own XYZ over white's; preserve
              luminosity gives the result the old L, as the luminosity blend mode does
  mixer       matrix: each output is its three percentages and constant / 100; monochrome puts the grey row on all three
  lut         tables (1D .cube, resampled linearly) or cube (3D .cube, the file's own nodes), mixed by strength
  invert      matrix: 1 - x
  posterise   tables: floor(255 x levels / 256) / (levels - 1), rounded down to a level of 255
  threshold   mapped: L, then 1 where it rounds to the level or more, else 0
  gradient_map mapped: L, then the gradient's colour at that value: straight between stops, or by "smooth" towards a
              cubic with the slope of the two neighbours at each stop
  selective   cube: out = c + w clip(((-1 - ink) black - ink) share, -c, 1 - c); w is max - mid for red, green and blue,
              mid - min for cyan, magenta and yellow, 2 min - 1 for whites, 1 - 2 max for blacks and
              1 - |max - 1/2| - |min - 1/2| for neutrals; share is 1 (absolute) or 1 - c (relative)

Parameters that are not sliders (and so have no Field):
  levels      optional "r", "g", "b": a dict of the five level values for that channel
  curves      "points": {"rgb": [[x, y], ...], "r": ..., "g": ..., "b": ...}, 2 to 19 points each, x and y 0..1
  brightness  "legacy" (bool)
  hue         "colourise" (bool, hue is then 0..360 modulo and saturation 0..100),
              "ranges": {"reds"|"yellows"|"greens"|"cyans"|"blues"|"magentas": {"hue", "saturation", "lightness"}}, each
              with an optional "window": its four hues, 0..360
  balance     "preserve_luminosity" (bool)
  black_white "tint": None or [r, g, b] 0..1
  photo_filter "colour": [r, g, b] 0..1, "preserve_luminosity" (bool)
  mixer       "monochrome" (bool)
  lut         "dims" (1 or 3), "size", "data" (base64 of little endian float32), "title"
  gradient_map "stops": [{"at": 0..1, "colour": [r, g, b]}, ...] (2 to 32), "reverse" (bool), "smooth" (0..1)
  selective   "method": "relative" or "absolute"

Photoshop blocks follow Adobe's "Photoshop File Formats Specification", and Photoshop's own files where that is wrong
or silent (a layer's curves are not laid out as in an .acv file). Read and written: brit and CgEd, levl, curv, expA,
vibA, hue2, blnc, blwh, phfl, mixr, nvrt, post, thrs, grdm and selc. None for the rest, for a gradient of noise, one
with moved midpoints or another way of mixing, a filter colour in another space and curves drawn by hand. Everything
read from a file is checked before use.
"""

from __future__ import annotations

import base64
import binascii
import math
import re
import struct
from itertools import pairwise
from typing import NamedTuple

import numpy as np

STEPS = 4096
LUMA = (0.3, 0.59, 0.11)
VIVID = (0.288, 0.712, 0.0)  # what vibrance and its saturation take as a colour's grey, in linear light
COLOURS = ("reds", "yellows", "greens", "cyans", "blues", "magentas")
RANGES9 = COLOURS + ("whites", "neutrals", "blacks")
MAX_POINTS = 19
MAX_STOPS = 32
MAX_CUBE = 129
CUBE_SIDE = 33  # the side of a cube made for the settings that no table, matrix or hsl layer can hold
MAX_LUT1D = 16384
CUBE_BYTES = 90_000_000  # the longest .cube text read (a 129 point cube is about 60 MB)


class Field(NamedTuple):
    name: str
    label: str
    low: float
    high: float
    default: float
    step: float
    unit: str = ""


class Kind(NamedTuple):
    title: str
    fields: tuple[Field, ...]


def _f(name, label, low, high, default, step=1, unit=""):
    return Field(name, label, low, high, default, step, unit)


_LEVEL_FIELDS = (
    _f("in_black", "Input black", 0, 253, 0), _f("in_white", "Input white", 2, 255, 255),
    _f("gamma", "Gamma", 0.1, 9.99, 1.0, 0.01), _f("out_black", "Output black", 0, 255, 0),
    _f("out_white", "Output white", 0, 255, 255),
)
_BALANCE = tuple(_f(f"{t}_{c}", f"{tl}: {cl}", -100, 100, 0)
                 for t, tl in (("shadows", "Shadows"), ("midtones", "Midtones"), ("highlights", "Highlights"))
                 for c, cl in (("red", "Cyan / Red"), ("green", "Magenta / Green"), ("blue", "Yellow / Blue")))
_MIXER = tuple(_f(f"{o}_{i}", f"{o.title()} from {i}", -200, 200, 100 if o == i else 0, 1, "%")
               for o in ("red", "green", "blue") for i in ("red", "green", "blue")) \
    + tuple(_f(f"{o}_constant", f"{o.title()} constant", -100, 100, 0, 1, "%") for o in ("red", "green", "blue")) \
    + tuple(_f(f"grey_{i}", f"Grey from {i}", -200, 200, d, 1, "%") for i, d in (("red", 40), ("green", 40), ("blue", 20))) \
    + (_f("grey_constant", "Grey constant", -100, 100, 0, 1, "%"),)
_SELECTIVE = tuple(_f(f"{r}_{k}", f"{r.title()}: {k.title()}", -100, 100, 0, 1, "%")
                   for r in RANGES9 for k in ("cyan", "magenta", "yellow", "black"))
_BW_DEFAULT = {"reds": 40, "yellows": 60, "greens": 40, "cyans": 60, "blues": 20, "magentas": 80}

KINDS: dict[str, Kind] = {
    "brightness": Kind("Brightness/Contrast", (_f("brightness", "Brightness", -150, 150, 0),
                                               _f("contrast", "Contrast", -50, 100, 0))),
    "levels": Kind("Levels", _LEVEL_FIELDS),
    "curves": Kind("Curves", ()),
    "exposure": Kind("Exposure", (_f("exposure", "Exposure", -20, 20, 0.0, 0.01, "EV"),
                                  _f("offset", "Offset", -0.5, 0.5, 0.0, 0.0001),
                                  _f("gamma", "Gamma correction", 0.1, 9.99, 1.0, 0.01))),
    "vibrance": Kind("Vibrance", (_f("vibrance", "Vibrance", -100, 100, 0), _f("saturation", "Saturation", -100, 100, 0))),
    "hue": Kind("Hue/Saturation", (_f("hue", "Hue", -180, 180, 0, 1, "deg"), _f("saturation", "Saturation", -100, 100, 0),
                                   _f("lightness", "Lightness", -100, 100, 0))),
    "balance": Kind("Color Balance", _BALANCE),
    "black_white": Kind("Black & White", tuple(_f(c, c.title(), -200, 300, _BW_DEFAULT[c], 1, "%") for c in COLOURS)),
    "photo_filter": Kind("Photo Filter", (_f("density", "Density", 0, 100, 25, 1, "%"),)),
    "mixer": Kind("Channel Mixer", _MIXER),
    "lut": Kind("Color Lookup", (_f("strength", "Strength", 0, 100, 100, 1, "%"),)),
    "invert": Kind("Invert", ()),
    "posterise": Kind("Posterize", (_f("levels", "Levels", 2, 255, 4),)),
    "threshold": Kind("Threshold", (_f("level", "Threshold level", 1, 255, 128),)),
    "gradient_map": Kind("Gradient Map", ()),
    "selective": Kind("Selective Color", _SELECTIVE),
}


# ---------------------------------------------------------------- small helpers

def _number(v, what):
    if isinstance(v, bool) or not isinstance(v, (int, float, np.integer, np.floating)) or not math.isfinite(float(v)):
        raise ValueError(f"{what} must be a number")
    return float(v)


def _bool(v, what):
    if not isinstance(v, (bool, np.bool_)):
        raise ValueError(f"{what} must be true or false")  # noqa: TRY004 - one error type
    return bool(v)


def _colour(v, what):
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise ValueError(f"{what} must be red, green and blue")
    return [min(1.0, max(0.0, _number(c, what))) for c in v]


def _fields_of(kind):
    return KINDS[kind].fields


def _clamped(f, v):
    v = min(f.high, max(f.low, _number(v, f.label)))
    return round(v) if isinstance(f.default, int) else v


def _srgb_to_lin(x):
    x = np.asarray(x, np.float64)
    return np.where(x <= 0.04045, x / 12.92, ((np.maximum(x, 0.04045) + 0.055) / 1.055) ** 2.4)


def _lin_to_srgb(y):
    y = np.asarray(y, np.float64)
    return np.where(y <= 0.0031308, 12.92 * y, 1.055 * np.maximum(y, 0.0031308) ** (1 / 2.4) - 0.055)


def _grid():
    return np.linspace(0.0, 1.0, STEPS + 1)


def _rows(*curves):
    return np.clip(np.stack(curves), 0.0, 1.0).astype(np.float32)


def _luma_matrix():
    return [*LUMA, 0.0] * 3


def _identity():
    return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0]


def _cube_of(fn, n=None):
    n = n or CUBE_SIDE
    g = np.linspace(0.0, 1.0, n)
    b, gg, r = np.meshgrid(g, g, g, indexing="ij")
    out = fn(np.stack([r, gg, b], -1))
    return np.ascontiguousarray(np.clip(out, 0.0, 1.0), dtype=np.float32)


def _luma(rgb):
    return rgb @ np.array(LUMA)


def _hue6(rgb):
    """Hue as 0..6 (an HSL hue over 60 degrees), 0 for greys."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    top, low = rgb.max(-1), rgb.min(-1)
    wide = top - low
    safe = np.where(wide > 0, wide, 1.0)
    h = np.where(top == r, (g - b) / safe, np.where(top == g, (b - r) / safe + 2.0, (r - g) / safe + 4.0))
    return np.where(wide > 0, h, 0.0) % 6.0


def _channel_t(h6):
    """The 0..1 share each of red, green and blue has at hue h6 (0..6), as an array [..., 3]."""
    return np.stack([np.clip(np.abs(((h6 + k) % 6.0) - 3.0) - 1.0, 0.0, 1.0) for k in (0.0, 4.0, 2.0)], -1)


def _hsl(rgb, turn, sat, light):
    """The canvas's own HSL change in NumPy (turn, sat, light broadcast over the pixels)."""
    rgb = np.clip(rgb, 0.0, 1.0)
    low, top = rgb.min(-1), rgb.max(-1)
    mid, wide = (low + top) / 2, top - low
    h = (_hue6(rgb) + turn * 6.0) % 6.0
    room = 1.0 - np.abs(2 * mid - 1)
    wide = np.where(sat <= 0, wide * (1 + sat), np.minimum(wide / np.maximum(1 - sat, 1e-4), room))
    v = mid[..., None] + wide[..., None] * (_channel_t(h) - 0.5)
    li = light[..., None]
    return np.where(li >= 0, v + (1 - v) * li, v * (1 + li))


def _window(h_deg, a, b, c, d):
    """A colour range's weight at a hue: 0 up to a, 1 from b to c, 0 from d on, straight between."""
    x, b, c, d = (h_deg - a) % 360.0, (b - a) % 360.0, (c - a) % 360.0, (d - a) % 360.0
    return np.where(x < b, x / max(b, 1e-9), np.where(x <= c, 1.0, np.clip((d - x) / max(d - c, 1e-9), 0.0, 1.0)))


def _gain(s):
    """What a saturation of -1..1 multiplies the distance between the largest and the smallest channel by."""
    return 1 + s if s <= 0 else 1 / max(1 - s, 1e-4)


def _with_luma(rgb, luma):
    """The colours brought to another L, then towards it until they fit in 0..1 (the W3C's SetLum)."""
    c = rgb + (luma - _luma(rgb))[..., None]
    lum = luma[..., None]
    low, top = c.min(-1, keepdims=True), c.max(-1, keepdims=True)
    c = np.where(low < 0, lum + (c - lum) * lum / np.maximum(lum - low, 1e-9), c)
    return np.where(top > 1, lum + (c - lum) * (1 - lum) / np.maximum(top - lum, 1e-9), c)


# ---------------------------------------------------------------- curves

def _spline(xs, ys, x):
    """The natural cubic spline through the points, level beyond the first and the last."""
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    x = np.clip(x, xs[0], xs[-1])
    h, n = np.diff(xs), len(xs)
    bend = np.zeros(n)  # the second derivative at each point, 0 at the ends
    if n > 2:
        a = np.diag(2 * (h[:-1] + h[1:])) + np.diag(h[1:-1], 1) + np.diag(h[1:-1], -1)
        bend[1:-1] = np.linalg.solve(a, 6 * np.diff(np.diff(ys) / h))
    i = np.clip(np.searchsorted(xs, x, side="right") - 1, 0, n - 2)
    u, v = (xs[i + 1] - x) / h[i], (x - xs[i]) / h[i]
    return u * ys[i] + v * ys[i + 1] + ((u**3 - u) * bend[i] + (v**3 - v) * bend[i + 1]) * h[i] ** 2 / 6


def _between(table, at):
    """The measured curve (0..255) for a slider value: between its neighbours, by a cubic with their slopes."""
    if not at:
        return np.array(_NODES, float)
    table = {**table, 0: _NODES}
    keys = np.array(sorted(table), float)
    vals = np.array([table[k] for k in sorted(table)], float)
    slope = np.gradient(vals, keys, axis=0)
    i = int(np.clip(np.searchsorted(keys, at, side="right") - 1, 0, len(keys) - 2))
    h = keys[i + 1] - keys[i]
    t = (at - keys[i]) / h
    return ((2 * t**3 - 3 * t**2 + 1) * vals[i] + (t**3 - 2 * t**2 + t) * h * slope[i]
            + (3 * t**2 - 2 * t**3) * vals[i + 1] + (t**3 - t**2) * h * slope[i + 1])


# Photoshop 24.2's Brightness/Contrast, read off a grey ramp: the output at each of _NODES for some slider values
_NODES = (0, 8, 16, 24, 32, 48, 64, 80, 96, 112, 128, 144, 160, 176, 192, 208, 224, 240, 248, 252, 255)
_BRIGHT = {
    -150: (0, 3.1, 6.2, 9.3, 12.4, 18.6, 24.9, 31.1, 37.3, 43.5, 49.8, 56.2, 63, 70.6, 79.5, 90.4, 105.6, 131.2, 156.3, 182.7, 255),
    -120: (0, 3.7, 7.5, 11.2, 15, 22.5, 30.1, 37.6, 45.1, 52.6, 60, 67.5, 75.4, 84.3, 94.6, 107.1, 123.8, 150.7, 176.9, 203.5, 255),
    -100: (0, 4.2, 8.6, 12.8, 17.1, 25.6, 34.1, 42.7, 51.2, 59.7, 68.2, 77.1, 87, 98.1, 111.2, 126.7, 146.7, 177.4, 204, 227.7, 255),
    -60: (0, 5.5, 10.9, 16.4, 21.9, 32.9, 43.8, 54.8, 65.8, 76.7, 87.7, 99.1, 111.4, 125.1, 140, 157.9, 178.6, 206.8, 226.1, 240.3, 255),
    -45: (0, 6.1, 12.1, 18.2, 24.1, 36.1, 48.1, 60.3, 72.4, 84.4, 96.4, 108.8, 121.9, 136.2, 151.8, 168.9, 189, 214.3, 231.8, 243.8, 255),
    -30: (0, 6.6, 13.2, 19.9, 26.5, 39.7, 53, 66.2, 79.4, 92.7, 106, 119.4, 133.2, 147.6, 163, 179.7, 198.6, 221.5, 236.7, 246.4, 255),
    -10: (0, 7.5, 15, 22.5, 30, 45, 60.1, 75.1, 90.2, 105.2, 120.1, 134.9, 149.7, 164.7, 180, 195.7, 212.8, 232.5, 243.9, 250.1, 255),
    10: (0, 8.5, 17, 25.5, 34.1, 51.2, 68.2, 85.2, 102.1, 119.2, 136.4, 153.8, 171.1, 188.1, 204.3, 219.5, 233.3, 245.4, 250.8, 253.2, 255),
    20: (0, 9, 18, 27.1, 36.1, 54.3, 72.6, 90.8, 109, 127.2, 145.2, 163.1, 180.5, 197, 212.4, 226.3, 238.3, 248.1, 252.1, 253.8, 255),
    30: (0, 9.7, 19.3, 29, 38.6, 57.9, 77.3, 96.7, 116.1, 135.3, 154, 171.9, 188.9, 204.6, 218.7, 231.1, 241.4, 249.5, 252.7, 254.1, 255),
    50: (0, 11, 22, 32.9, 43.8, 65.7, 87.7, 109.8, 131.5, 152, 171.1, 188.3, 203.5, 216.8, 228.3, 237.9, 245.6, 251.4, 253.5, 254.4, 255),
    60: (0, 11.7, 23.4, 35, 46.7, 70, 93.4, 116.9, 139.7, 160.6, 179.4, 195.8, 209.9, 222, 232.3, 240.7, 247.2, 252, 253.8, 254.5, 255),
    75: (0, 12.8, 25.6, 38.4, 51.3, 77, 102.8, 128.3, 152.1, 173, 191, 206.2, 218.9, 229.3, 237.7, 244.2, 249.2, 252.7, 254, 254.6, 255),
    90: (0, 14.2, 28.2, 42.3, 56.3, 84.7, 113.1, 140.4, 164.8, 185.2, 202.1, 215.9, 227.1, 235.7, 242.3, 247.3, 250.8, 253.3, 254.3, 254.7, 255),
    120: (0, 17.1, 34.1, 51.1, 68.1, 102.4, 136.4, 168.4, 194.1, 213.3, 227.1, 236.9, 243.6, 247.9, 250.6, 252.4, 253.6, 254.4, 254.8, 254.9, 255),
    135: (0, 18.7, 37.4, 56.2, 74.9, 112.4, 149.4, 181.1, 205.3, 222, 233.8, 241.7, 246.6, 249.9, 252, 253.2, 254, 254.7, 254.9, 255, 255),
    150: (0, 20.7, 41.1, 61.6, 82.2, 123.8, 162.2, 193, 214.5, 229, 238.6, 244.8, 248.8, 251.3, 252.8, 253.7, 254.3, 254.9, 255.1, 255.1, 255),
}
_CONTRAST = {
    -50: (0, 10.8, 21.3, 31.4, 41.1, 59.4, 76.2, 91.5, 105.1, 116.9, 127.8, 138.8, 150.7, 164.4, 179.8, 196.7, 215.1, 235, 245.5, 250.9, 255),
    -40: (0, 10.3, 20.3, 29.9, 39.2, 57.2, 73.9, 89, 103.3, 116.1, 127.9, 139.7, 152.5, 166.9, 182, 199, 216.9, 236, 246, 251.1, 255),
    -20: (0, 9.1, 18.1, 26.9, 35.7, 52.7, 69, 84.7, 99.6, 113.9, 127.9, 142, 156.4, 171.3, 186.9, 203.3, 220.4, 238.1, 247.1, 251.6, 255),
    -10: (0, 8.6, 17, 25.4, 33.8, 50.2, 66.3, 82, 97.5, 112.8, 128, 143.1, 158.4, 173.9, 189.7, 205.9, 222.3, 239, 247.5, 251.8, 255),
    10: (0, 7.4, 15, 22.6, 30.2, 45.8, 61.7, 78, 94.5, 111.2, 128, 144.9, 161.6, 178.1, 194.3, 210.1, 225.7, 241, 248.5, 252.2, 255),
    25: (0, 6.7, 13.5, 20.4, 27.5, 42.2, 57.7, 74.3, 91.6, 109.6, 128, 146.5, 164.6, 181.8, 198.2, 213.7, 228.4, 242.5, 249.2, 252.5, 255),
    50: (0, 5.2, 10.7, 16.6, 22.9, 36.6, 51.8, 68.5, 86.9, 107.1, 128.2, 149.2, 169.3, 187.6, 204.2, 219.3, 232.9, 245, 250.5, 253.1, 255),
    75: (0, 3.7, 8, 12.9, 18.4, 31, 45.9, 62.9, 82.4, 104.5, 128.3, 151.9, 173.9, 193.3, 210.1, 224.8, 237.3, 247.6, 251.8, 253.7, 255),
    100: (0, 2.3, 5.4, 9.2, 13.8, 25.3, 39.8, 57.4, 77.9, 101.7, 128.5, 154.7, 178.5, 198.9, 216.2, 230.5, 241.8, 250.1, 253.1, 254.3, 255),
}


# ---------------------------------------------------------------- defaults and clean

def defaults(kind):
    """Params that change nothing, or the usual start (threshold 128, Photoshop's black and white weights)."""
    k = _kind(kind)
    d = {f.name: f.default for f in k.fields}
    extra = {
        "brightness": {"legacy": False},
        "curves": {"points": {"rgb": [[0.0, 0.0], [1.0, 1.0]]}},
        "hue": {"colourise": False, "ranges": {}},
        "balance": {"preserve_luminosity": True},
        "black_white": {"tint": None},
        "photo_filter": {"colour": [0.925, 0.541, 0.0], "preserve_luminosity": True},
        "mixer": {"monochrome": False},
        "lut": {"dims": 3, "size": 2, "data": _b64(_identity_lut(3, 2)), "title": ""},
        "gradient_map": {"stops": [{"at": 0.0, "colour": [0.0, 0.0, 0.0]}, {"at": 1.0, "colour": [1.0, 1.0, 1.0]}],
                         "reverse": False, "smooth": 0.0},
        "selective": {"method": "relative"},
    }
    d.update(extra.get(kind, {}))
    return d


def _kind(kind):
    if kind not in KINDS:
        raise ValueError(f"There is no adjustment called {kind!r}")
    return KINDS[kind]


def _clean_levels_set(src, what):
    out = {}
    for f in _LEVEL_FIELDS:
        out[f.name] = _clamped(f, src.get(f.name, f.default))
    if out["in_black"] >= out["in_white"]:
        raise ValueError(f"{what}: the input black must be below the input white")
    return out


def _clean_points(pts):
    if not isinstance(pts, (list, tuple)) or not 2 <= len(pts) <= MAX_POINTS:
        raise ValueError(f"A curve needs 2 to {MAX_POINTS} points")
    out = []
    for p in pts:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError("A curve point is an input and an output")
        out.append([min(1.0, max(0.0, _number(v, "A curve point"))) for v in p])
    out.sort(key=lambda p: p[0])
    if any(a[0] == b[0] for a, b in pairwise(out)):
        raise ValueError("Two curve points share the same input")
    return out


def _clean_window(w):
    if not isinstance(w, (list, tuple)) or len(w) != 4:
        raise ValueError("A colour range's window is four hues")
    out = [_number(v, "A hue") % 360 for v in w]
    if not (out[1] - out[0]) % 360 <= (out[2] - out[0]) % 360 <= (out[3] - out[0]) % 360:
        raise ValueError("A colour range's hues go round in order")
    return out


def _clean_extra(kind, p, params):
    if kind == "brightness":
        out = {f.name: _clamped(f, p[f.name]) for f in _fields_of(kind)}
        out["legacy"] = _bool(params.get("legacy", False), "Legacy")
        if out["legacy"]:
            out["contrast"] = min(100, max(-100, _number(p["contrast"], "Contrast")))
        return out
    if kind == "levels":
        out = _clean_levels_set(p, "Levels")
        for ch in ("r", "g", "b"):
            if params.get(ch) is not None:
                if not isinstance(params[ch], dict):
                    raise ValueError("A channel's levels are a set of values")
                out[ch] = _clean_levels_set(params[ch], f"Levels {ch}")
        return out
    if kind == "curves":
        pts = params.get("points", {"rgb": [[0, 0], [1, 1]]})
        if not isinstance(pts, dict):
            raise ValueError("Curve points are given per channel")
        return {"points": {ch: _clean_points(v) for ch, v in pts.items() if ch in ("rgb", "r", "g", "b")}}
    if kind == "hue":
        out = {f.name: _clamped(f, p[f.name]) for f in _fields_of("hue")}
        out["colourise"] = _bool(params.get("colourise", False), "Colourise")
        rng = params.get("ranges", {})
        if not isinstance(rng, dict):
            raise ValueError("Colour ranges are given by name")
        out["ranges"] = {}
        for c, v in rng.items():
            if c not in COLOURS:
                continue
            if not isinstance(v, dict):
                raise ValueError("A colour range is a hue, saturation and lightness")  # noqa: TRY004 - one error type
            out["ranges"][c] = {f.name: _clamped(f, v.get(f.name, 0)) for f in _fields_of("hue")}
            if v.get("window") is not None:
                out["ranges"][c]["window"] = _clean_window(v["window"])
        return out
    if kind in ("balance", "photo_filter"):
        out = {f.name: _clamped(f, p[f.name]) for f in _fields_of(kind)}
        out["preserve_luminosity"] = _bool(params.get("preserve_luminosity", True), "Preserve luminosity")
        if kind == "photo_filter":
            out["colour"] = _colour(params.get("colour", [0.925, 0.541, 0.0]), "The filter colour")
        return out
    if kind == "black_white":
        out = {f.name: _clamped(f, p[f.name]) for f in _fields_of(kind)}
        t = params.get("tint")
        out["tint"] = None if t is None else _colour(t, "The tint")
        return out
    if kind == "mixer":
        out = {f.name: _clamped(f, p[f.name]) for f in _fields_of(kind)}
        out["monochrome"] = _bool(params.get("monochrome", False), "Monochrome")
        return out
    if kind == "selective":
        out = {f.name: _clamped(f, p[f.name]) for f in _fields_of(kind)}
        method = params.get("method", "relative")
        if method not in ("relative", "absolute"):
            raise ValueError("The method is relative or absolute")
        out["method"] = method
        return out
    if kind == "gradient_map":
        stops = params.get("stops", defaults(kind)["stops"])
        if not isinstance(stops, (list, tuple)) or not 2 <= len(stops) <= MAX_STOPS:
            raise ValueError(f"A gradient needs 2 to {MAX_STOPS} stops")
        out = []
        for s in stops:
            if not isinstance(s, dict):
                raise ValueError("A gradient stop is a position and a colour")  # noqa: TRY004 - one error type
            out.append({"at": min(1.0, max(0.0, _number(s.get("at"), "A stop's position"))),
                        "colour": _colour(s.get("colour"), "A stop's colour")})
        out.sort(key=lambda s: s["at"])
        return {"stops": out, "reverse": _bool(params.get("reverse", False), "Reverse"),
                "smooth": min(1.0, max(0.0, _number(params.get("smooth", 0.0), "Smoothness")))}
    if kind == "lut":
        return _clean_lut(p, params)
    return {f.name: _clamped(f, p[f.name]) for f in _fields_of(kind)}


def clean(kind, params):
    """The params filled in with defaults, numbers clamped to their range, unknown keys dropped. ValueError says what
    can't be used. Anything read from a file goes through here."""
    _kind(kind)
    if not isinstance(params, dict):
        raise ValueError("The settings must be a set of named values")  # noqa: TRY004 - one error type
    p = defaults(kind)
    for f in _fields_of(kind):
        if f.name in params:
            p[f.name] = params[f.name]
    return _clean_extra(kind, p, params)


# ---------------------------------------------------------------- lut

def _b64(a):
    return base64.b64encode(np.ascontiguousarray(a, dtype="<f4").tobytes()).decode("ascii")


def _identity_lut(dims, n):
    g = np.linspace(0.0, 1.0, n, dtype=np.float32)
    if dims == 1:
        return np.stack([g, g, g], -1)
    b, gg, r = np.meshgrid(g, g, g, indexing="ij")
    return np.stack([r, gg, b], -1)


def lut_params(values, title=""):
    """The "lut" params for a float array shaped (n, 3) (1D) or (n, n, n, 3) indexed [blue][green][red] (3D)."""
    a = np.asarray(values, dtype=np.float32)
    if a.ndim == 2 and a.shape[1] == 3 and 2 <= a.shape[0] <= MAX_LUT1D:
        dims = 1
    elif a.ndim == 4 and a.shape == (a.shape[0],) * 3 + (3,) and 2 <= a.shape[0] <= MAX_CUBE:
        dims = 3
    else:
        raise ValueError(f"A lookup table is n x 3 or n x n x n x 3 values, n up to {MAX_CUBE} (3D)")
    if not np.isfinite(a).all():
        raise ValueError("A lookup table must hold finite numbers")
    return {"dims": dims, "size": int(a.shape[0]), "data": _b64(a), "title": str(title)[:200], "strength": 100}


def lut_values(params):
    """The table a "lut" params holds: (n, 3) or (n, n, n, 3) float32. ValueError if it is not whole."""
    dims, n, data = params.get("dims"), params.get("size"), params.get("data")
    if dims not in (1, 3) or isinstance(n, bool) or not isinstance(n, int):
        raise ValueError("A lookup table is 1D or 3D")
    if not (2 <= n <= (MAX_CUBE if dims == 3 else MAX_LUT1D)):
        raise ValueError("The lookup table's size can't be used")
    count = n ** dims * 3
    if not isinstance(data, str) or len(data) != 4 * ((count * 4 + 2) // 3):
        raise ValueError("The lookup table's numbers are not the size it says")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The lookup table's numbers can't be read") from None
    a = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    if a.size != count or not np.isfinite(a).all():
        raise ValueError("The lookup table's numbers can't be used")
    return a.reshape((n,) * dims + (3,))


def _clean_lut(p, params):
    out = {"strength": _clamped(_fields_of("lut")[0], p["strength"])}
    src = {k: params.get(k, p[k]) for k in ("dims", "size", "data")}
    lut_values(src)
    out.update(src)
    out["title"] = str(params.get("title", ""))[:200]
    return out


def read_cube(text):
    """An Adobe / IRIDAS .cube file (1D or 3D) as "lut" params. ValueError for what can't be used."""
    if not isinstance(text, str) or len(text) > CUBE_BYTES:
        raise ValueError("The LUT file is too big or not text")
    title, dims, size, nums = "", None, None, []
    lo, hi = [0.0] * 3, [1.0] * 3
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        head = line.split(None, 1)[0].upper()
        rest = line[len(head):].strip()
        if head == "TITLE":
            title = rest.strip('"')
        elif head in ("LUT_1D_SIZE", "LUT_3D_SIZE"):
            if dims is not None or not re.fullmatch(r"\d{1,6}", rest):
                raise ValueError("The LUT file must hold one table with a whole size")
            dims, size = (1 if head[4] == "1" else 3), int(rest)
        elif head in ("DOMAIN_MIN", "DOMAIN_MAX"):
            v = [_cube_float(t) for t in rest.split()]
            if len(v) != 3:
                raise ValueError("A LUT domain needs three numbers")
            if head == "DOMAIN_MIN":
                lo = v
            else:
                hi = v
        elif head in ("LUT_1D_INPUT_RANGE", "LUT_3D_INPUT_RANGE") or not (head[0].isdigit() or head[0] in "+-."):
            if head.startswith("LUT_"):
                raise ValueError("That kind of LUT file can't be used")
            continue  # an unknown keyword: ignored
        else:
            if dims is None or len(nums) >= 3 * size ** dims:
                raise ValueError("The LUT file's numbers come before its size, or there are too many")
            row = [_cube_float(t) for t in line.split()]
            if len(row) != 3:
                raise ValueError("Each LUT row is three numbers")
            nums.extend(row)
    if dims is None:
        raise ValueError("The LUT file has no size")
    if lo != [0.0] * 3 or hi != [1.0] * 3:
        raise ValueError("A LUT whose domain is not 0 to 1 can't be used")
    if size < 2 or size > (MAX_CUBE if dims == 3 else MAX_LUT1D):
        raise ValueError("The LUT's size can't be used")
    if len(nums) != 3 * size ** dims:
        raise ValueError("The LUT file does not hold as many rows as its size says")
    a = np.array(nums, dtype=np.float32).reshape((size,) * dims + (3,))
    return lut_params(a, title)


def _cube_float(t):
    try:
        v = float(t)
    except ValueError:
        raise ValueError("The LUT file holds something that is not a number") from None
    if not math.isfinite(v):
        raise ValueError("The LUT file holds a number that is not finite")
    return v


def write_cube(values, title=""):
    """A .cube file's text for a float array shaped (n, 3) or (n, n, n, 3) (blue slowest, red fastest)."""
    p = lut_params(values, title)
    a = lut_values(p)
    name = re.sub(r'["\r\n]', " ", str(title))[:200]
    head = [f'TITLE "{name}"', f"LUT_{p['dims']}D_SIZE {p['size']}", "DOMAIN_MIN 0 0 0", "DOMAIN_MAX 1 1 1"]
    rows = [" ".join(f"{float(v):.8g}" for v in r) for r in a.reshape(-1, 3)]
    return "\n".join(head + rows) + "\n"


# ---------------------------------------------------------------- engine

def engine(kind, params):
    """What to give Canvas.add: ("tables", 3 x 4097 float32), ("matrix", 12 floats), ("mapped", (matrix, tables)),
    ("cube", n x n x n x 3 float32, 33 a side) or ("hsl", (turn, saturation, lightness))."""
    p = clean(kind, params)
    got, v = _ENGINE[kind](p)
    if got == "matrix":
        v = [float(x) for x in v]
    elif got == "mapped":
        v = ([float(x) for x in v[0]], v[1])
    return got, v


def _e_brightness(p):
    x, b, c = _grid(), p["brightness"], p["contrast"]
    if p["legacy"]:
        v = 255 * x
        y = (v + b - 127) / max(1e-9, 1 - c / 100) + 127 if c > 0 else (v - 127) * (1 + c / 100) + 127 + b
    else:
        y = 255 * x
        for table, at in ((_BRIGHT, b), (_CONTRAST, c)):
            if at:
                y = _spline(_NODES, _between(table, at), y)
    return "tables", _rows(y / 255, y / 255, y / 255)


def _level_curve(x, v):
    ib, iw = v["in_black"] / 255, v["in_white"] / 255
    t = np.clip((x - ib) / (iw - ib), 0.0, 1.0) ** (1.0 / v["gamma"])
    ob, ow = v["out_black"] / 255, v["out_white"] / 255
    return ob + t * (ow - ob)


def _e_levels(p):
    x = _grid()
    return "tables", _rows(*[_level_curve(_level_curve(x, p[c]) if c in p else x, p) for c in "rgb"])


def _e_curves(p):
    pts = p["points"]

    def through(ch, x):
        return np.clip(_spline(*zip(*pts[ch]), x), 0.0, 1.0) if ch in pts else x
    return "tables", _rows(*[through("rgb", through(c, _grid())) for c in "rgb"])


def _e_exposure(p):
    y = np.maximum(_grid() ** 2.2 * 2.0 ** p["exposure"] + p["offset"], 0.0) ** (1.0 / (2.2 * p["gamma"]))
    return "tables", _rows(y, y, y)


def _skin(lin, top, wide):
    """How much a hue counts as skin: 1 from red to orange (0 to 30 degrees), 0 from 45 and before 300."""
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    hue = np.where(top == r, (g - b) / np.maximum(wide, 1e-12), 9.0)
    return np.where(hue < 0, np.clip(1 + hue, 0, 1), np.clip((0.75 - hue) * 4, 0, 1))


def _vibrance_fn(v, s):
    def fn(rgb):
        lin = _srgb_to_lin(np.clip(rgb, 0.0, 1.0))
        if v:
            top, low = lin.max(-1), lin.min(-1)
            t = low / np.maximum(top, 1e-12)
            lit = 1 - np.maximum(1 - 16 * top, 0) ** 2  # all of it fades out near black
            up = t * (2 - t * (3 - t * (2 - t))) * (1 - top) * lit
            if v > 0:
                pale = _skin(lin, top, top - low) * (1 - (1 - t) ** 2)
                much = v * (1 - (1 - v) * pale)
                gain = 1 / (1 - much * lit * t * (1 - low) * 5 / 6 * (1 - 17 / 35 * pale))
                up = 1 + much * up / 4
            else:
                gain = (1 + v / 4) * (1 + v * (1 - lit * (1 - t) * (1 - t / 2)))
                up = 1 + v * up
            lin = (top[..., None] + (lin - top[..., None]) * gain[..., None]) * up[..., None]
        grey = (lin @ np.array(VIVID))[..., None]
        return _lin_to_srgb(np.maximum(grey + (lin - grey) * (1 + s), 0.0))
    return fn


def _e_vibrance(p):
    v, s = p["vibrance"] / 100, p["saturation"] / 100
    if v == 0 and s == 0:
        return "matrix", _identity()
    return "cube", _cube_of(_vibrance_fn(v, s))


def _hue_fn(p):
    turn, sat, light = p["hue"] / 360, p["saturation"] / 100, p["lightness"] / 100
    ranges = [(r.get("window", std), r) for c, std in zip(COLOURS, _HUE_RANGES) if (r := p["ranges"].get(c))]

    def fn(rgb):
        rgb = np.clip(rgb, 0.0, 1.0)
        if p["colourise"]:
            mid = (rgb.max(-1) + rgb.min(-1)) / 2
            m2 = mid + (1 - mid) * light if light >= 0 else mid * (1 + light)
            chroma = min(1.0, max(0.0, sat)) * (1 - np.abs(2 * m2 - 1))
            h6 = np.full(m2.shape, (p["hue"] % 360) / 60.0)
            return m2[..., None] + chroma[..., None] * (_channel_t(h6) - 0.5)
        hue = _hue6(rgb) * 60.0
        turns, lights, gains = np.full(hue.shape, turn), np.zeros(hue.shape), np.ones(hue.shape)
        for window, r in ranges:
            w = _window(hue, *window)
            turns += w * r["hue"] / 360
            lights += w * r["lightness"] / 100
            gains += w * (_gain(r["saturation"] / 100) - 1)
        li = np.clip(lights, -1, 1)[..., None]
        c = np.where(li >= 0, rgb + (rgb.max(-1, keepdims=True) - rgb) * li, rgb + (rgb - rgb.min(-1, keepdims=True)) * li)
        c = c + (1 - c) * light if light >= 0 else c * (1 + light)
        low, top = c.min(-1), c.max(-1)
        mid = (low + top) / 2
        wide = np.clip((top - low) * gains * _gain(sat), 0.0, 1 - np.abs(2 * mid - 1))
        return mid[..., None] + wide[..., None] * (_channel_t((_hue6(c) + turns * 6.0) % 6.0) - 0.5)
    return fn


def _e_hue(p):
    if not p["colourise"] and not any(v[f.name] for v in p["ranges"].values() for f in _fields_of("hue")):
        return "hsl", (p["hue"] / 360, p["saturation"] / 100, p["lightness"] / 100)
    return "cube", _cube_of(_hue_fn(p))


def _e_balance(p):
    dark, mid, light = (np.array([p[f"{t}_{c}"] for c in ("red", "green", "blue")]) for t in ("shadows", "midtones", "highlights"))
    if p["preserve_luminosity"]:
        dark, light, mid = dark - dark.max(), light - light.min(), mid - (mid.max() + mid.min()) / 2
        power = mid
    else:
        power = mid + (dark + light) / 2
    low, high = np.maximum(0, -dark) / 255, 1 - np.maximum(0, light) / 255
    x = _grid()
    return "tables", _rows(*[np.clip((x - low[i]) / max(high[i] - low[i], 1e-3), 0, 1) ** 2.0 ** (-power[i] / 100) for i in range(3)])


def _bw_grey(rgb, weights):
    top, low = rgb.max(-1), rgb.min(-1)
    pos = _hue6(rgb)
    i = np.floor(pos).astype(int) % 6
    f = pos - np.floor(pos)
    w = weights[i] * (1 - f) + weights[(i + 1) % 6] * f
    return low + (top - low) * w


def _e_black_white(p):
    weights = np.array([p[c] for c in COLOURS], float) / 100

    def fn(rgb):
        g = np.clip(_bw_grey(rgb, weights), 0.0, 1.0)
        if p["tint"]:
            return _with_luma(np.broadcast_to(np.array(p["tint"], float), rgb.shape), g)
        return np.stack([g, g, g], -1)
    return "cube", _cube_of(fn)


# sRGB's linear light to XYZ as Photoshop's profiles have it: D50, adapted by Bradford
_XYZ = np.array([[0.4360747, 0.3850649, 0.1430804], [0.2225045, 0.7168786, 0.0606169], [0.0139322, 0.0971045, 0.7141733]])


def _e_photo_filter(p):
    d = p["density"] / 100
    if d == 0:
        return "matrix", _identity()
    f = _XYZ @ _srgb_to_lin(np.array(p["colour"], float)) / _XYZ.sum(1)
    m = np.linalg.inv(_XYZ) @ np.diag(1 - d + d * f) @ _XYZ

    def fn(rgb):
        out = _lin_to_srgb(np.clip(_srgb_to_lin(rgb) @ m.T, 0.0, 1.0))
        return _with_luma(out, _luma(rgb)) if p["preserve_luminosity"] else out
    return "cube", _cube_of(fn)


def _e_mixer(p):
    rows = ("grey", "grey", "grey") if p["monochrome"] else ("red", "green", "blue")
    m = []
    for o in rows:
        m.extend([p[f"{o}_red"] / 100, p[f"{o}_green"] / 100, p[f"{o}_blue"] / 100, p[f"{o}_constant"] / 100])
    return "matrix", m


def _e_lut(p):
    a = lut_values(p)
    s = p["strength"] / 100
    if a.ndim == 2:
        x = np.linspace(0.0, 1.0, a.shape[0])
        ident = _grid()
        return "tables", _rows(*[ident + (np.interp(ident, x, a[:, c]) - ident) * s for c in range(3)])
    out = a.astype(np.float64)
    if s != 1.0:
        out = _identity_lut(3, a.shape[0]) + (out - _identity_lut(3, a.shape[0])) * s
    return "cube", np.ascontiguousarray(np.clip(out, 0.0, 1.0), dtype=np.float32)


def _e_invert(p):
    return "matrix", [-1.0, 0, 0, 1.0, 0, -1.0, 0, 1.0, 0, 0, -1.0, 1.0]


def _e_posterise(p):
    n = p["levels"]
    # 0.07 of a level early, so that the table's own steps (0.06) don't blur the edge of a level
    y = np.floor(np.minimum(np.floor((255 * _grid() + 0.07) * n / 256), n - 1) * 255 / (n - 1)) / 255
    return "tables", _rows(y, y, y)


def _e_threshold(p):
    y = (_grid() >= (p["level"] - 0.5) / 255).astype(float)
    return "mapped", (_luma_matrix(), _rows(y, y, y))


def _smooth(xs, ys, x):
    """A cubic through the stops with half the step between a stop's neighbours as its slope, per stretch."""
    xs, y = np.asarray(xs, float), np.concatenate([ys[:1], ys, ys[-1:]])
    i = np.clip(np.searchsorted(xs, x, side="right") - 1, 0, len(xs) - 2)
    u = np.clip((x - xs[i]) / np.maximum(xs[i + 1] - xs[i], 1e-9), 0, 1)
    a, b = y[i + 1], y[i + 2]
    return ((2 * u**3 - 3 * u**2 + 1) * a + (u**3 - 2 * u**2 + u) * (b - y[i]) / 2
            + (3 * u**2 - 2 * u**3) * b + (u**3 - u**2) * (y[i + 3] - a) / 2)


def _e_gradient_map(p):
    xs = np.array([s["at"] for s in p["stops"]])
    cols = np.array([s["colour"] for s in p["stops"]], float)
    x = 1.0 - _grid() if p["reverse"] else _grid()
    k = p["smooth"]
    return "mapped", (_luma_matrix(), _rows(*[
        np.interp(x, xs, cols[:, c]) * (1 - k) + (_smooth(xs, cols[:, c], x) * k if k else 0.0) for c in range(3)]))


def _e_selective(p):
    vals = np.array([[p[f"{r}_{k}"] for k in ("cyan", "magenta", "yellow", "black")] for r in RANGES9], float) / 100
    if not vals.any():
        return "matrix", _identity()

    def fn(rgb):
        low, mid, top = (np.sort(rgb, -1)[..., i] for i in range(3))
        i = np.arange(3)
        most, least = (rgb.argmax(-1)[..., None] == i) * (top - mid)[..., None], (rgb.argmin(-1)[..., None] == i) * (mid - low)[..., None]
        w = np.stack([most[..., 0], least[..., 2], most[..., 1], least[..., 0], most[..., 2], least[..., 1], np.maximum(2 * low - 1, 0),
                      1 - np.abs(top - 0.5) - np.abs(low - 0.5), np.maximum(1 - 2 * top, 0)], -1)
        out = rgb.copy()
        for k, v in enumerate(vals):
            if v.any():
                d = (-1 - v[:3]) * v[3] - v[:3]
                out += w[..., k:k + 1] * np.clip(d * (1.0 if p["method"] == "absolute" else 1 - rgb), -rgb, 1 - rgb)
        return out
    return "cube", _cube_of(fn)


_ENGINE = {
    "brightness": _e_brightness, "levels": _e_levels, "curves": _e_curves, "exposure": _e_exposure,
    "vibrance": _e_vibrance, "hue": _e_hue, "balance": _e_balance, "black_white": _e_black_white,
    "photo_filter": _e_photo_filter, "mixer": _e_mixer, "lut": _e_lut, "invert": _e_invert, "posterise": _e_posterise,
    "threshold": _e_threshold, "gradient_map": _e_gradient_map, "selective": _e_selective,
}


# ---------------------------------------------------------------- descriptors

MAX_DEPTH = 8
MAX_ITEMS = 4096


class Descriptor(NamedTuple):
    """A Photoshop descriptor: class name, class id and its items {key: (type code, value)}."""
    name: str
    class_id: str
    items: dict


class _Reader:
    def __init__(self, data, pos):
        self.data, self.pos, self.left = data, pos, MAX_ITEMS

    def take(self, n):
        if n < 0 or self.pos + n > len(self.data):
            raise ValueError("The descriptor is cut short")
        self.pos += n
        return self.data[self.pos - n:self.pos]

    def u32(self):
        return struct.unpack(">I", self.take(4))[0]

    def count(self):
        n = self.u32()
        if n > len(self.data) - self.pos:
            raise ValueError("The descriptor claims more than it holds")
        return n

    def text(self):
        n = self.u32()
        if n > (len(self.data) - self.pos) // 2:
            raise ValueError("The descriptor's text is cut short")
        return self.take(2 * n).decode("utf-16-be", "replace").rstrip("\0")

    def ident(self):
        n = self.u32()
        return self.take(4 if n == 0 else n).decode("latin-1")

    def value(self, typ, depth):
        if depth > MAX_DEPTH:
            raise ValueError("The descriptor is nested too deep")
        self.left -= 1
        if self.left < 0:
            raise ValueError("The descriptor has too many items")
        if typ in ("Objc", "GlbO"):
            return self.descriptor(depth + 1)
        if typ == "VlLs":
            n = self.count()
            out = []
            for _ in range(n):
                t = self.take(4).decode("latin-1")
                out.append((t, self.value(t, depth + 1)))
            return out
        if typ == "doub":
            return struct.unpack(">d", self.take(8))[0]
        if typ == "UntF":
            return (self.take(4).decode("latin-1"), struct.unpack(">d", self.take(8))[0])
        if typ == "TEXT":
            return self.text()
        if typ == "enum":
            return (self.ident(), self.ident())
        if typ == "long":
            return struct.unpack(">i", self.take(4))[0]
        if typ == "comp":
            return struct.unpack(">q", self.take(8))[0]
        if typ == "bool":
            return bool(self.take(1)[0])
        if typ == "tdta":
            return bytes(self.take(self.u32()))
        if typ in ("type", "GlbC"):
            return (self.text(), self.ident())
        raise ValueError(f"The descriptor holds a {typ!r} item, which can't be read")

    def descriptor(self, depth):
        name, cid = self.text(), self.ident()
        n = self.count()
        items = {}
        for _ in range(n):
            key = self.ident()
            typ = self.take(4).decode("latin-1")
            items[key] = (typ, self.value(typ, depth))
        return Descriptor(name, cid, items)


def read_descriptor(data, pos=0):
    """A descriptor from bytes, as (Descriptor, position after it). Bounded: ValueError for anything cut short,
    nested over 8 deep, over 4,096 items, or of a type that is not supported (references, aliases)."""
    if not isinstance(data, (bytes, bytearray)) or not 0 <= pos <= len(data):
        raise ValueError("The descriptor can't be read")
    r = _Reader(bytes(data), pos)
    try:
        d = r.descriptor(0)
    except struct.error:
        raise ValueError("The descriptor is cut short") from None
    return d, r.pos


def _w_text(s):
    return struct.pack(">I", len(s) + 1) + s.encode("utf-16-be") + b"\0\0"


def _w_ident(s):
    b = s.encode("latin-1")
    return struct.pack(">I", 0) + b if len(b) == 4 else struct.pack(">I", len(b)) + b


def _w_value(typ, v, depth):
    if depth > MAX_DEPTH:
        raise ValueError("The descriptor is nested too deep")
    if typ in ("Objc", "GlbO"):
        return write_descriptor(v, depth + 1)
    if typ == "VlLs":
        return struct.pack(">I", len(v)) + b"".join(t.encode("latin-1") + _w_value(t, x, depth + 1) for t, x in v)
    if typ == "doub":
        return struct.pack(">d", v)
    if typ == "UntF":
        return v[0].encode("latin-1") + struct.pack(">d", v[1])
    if typ == "TEXT":
        return _w_text(v)
    if typ == "enum":
        return _w_ident(v[0]) + _w_ident(v[1])
    if typ == "long":
        return struct.pack(">i", v)
    if typ == "comp":
        return struct.pack(">q", v)
    if typ == "bool":
        return b"\1" if v else b"\0"
    if typ == "tdta":
        return struct.pack(">I", len(v)) + bytes(v)
    if typ in ("type", "GlbC"):
        return _w_text(v[0]) + _w_ident(v[1])
    raise ValueError(f"A {typ!r} item can't be written")


def write_descriptor(d, depth=0):
    """Bytes for a Descriptor (the layout of the spec's "Descriptor structure"). ValueError for what can't be written."""
    try:
        out = _w_text(d.name) + _w_ident(d.class_id) + struct.pack(">I", len(d.items))
        for key, (typ, v) in d.items.items():
            if len(typ.encode("latin-1")) != 4:
                raise ValueError("A descriptor type is four characters")
            out += _w_ident(key) + typ.encode("latin-1") + _w_value(typ, v, depth)
    except (struct.error, UnicodeError, TypeError, AttributeError, IndexError):
        raise ValueError("The descriptor holds something that can't be written") from None
    return out


# ---------------------------------------------------------------- Photoshop blocks

_HUE_RANGES = ((315, 345, 15, 45), (15, 45, 75, 105), (75, 105, 135, 165), (135, 165, 195, 225), (195, 225, 255, 285),
               (255, 285, 315, 345))


def _in_range(kind, params):
    """The params if every number is inside its slider's range (a file's value is never quietly clamped), else None."""
    for f in _fields_of(kind):
        if f.name in params and not f.low <= params[f.name] <= f.high:
            return None
    return params


def _short(i):
    return min(32767, max(-32768, round(i)))


def from_psd(key, data):
    """(kind, params) for an adjustment block (its key and data), or None: not one we read, not understood, or
    something we can't show right (the caller keeps the raw block)."""
    try:
        if not isinstance(key, (bytes, bytearray)) or not isinstance(data, (bytes, bytearray)):
            return None
        fn = _READ.get(bytes(key))
        got = fn(bytes(data)) if fn else None
        return None if got is None else (got[0], clean(*got))
    except (ValueError, struct.error, IndexError, OverflowError, TypeError, KeyError):
        return None


def _r_brit(data):
    if len(data) < 7:
        return None
    b, c, _mean, lab = struct.unpack_from(">hhhB", data)
    if lab:
        return None
    p = _in_range("brightness", {"brightness": b})
    return None if p is None or not -100 <= c <= 100 else ("brightness", {**p, "contrast": c, "legacy": True})


def _items(data):
    """The plain values of a block that is a version and a descriptor."""
    if struct.unpack_from(">I", data)[0] != 16:
        raise ValueError("Another version")
    d, _ = read_descriptor(data, 4)
    return {k: v for k, (_, v) in d.items.items()}


def _r_cged(data):
    d = _items(data)
    if d.get("useLegacy"):
        return _r_brit(struct.pack(">hhhB", d["Brgh"], d["Cntr"], 127, bool(d.get("Lab "))))
    p = _in_range("brightness", {"brightness": d["Brgh"], "contrast": d["Cntr"]})
    return None if p is None or d.get("Lab ") else ("brightness", p)


def _r_viba(data):
    d = _items(data)
    p = _in_range("vibrance", {"vibrance": d.get("vibrance", 0), "saturation": d.get("Strt", 0)})
    return None if p is None else ("vibrance", p)


def _r_blwh(data):
    d = _items(data)
    p = _in_range("black_white", {c: d[k] for c, k in zip(COLOURS, _BW_KEYS)})
    if p is None:
        return None
    tint = d["tintColor"].items if d.get("useTint") else None
    return "black_white", {**p, "tint": tint and [tint[k][1] / 255 for k in ("Rd  ", "Grn ", "Bl  ")]}


def _r_blnc(data):
    v = struct.unpack_from(">9hB", data)
    p = _in_range("balance", {f.name: x for f, x in zip(_BALANCE, v)})
    return None if p is None else ("balance", {**p, "preserve_luminosity": bool(v[9])})


def _r_phfl(data):
    ver, space, *c, _, density, keep = struct.unpack_from(">HHHhhHIB", data)
    if ver != 2 or space not in (0, 7) or density > 100:
        return None
    if space == 0:
        colour = [(v & 0xFFFF) / 65535 for v in c]
    else:
        y = (c[0] / 100 + 16) / 116
        f = np.array([y + c[1] / 100 / 500, y, y - c[2] / 100 / 200])
        xyz = np.where(f > 6 / 29, f**3, (f - 4 / 29) * 3 * (6 / 29) ** 2) * _XYZ.sum(1)
        colour = _lin_to_srgb(np.clip(np.linalg.inv(_XYZ) @ xyz, 0.0, 1.0)).tolist()
    return "photo_filter", {"density": density, "colour": colour, "preserve_luminosity": bool(keep)}


def _r_mixr(data):
    ver, grey, *v = struct.unpack_from(">HH20h", data)
    if ver != 1 or grey > 1:
        return None
    p = {}
    for i, out in enumerate(("grey",) if grey else ("red", "green", "blue")):
        r, g, b, _, const = v[5 * i:5 * i + 5]
        p |= {f"{out}_red": r, f"{out}_green": g, f"{out}_blue": b, f"{out}_constant": const}
    p = _in_range("mixer", p)
    return None if p is None else ("mixer", {**p, "monochrome": bool(grey)})


def _r_one(kind, name):
    def fn(data):
        p = _in_range(kind, {name: struct.unpack_from(">H", data)[0]})
        return None if p is None else (kind, p)
    return fn


def _r_selc(data):
    ver, method, *v = struct.unpack_from(">HH40h", data)
    names = [f"{r}_{k}" for r in RANGES9 for k in ("cyan", "magenta", "yellow", "black")]
    p = _in_range("selective", dict(zip(names, v[4:])))  # the first four aren't used
    return None if p is None or ver != 1 or method > 1 else ("selective", {**p, "method": ("relative", "absolute")[method]})


def _r_grdm(data):
    ver, reverse, _dither = struct.unpack_from(">HBB", data)
    pos = 4
    if ver == 3:
        if data[4:8] != b"Gcls":
            return None
        pos = 8
    elif ver != 1:
        return None
    pos += 4 + 2 * struct.unpack_from(">I", data, pos)[0]
    (n,) = struct.unpack_from(">H", data, pos)
    stops = []
    for i in range(n):
        at, middle, space, *c, _, kind = struct.unpack_from(">IIH4HH", data, pos + 2 + 20 * i)
        if (middle != 50 and i) or space or kind or at > 4096:
            return None
        stops.append({"at": at / 4096, "colour": [v / 65535 for v in c]})
    pos += 2 + 20 * n
    (n,) = struct.unpack_from(">H", data, pos)
    pos += 2 + 10 * n  # see-through stops do nothing here
    _, smooth, _, noise = struct.unpack_from(">4H", data, pos)
    return None if noise or smooth > 4096 else ("gradient_map", {"stops": stops, "reverse": bool(reverse), "smooth": smooth / 4096})


def _r_expa(data):
    if len(data) < 14:
        return None
    ver, e, o, g = struct.unpack_from(">Hfff", data)
    if ver != 1 or not all(math.isfinite(v) for v in (e, o, g)):
        return None
    p = _in_range("exposure", {"exposure": e, "offset": o, "gamma": g})
    return None if p is None else ("exposure", p)


def _r_levl(data):
    if len(data) < 2 + 29 * 10 or struct.unpack_from(">H", data)[0] != 2:
        return None
    recs = []
    for i in range(4):
        ib, iw, ob, ow, g = struct.unpack_from(">5H", data, 2 + 10 * i)
        if not (0 <= ib <= 253 and 2 <= iw <= 255 and ob <= 255 and ow <= 255 and 10 <= g <= 999 and ib < iw):
            return None
        recs.append({"in_black": ib, "in_white": iw, "gamma": g / 100, "out_black": ob, "out_white": ow})
    p = dict(recs[0])
    for ch, r in zip("rgb", recs[1:]):
        if r != defaults("levels"):
            p[ch] = r
    return "levels", p


def _r_curv(data):
    drawn, ver, which = struct.unpack_from(">BHI", data)
    if drawn or ver not in (1, 4) or which > 0xFFFF:
        return None
    channels = [i for i in range(16) if which >> i & 1] if ver == 1 else list(range(which))
    pos, curves = 7, {}
    for ch in channels:
        (n,) = struct.unpack_from(">H", data, pos)
        pos += 2
        if not 2 <= n <= MAX_POINTS:
            return None
        pts = [struct.unpack_from(">HH", data, pos + 4 * i) for i in range(n)]
        pos += 4 * n
        if any(a > 255 or b > 255 for a, b in pts) or any(p[1] >= q[1] for p, q in pairwise(pts)):
            return None
        if ch < 4:
            curves[("rgb", "r", "g", "b")[ch]] = [[i / 255, o / 255] for o, i in pts]
    null = [[0.0, 0.0], [1.0, 1.0]]
    points = {ch: c for ch, c in curves.items() if c != null}
    return "curves", {"points": points or {"rgb": null}}


def _r_hue2(data):
    if len(data) < 100:
        return None
    ver, mode, _pad = struct.unpack_from(">HBB", data)
    if ver != 2 or mode not in (0, 1):
        return None
    colourise = struct.unpack_from(">3h", data, 4)
    master = struct.unpack_from(">3h", data, 10)
    if mode == 1:
        h, s, light = colourise
        if not (-180 <= h <= 360 and 0 <= s <= 100 and -100 <= light <= 100):
            return None
        return "hue", {"hue": ((h + 180) % 360) - 180, "saturation": s, "lightness": light, "colourise": True}
    h, s, light = master
    if not (-180 <= h <= 180 and -100 <= s <= 100 and -100 <= light <= 100):
        return None
    ranges = {}
    for i, std in enumerate(_HUE_RANGES):
        *window, rh, rs, rl = struct.unpack_from(">7h", data, 16 + 14 * i)
        if not (-180 <= rh <= 180 and -100 <= rs <= 100 and -100 <= rl <= 100 and all(0 <= v <= 360 for v in window)):
            return None
        if rh or rs or rl:
            ranges[COLOURS[i]] = {"hue": rh, "saturation": rs, "lightness": rl, **({} if tuple(window) == std else {"window": window})}
    return "hue", {"hue": h, "saturation": s, "lightness": light, "colourise": False, "ranges": ranges}


_BW_KEYS = ("Rd  ", "Yllw", "Grn ", "Cyn ", "Bl  ", "Mgnt")
_READ = {
    b"brit": _r_brit, b"CgEd": _r_cged, b"expA": _r_expa, b"levl": _r_levl, b"curv": _r_curv, b"hue2": _r_hue2, b"vibA": _r_viba,
    b"blwh": _r_blwh, b"blnc": _r_blnc, b"phfl": _r_phfl, b"mixr": _r_mixr, b"selc": _r_selc, b"grdm": _r_grdm,
    b"post": _r_one("posterise", "levels"), b"thrs": _r_one("threshold", "level"), b"nvrt": lambda data: ("invert", {}),
}


def _described(**items):
    return struct.pack(">I", 16) + write_descriptor(Descriptor("", "null", items))


def to_psd(kind, params):
    """The blocks of a Photoshop adjustment layer, as [(key, data), ...] with the one that holds the settings last, or
    None where Photoshop has none that we can write (a LUT)."""
    p = clean(kind, params)
    blocks = _WRITE[kind](p) if kind in _WRITE else None
    # Photoshop refuses a file where some of these aren't a multiple of four bytes long
    return blocks and [(key, data + bytes(-len(data) % 4)) for key, data in blocks]


def _w_brightness(p):
    b, c = _short(p["brightness"]), _short(p["contrast"])
    if p["legacy"]:
        return [(b"brit", struct.pack(">hhhB", b, c, 127, 0))]
    return [(b"brit", bytes(7)), (b"CgEd", _described(**{
        "Vrsn": ("long", 1), "Brgh": ("long", b), "Cntr": ("long", c), "means": ("long", 127), "Lab ": ("bool", False),
        "useLegacy": ("bool", False), "Auto": ("bool", False)}))]


def _w_levels(p):
    recs = [p] + [p.get(c, defaults("levels")) for c in "rgb"] + [defaults("levels")] * 25
    return [(b"levl", struct.pack(">H", 2) + b"".join(
        struct.pack(">5H", *(round(r[k]) for k in ("in_black", "in_white", "out_black", "out_white")), round(r["gamma"] * 100)) for r in recs))]


def _w_curves(p):
    out = struct.pack(">BHI", 0, 1, 15)
    for ch in ("rgb", "r", "g", "b"):
        pts = p["points"].get(ch, [[0.0, 0.0], [1.0, 1.0]])
        q = sorted({round(x * 255): round(y * 255) for x, y in pts}.items())
        if len(q) < 2:
            return None
        out += struct.pack(">H", len(q)) + b"".join(struct.pack(">HH", y, x) for x, y in q)
    return [(b"curv", out)]


def _w_hue(p):
    c = p["colourise"]
    whole = (_short(p["hue"]), _short(p["saturation"]), _short(p["lightness"]))
    colour = ((whole[0] + 180) % 360 - 180, max(0, whole[1]), whole[2]) if c else (0, 25, 0)
    out = struct.pack(">HBB3h3h", 2, int(c), 0, *colour, *((0, 0, 0) if c else whole))
    for name, std in zip(COLOURS, _HUE_RANGES):
        r = {} if c else p["ranges"].get(name, {})
        out += struct.pack(">7h", *(round(v) for v in r.get("window", std)), *(_short(r.get(k, 0)) for k in ("hue", "saturation", "lightness")))
    return [(b"hue2", out)]


def _w_black_white(p):
    tint = p["tint"] or (0.88, 0.83, 0.70)
    colour = Descriptor("", "RGBC", {k: ("doub", 255.0 * v) for k, v in zip(("Rd  ", "Grn ", "Bl  "), tint)})
    return [(b"blwh", _described(**{k: ("long", _short(p[c])) for c, k in zip(COLOURS, _BW_KEYS)}, useTint=("bool", bool(p["tint"])),
                                 tintColor=("Objc", colour), bwPresetKind=("long", 1), blackAndWhitePresetFileName=("TEXT", "")))]


def _w_photo_filter(p):
    xyz = _XYZ @ _srgb_to_lin(np.array(p["colour"], float)) / _XYZ.sum(1)
    x, y, z = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    lab = (round((116 * y - 16) * 100), round(500 * (x - y) * 100), round(200 * (y - z) * 100))
    return [(b"phfl", struct.pack(">HHHhhHIB", 2, 7, *lab, 0, round(p["density"]), p["preserve_luminosity"]))]


def _w_mixer(p):
    rows = ("grey",) if p["monochrome"] else ("red", "green", "blue")
    v = [x for o in rows for x in (*(_short(p[f"{o}_{i}"]) for i in ("red", "green", "blue")), 0, _short(p[f"{o}_constant"]))]
    return [(b"mixr", struct.pack(">HH20h", 1, p["monochrome"], *v, *[0] * (20 - len(v))))]


def _w_gradient_map(p):
    name = "Gradient\0"
    out = struct.pack(">HBB4sI", 3, p["reverse"], 0, b"Gcls", len(name)) + name.encode("utf-16-be") + struct.pack(">H", len(p["stops"]))
    for s in p["stops"]:
        out += struct.pack(">IIH4HH", round(s["at"] * 4096), 50, 0, *(round(v * 65535) for v in s["colour"]), 0, 0)
    out += struct.pack(">H", 2) + b"".join(struct.pack(">IIH", at, 50, 255) for at in (0, 4096))
    return [(b"grdm", out + struct.pack(">4HIHHIH8H", 2, round(p["smooth"] * 4096), 32, 0, 0, 0, 0, 2048, 3, *[0] * 4, *[32768] * 4) + bytes(4))]


def _w_vibrance(p):
    return [(b"vibA", _described(vibrance=("long", _short(p["vibrance"])), Strt=("long", _short(p["saturation"]))))]


_WRITE = {
    "brightness": _w_brightness, "levels": _w_levels, "curves": _w_curves, "hue": _w_hue, "black_white": _w_black_white,
    "photo_filter": _w_photo_filter, "mixer": _w_mixer, "gradient_map": _w_gradient_map, "vibrance": _w_vibrance,
    "exposure": lambda p: [(b"expA", struct.pack(">Hfff", 1, p["exposure"], p["offset"], p["gamma"]))],
    "balance": lambda p: [(b"blnc", struct.pack(">9hB", *(_short(p[f.name]) for f in _BALANCE), p["preserve_luminosity"]))],
    "invert": lambda p: [(b"nvrt", b"")],
    "posterise": lambda p: [(b"post", struct.pack(">H", round(p["levels"])))],
    "threshold": lambda p: [(b"thrs", struct.pack(">H", round(p["level"])))],
    "selective": lambda p: [(b"selc", struct.pack(">HH40h", 1, p["method"] == "absolute", 0, 0, 0, 0, *(_short(p[f.name]) for f in _SELECTIVE)))],
}
