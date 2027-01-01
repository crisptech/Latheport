"""Small layered PSD files, one per blend mode and one per layer style, for scoring the photo editor's PSD reader.

    python psd_cases.py FOLDER          writes the PSDs into FOLDER (a temp folder, never the repo)
    python psd_cases.py --table         prints the case table as markdown (the same text as psd_cases.md)

Written from two published documents only: the Adobe Photoshop File Formats Specification (file layout, blend keys,
effects layer lrFX, additional layer info) and W3C Compositing and Blending Level 1 (blend formulas). No PSD
implementation was read. Where neither document gives the answer the case says "needs a Photoshop reference" and
its merged image is flat mid-grey; nothing here guesses what Photoshop shows. One thing is measured from Photoshop
2023 (24.2) instead, since it differs from W3C: how a part-transparent layer mixes in three modes (MEASURED).

Layout of a blend file (64 x 64, 8-bit RGB, raw channels):
    layer 0 "bottom"  the whole canvas, horizontal ramp, opaque, normal
    layer 1 "band 100"  rows 0-20 of the top ramp, opacity 100 %
    layer 2 "band op50" rows 21-41 of the top ramp, opacity 50 %
    layer 3 "band fill50" rows 42-63 of the top ramp, opacity 100 %, fill 50 % (key iOpa)
all three bands carry the blend mode being tested. The merged image holds the formula result for rows 0-41 where
a public formula exists. Fill is not defined by either document, so rows 42-63 are always mid-grey.
"""
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

W = H = 64
BANDS = ((0, 21), (21, 42), (42, 64))  # rows of the top ramp: full opacity, 50 % opacity, 50 % fill
GREY = 128

# Blend keys from the spec's blend mode key list (Layer records). Three keys carry a trailing space.
KEYS = ["norm", "diss", "dark", "mul ", "idiv", "lbrn", "dkCl", "lite", "scrn", "div ", "lddg", "lgCl", "over",
        "sLit", "hLit", "vLit", "lLit", "pLit", "hMix", "diff", "smud", "fsub", "fdiv", "hue ", "sat ", "colr",
        "lum ", "pass"]


# ---------------------------------------------------------------- blend formulas (values 0..1, shape (..., 3))

def _lum(c):
    return 0.3 * c[..., 0] + 0.59 * c[..., 1] + 0.11 * c[..., 2]


def _sat(c):
    return c.max(axis=-1) - c.min(axis=-1)


def _clip_color(c):
    """W3C 10.2 ClipColor: n and x are taken before either branch, as the spec's pseudo-code does."""
    lum = _lum(c)[..., None]
    n = c.min(axis=-1)[..., None]
    x = c.max(axis=-1)[..., None]
    with np.errstate(divide="ignore", invalid="ignore"):
        low = lum + (c - lum) * lum / (lum - n)
        high = lum + (c - lum) * (1 - lum) / (x - lum)
    c = np.where(n < 0, low, c)
    return np.where(x > 1, high, c)


def _set_lum(c, lum):
    d = lum - _lum(c)
    return _clip_color(c + d[..., None])


def _set_sat(c, s):
    mn = c.min(axis=-1)[..., None]
    mx = c.max(axis=-1)[..., None]
    rng = mx - mn
    with np.errstate(divide="ignore", invalid="ignore"):
        out = (c - mn) * s[..., None] / rng
    return np.where(rng > 0, out, 0.0)


def _hard_light(cb, cs):
    return np.where(cs <= 0.5, cb * 2 * cs, cb + (2 * cs - 1) - cb * (2 * cs - 1))


def _dodge(cb, cs):
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(cb == 0, 0.0, np.where(cs == 1, 1.0, np.minimum(1.0, cb / (1 - cs))))


def _burn(cb, cs):
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(cb == 1, 1.0, np.where(cs == 0, 0.0, 1 - np.minimum(1.0, (1 - cb) / cs)))


def _divide(cb, cs):
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.minimum(1.0, cb / cs)


BLEND_FUNCS = {
    # W3C Compositing and Blending Level 1, section 10.1 (separable) and 10.2 (non-separable)
    "norm": lambda cb, cs: cs,                                       # 10.1.1
    "mul ": lambda cb, cs: cb * cs,                                  # 10.1.2
    "scrn": lambda cb, cs: cb + cs - cb * cs,                        # 10.1.3
    "over": lambda cb, cs: _hard_light(cs, cb),                      # 10.1.4 (hard light with the layers swapped)
    "dark": lambda cb, cs: np.minimum(cb, cs),                       # 10.1.5
    "lite": lambda cb, cs: np.maximum(cb, cs),                       # 10.1.6
    "div ": _dodge,                                                  # 10.1.7 color-dodge
    "idiv": _burn,                                                   # 10.1.8 color-burn
    "hLit": _hard_light,                                             # 10.1.9
    "diff": lambda cb, cs: np.abs(cb - cs),                          # 10.1.11
    "smud": lambda cb, cs: cb + cs - 2 * cb * cs,                    # 10.1.12 exclusion
    "hue ": lambda cb, cs: _set_lum(_set_sat(cs, _sat(cb)), _lum(cb)),   # 10.2
    "sat ": lambda cb, cs: _set_lum(_set_sat(cb, _sat(cs)), _lum(cb)),
    "colr": lambda cb, cs: _set_lum(cs, _lum(cb)),
    "lum ": lambda cb, cs: _set_lum(cb, _lum(cs)),
    # Wikipedia "Blend modes" (descriptive: a + b - 1, a + b, a + 2b - 1, a / b); clamping to 0..1 is assumed
    "lbrn": lambda cb, cs: np.clip(cb + cs - 1, 0, 1),
    "lddg": lambda cb, cs: np.clip(cb + cs, 0, 1),
    "lLit": lambda cb, cs: np.clip(cb + 2 * cs - 1, 0, 1),
    "fdiv": _divide,
}


def composite(key, cb, ab, cs, a_s, funcs=None):
    """W3C section 6 / 9.1.4: blend in place, then source-over. Returns (premultiplied co, ao, Co)."""
    blend = (funcs or BLEND_FUNCS)[key]
    cb, cs = np.asarray(cb, float), np.asarray(cs, float)
    ab, a_s = np.asarray(ab, float), np.asarray(a_s, float)
    cs2 = (1 - ab[..., None]) * cs + ab[..., None] * blend(cb, cs)
    co = a_s[..., None] * cs2 + ab[..., None] * cb * (1 - a_s[..., None])
    ao = a_s + ab * (1 - a_s)
    with np.errstate(divide="ignore", invalid="ignore"):
        full = np.where(ao[..., None] > 0, co / ao[..., None], 0.0)
    return co, ao, full


# ---------------------------------------------------------------- the case table

@dataclass(frozen=True)
class Case:
    file: str
    key: str          # blend key ("mul ") or style name
    kind: str         # "blend" or "style"
    tests: str
    source: str       # where the expected result comes from
    status: str       # "formula" or "needs a Photoshop reference"
    note: str = ""


W3C = "W3C Compositing and Blending Level 1"
WIKI = "published formula: Wikipedia 'Blend modes' (descriptive, not Adobe's)"
NEEDS = "needs a Photoshop reference"
FILL_NOTE = "Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey."

HALF_NOTE = "50 % opacity band: as measured in Photoshop 2023 (24.2), not W3C's mixing."

_BLEND_ROWS = {
    "norm": ("normal", f"{W3C} section 10.1.1", ""),
    "diss": ("dissolve", NEEDS, "random per-pixel choice; no document gives Photoshop's pattern"),
    "dark": ("darken", f"{W3C} section 10.1.5", ""),
    "mul ": ("multiply", f"{W3C} section 10.1.2", ""),
    "idiv": ("color burn", f"{W3C} section 10.1.8", HALF_NOTE),
    "lbrn": ("linear burn", WIKI, "a + b - 1; clamp to 0 assumed"),
    "dkCl": ("darker color", NEEDS, "no formula in a document read; Wikipedia names only darken"),
    "lite": ("lighten", f"{W3C} section 10.1.6", ""),
    "scrn": ("screen", f"{W3C} section 10.1.3", ""),
    "div ": ("color dodge", f"{W3C} section 10.1.7", HALF_NOTE),
    "lddg": ("linear dodge (add)", WIKI, "a + b; clamp to 1 assumed"),
    "lgCl": ("lighter color", NEEDS, "no formula in a document read; Wikipedia names only lighten"),
    "over": ("overlay", f"{W3C} section 10.1.4", ""),
    "sLit": ("soft light", NEEDS, ("Wikipedia says Photoshop's soft light differs from the W3C formula for b <= 0.5 "
                                   "and a <= 0.25; the W3C formula is not taken as Photoshop's")),
    "hLit": ("hard light", f"{W3C} section 10.1.9", ""),
    "vLit": ("vivid light", NEEDS, "Wikipedia describes it in words only (dodge/burn about middle grey)"),
    "lLit": ("linear light", WIKI, "a + 2b - 1; clamp assumed"),
    "pLit": ("pin light", NEEDS, "no formula in a document read"),
    "hMix": ("hard mix", NEEDS, "no formula in a document read"),
    "diff": ("difference", f"{W3C} section 10.1.11", HALF_NOTE),
    "smud": ("exclusion", f"{W3C} section 10.1.12 (Photoshop key smud)", ""),
    "fsub": ("subtract", NEEDS, "Wikipedia's two descriptions of subtract disagree"),
    "fdiv": ("divide", WIKI, "a / b; ramps never reach 0 so b = 0 is not met; clamp to 1 assumed"),
    "hue ": ("hue", f"{W3C} section 10.2", ""),
    "sat ": ("saturation", f"{W3C} section 10.2", ""),
    "colr": ("color", f"{W3C} section 10.2", ""),
    "lum ": ("luminosity", f"{W3C} section 10.2", ""),
    "pass": ("pass through (group)", NEEDS, ("a group (lsct section divider) holding one normal layer; "
                                            "no document says what the merged image of a pass-through group is")),
}

STYLE_ROWS = [
    # name, effect key, what the file carries, how it is stored
    ("dropshadow", "dsdw", "drop shadow: blur 8 px, intensity 0 %, angle 120, distance 6 px, black, multiply, 75 %",
     "lrFX dsdw v2 (spec: Effects Layer)"),
    ("innershadow", "isdw", "inner shadow: blur 8 px, intensity 0 %, angle 120, distance 6 px, black, multiply, 75 %",
     "lrFX isdw v2"),
    ("outerglow", "oglw", "outer glow: blur 10 px, intensity 0 %, yellow, screen, 75 %", "lrFX oglw v2"),
    ("innerglow", "iglw", "inner glow: blur 10 px, intensity 0 %, yellow, screen, 75 %, not inverted", "lrFX iglw v2"),
    ("bevel", "bevl", ("bevel and emboss: angle 120, depth 100, blur 5 px, white screen 75 % / black multiply 75 %, "
                       "style code 1, up"), "lrFX bevl v2"),
    ("coloroverlay", "sofi", "colour overlay: blue, normal, 100 %", "lrFX sofi v2 (solid fill)"),
    ("satin", "ChFX", "satin: black multiply 50 %, angle 19, distance 11 px, size 14 px, inverted",
     "lfx2 descriptor; key names NOT in the spec page, from memory"),
    ("gradientoverlay", "GrFl", "gradient overlay: black to white linear, 90 degrees, normal, 100 %",
     "lfx2 descriptor; key names NOT in the spec page, from memory"),
    ("patternoverlay", "patternFill", "pattern overlay: a named pattern, normal, 100 % (no pattern is embedded)",
     "lfx2 descriptor; key names NOT in the spec page, from memory"),
    ("stroke", "FrFX", "stroke: 3 px, outside, red, normal, 100 %",
     "lfx2 descriptor; key names NOT in the spec page, from memory"),
]


def blend_file(key):
    return "blend_pass_group.psd" if key == "pass" else f"blend_{key.strip()}.psd"


def _build_cases():
    cases = []
    for key in KEYS:
        name, source, note = _BLEND_ROWS[key]
        formula = source != NEEDS
        tests = f"{name}: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill)"
        if key == "pass":
            tests = "pass through: a group record (lsct, key pass) holding one normal layer over the bottom ramp"
        extra = (note + "; " if note else "") + (FILL_NOTE if formula else "merged image is flat mid-grey")
        cases.append(Case(blend_file(key), key, "blend", tests, source, "formula" if formula else NEEDS, extra))
    for name, ekey, what, store in STYLE_ROWS:
        cases.append(Case(f"style_{name}.psd", ekey, "style", what, NEEDS, NEEDS,
                          f"one 32 x 32 square shape layer over a grey bottom layer; {store}; merged image grey"))
    return cases


CASES = _build_cases()


def render_markdown():
    lines = ["# PSD blend and layer-style cases", "",
             "Written by `psd_cases.py` (this file is its `--table` output). Sources: Adobe Photoshop File Formats",
             "Specification; W3C Compositing and Blending Level 1. Canvas 64 x 64, 8-bit RGB.", "",
             "| file | key | what it tests | expected result from | status |", "|---|---|---|---|---|"]
    for c in CASES:
        lines.append(f"| {c.file} | `{c.key}` | {c.tests} | {c.source} | {c.status} |")
    lines += ["", "Notes per case:", ""]
    lines += [f"- {c.file}: {c.note}" for c in CASES if c.note]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- PSD bytes (Adobe spec layout)

def _pascal(name):
    raw = name.encode("latin-1")
    data = bytes([len(raw)]) + raw
    return data + b"\0" * (-len(data) % 4)


def _block(key, data):
    """Additional layer info: '8BIM', key, length rounded up to even, data."""
    data += b"\0" * (len(data) % 2)
    return b"8BIM" + key + struct.pack(">I", len(data)) + data


def _layer(name, rect, rgb, alpha, key=b"norm", opacity=255, blocks=()):
    return {"name": name, "rect": rect, "rgb": rgb, "alpha": alpha, "key": key, "opacity": opacity,
            "blocks": list(blocks)}


def _record(lyr):
    top, left, bottom, right = lyr["rect"]
    extra = struct.pack(">I", 0) + struct.pack(">I", 0) + _pascal(lyr["name"]) + b"".join(lyr["blocks"])
    size = 2 + (bottom - top) * (right - left)
    if lyr["rgb"] is None:
        size = 2
    chans = b"".join(struct.pack(">hI", cid, size) for cid in (-1, 0, 1, 2))
    return (struct.pack(">iiii", top, left, bottom, right) + struct.pack(">H", 4) + chans + b"8BIM" + lyr["key"]
            + bytes([lyr["opacity"], 0, 0, 0]) + struct.pack(">I", len(extra)) + extra)


def _channels(lyr):
    out = b""
    for planes in (lyr["alpha"], *(lyr["rgb"][..., i] if lyr["rgb"] is not None else None for i in range(3))):
        out += struct.pack(">H", 0) + (b"" if planes is None else np.ascontiguousarray(planes, np.uint8).tobytes())
    return out


def build_psd(layers, merged):
    """layers: bottom first. merged: (H, W, 3) uint8."""
    info = struct.pack(">h", len(layers)) + b"".join(_record(lyr) for lyr in layers)
    info += b"".join(_channels(lyr) for lyr in layers)
    info += b"\0" * (len(info) % 2)
    layer_mask = struct.pack(">I", len(info)) + info + struct.pack(">I", 0)
    header = b"8BPS" + struct.pack(">H", 1) + b"\0" * 6 + struct.pack(">HIIHH", 3, H, W, 8, 3)
    image = struct.pack(">H", 0) + np.ascontiguousarray(merged.transpose(2, 0, 1), np.uint8).tobytes()
    return (header + struct.pack(">I", 0) + struct.pack(">I", 0) + struct.pack(">I", len(layer_mask)) + layer_mask
            + image)


# ---------------------------------------------------------------- effects

def _color(r, g, b):
    return struct.pack(">5H", 0, r * 257, g * 257, b * 257, 0)  # RGB space id 0, then 4 16-bit components


def _effect(key, body):
    return b"8BIM" + key + struct.pack(">I", len(body)) + body


def _blend(key):
    return b"8BIM" + key


def lrfx(style):
    """The effects layer block (key lrFX): cmnS plus one effect, version 2 where the spec has native colour."""
    common = _effect(b"cmnS", struct.pack(">IB", 0, 1) + b"\0\0")
    # cmnS body: size 7 = version (4) + visible (1) + unused (2); _effect adds the size field
    black, yellow, white, blue = _color(0, 0, 0), _color(255, 255, 0), _color(255, 255, 255), _color(0, 0, 255)
    if style in ("dsdw", "isdw"):
        body = (struct.pack(">IIIII", 2, 8, 0, 120, 6) + black + _blend(b"mul ") + bytes([1, 1, 191]) + black)
    elif style == "oglw":
        body = struct.pack(">III", 2, 10, 0) + yellow + _blend(b"scrn") + bytes([1, 191]) + yellow
    elif style == "iglw":
        body = struct.pack(">III", 2, 10, 0) + yellow + _blend(b"scrn") + bytes([1, 191, 0]) + yellow
    elif style == "bevl":
        body = (struct.pack(">IIII", 2, 120, 100, 5) + _blend(b"scrn") + _blend(b"mul ") + white + black
                + bytes([1, 191, 191, 1, 1, 1]) + white + black)
    elif style == "sofi":
        body = struct.pack(">I", 2) + _blend(b"norm") + blue + bytes([255, 1]) + blue
    else:
        raise ValueError(style)
    return _block(b"lrFX", struct.pack(">HH", 0, 2) + common + _effect(style.encode(), body))


def _d_str(s):
    return struct.pack(">I", len(s) + 1) + (s + "\0").encode("utf-16-be")


def _d_id(s):
    return struct.pack(">I", 0) + s.encode() if len(s) == 4 else struct.pack(">I", len(s)) + s.encode()


def _item(key, typ, value):
    return _d_id(key) + typ.encode() + value


def _dbool(v):
    return b"\1" if v else b"\0"


def _unt(unit, v):
    return unit.encode() + struct.pack(">d", v)


def _enum(kind, val):
    return _d_id(kind) + _d_id(val)


def _obj(cls, items):
    return _d_str("") + _d_id(cls) + struct.pack(">I", len(items)) + b"".join(items)


def _rgbc(r, g, b):
    return _obj("RGBC", [_item(k, "doub", struct.pack(">d", v)) for k, v in (("Rd  ", r), ("Grn ", g), ("Bl  ", b))])


def _gradient():
    stops = [_obj("Clrt", [_item("Clr ", "Objc", _rgbc(c, c, c)), _item("Type", "enum", _enum("Clry", "UsrS")),
                           _item("Lctn", "long", struct.pack(">i", loc)), _item("Mdpn", "long", struct.pack(">i", 50))])
             for c, loc in ((0, 0), (255, 4096))]
    alpha = [_obj("TrnS", [_item("Opct", "UntF", _unt("#Prc", 100)), _item("Lctn", "long", struct.pack(">i", loc)),
                           _item("Mdpn", "long", struct.pack(">i", 50))]) for loc in (0, 4096)]
    return _obj("Grdn", [_item("Nm  ", "TEXT", _d_str("Black, White")), _item("GrdF", "enum", _enum("GrdF", "CstS")),
                         _item("Intr", "doub", struct.pack(">d", 4096)),
                         _item("Clrs", "VlLs", struct.pack(">I", 2) + b"".join(b"Objc" + s for s in stops)),
                         _item("Trns", "VlLs", struct.pack(">I", 2) + b"".join(b"Objc" + s for s in alpha))])


def lfx2(style):
    """Object-based effects (key lfx2): version 0, descriptor version 16, then a descriptor. The spec page gives
    only that framing; the item keys below are NOT in the page (written from memory), so these four files are
    unconfirmed until a Photoshop reference opens them."""
    common = [_item("enab", "bool", _dbool(True)), _item("Md  ", "enum", _enum("BlnM", "Nrml")),
              _item("Opct", "UntF", _unt("#Prc", 100))]
    if style == "ChFX":
        inner = [_item("enab", "bool", _dbool(True)), _item("Md  ", "enum", _enum("BlnM", "Mltp")),
                 _item("Clr ", "Objc", b"" + _rgbc(0, 0, 0)), _item("Opct", "UntF", _unt("#Prc", 50)),
                 _item("Ang ", "UntF", _unt("#Ang", 19)), _item("Dstn", "UntF", _unt("#Pxl", 11)),
                 _item("blur", "UntF", _unt("#Pxl", 14)), _item("InvT", "bool", _dbool(True))]
    elif style == "GrFl":
        inner = common + [_item("Grad", "Objc", _gradient()), _item("Angl", "UntF", _unt("#Ang", 90)),
                          _item("Type", "enum", _enum("GrdT", "Lnr "))]
    elif style == "patternFill":
        pattern = _obj("Ptrn", [_item("Nm  ", "TEXT", _d_str("test pattern")),
                                _item("Idnt", "TEXT", _d_str("00000000-0000-0000-0000-000000000000"))])
        inner = common + [_item("Ptrn", "Objc", pattern), _item("Scl ", "UntF", _unt("#Prc", 100))]
    elif style == "FrFX":
        inner = [_item("enab", "bool", _dbool(True)), _item("Styl", "enum", _enum("FStl", "OutF")),
                 _item("PntT", "enum", _enum("FrFl", "SClr")), _item("Md  ", "enum", _enum("BlnM", "Nrml")),
                 _item("Opct", "UntF", _unt("#Prc", 100)), _item("Sz  ", "UntF", _unt("#Pxl", 3)),
                 _item("Clr ", "Objc", _rgbc(255, 0, 0))]
    else:
        raise ValueError(style)
    top = _obj("null", [_item("Scl ", "UntF", _unt("#Prc", 100)), _item("masterFXSwitch", "bool", _dbool(True)),
                        _item(style, "Objc", _obj(style, inner))])
    return _block(b"lfx2", struct.pack(">II", 0, 16) + top)


# ---------------------------------------------------------------- the files

def _ramp(n):
    """n values from 8 to 247: never 0 or 255, so divide and the dodge and burn edge cases are not hit."""
    return np.rint(np.linspace(8, 247, n)).astype(np.uint8)


def _bottom_pixels():
    t = np.tile(_ramp(W), (H, 1))
    return np.stack([t, 255 - t, np.full_like(t, 128)], axis=-1)


def _top_pixels():
    u = np.tile(_ramp(H)[:, None], (1, W))
    return np.stack([u, 64 + u // 2, 255 - u], axis=-1)


# In these modes Photoshop brings the layer's colour towards the one that changes nothing by its opacity, and shows the
# mix of that alone (read off its output; W3C mixes the full blend with what is below).
MEASURED = {"div ": 0.0, "idiv": 1.0, "diff": 0.0}


def _merged_blend(key, funcs):
    bottom = _bottom_pixels() / 255
    top = _top_pixels() / 255
    out = np.full((H, W, 3), GREY, np.uint8)
    if key not in BLEND_FUNCS:
        return out
    ones = np.ones((H, W))
    for (r0, r1), alpha in zip(BANDS[:2], (1.0, 0.5)):
        if key in MEASURED and alpha < 1:
            full = (funcs or BLEND_FUNCS)[key](bottom, MEASURED[key] * (1 - alpha) + top * alpha)
        else:
            full = composite(key, bottom, ones, top, ones * alpha, funcs)[2]
        out[r0:r1] = np.rint(full[r0:r1] * 255).astype(np.uint8)
    return out


def blend_psd(key, funcs=None):
    bottom = _layer("bottom", (0, 0, H, W), _bottom_pixels(), np.full((H, W), 255, np.uint8))
    top = _top_pixels()
    layers = [bottom]
    group = key == "pass"
    if group:
        layers.append(_layer("</Layer group>", (0, 0, 0, 0), None, None, blocks=[_block(b"lsct", struct.pack(">I", 3))]))
    for name, (r0, r1), opacity, fill in (("band 100", BANDS[0], 255, None), ("band op50", BANDS[1], 128, None),
                                          ("band fill50", BANDS[2], 255, 128)):
        blocks = [_block(b"iOpa", bytes([fill]))] if fill is not None else []
        layers.append(_layer(name, (r0, 0, r1, W), top[r0:r1], np.full((r1 - r0, W), 255, np.uint8),
                             b"norm" if group else key.encode(), opacity, blocks))
    if group:
        layers.append(_layer("Group 1", (0, 0, 0, 0), None, None, b"pass",
                             blocks=[_block(b"lsct", struct.pack(">I", 1) + b"8BIM" + b"pass")]))
    return build_psd(layers, _merged_blend(key, funcs))


def style_psd(style):
    grey = np.full((H, W, 3), GREY, np.uint8)
    shape = np.zeros((32, 32, 3), np.uint8)
    shape[...] = (200, 40, 40)
    fx = lrfx(style) if style in ("dsdw", "isdw", "oglw", "iglw", "bevl", "sofi") else lfx2(style)
    layers = [_layer("bottom", (0, 0, H, W), grey, np.full((H, W), 255, np.uint8)),
              _layer("shape", (16, 16, 48, 48), shape, np.full((32, 32), 255, np.uint8), blocks=[fx])]
    return build_psd(layers, grey)


def write_all(folder, funcs=None):
    """Write every case into folder; returns the list of paths. funcs swaps blend formulas (for the controls)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for c in CASES:
        data = blend_psd(c.key, funcs) if c.kind == "blend" else style_psd(c.key)
        path = folder / c.file
        path.write_bytes(data)
        paths.append(path)
    return paths


if __name__ == "__main__":
    if sys.argv[1:] == ["--table"]:
        sys.stdout.write(render_markdown())
    elif len(sys.argv) == 2:
        for p in write_all(sys.argv[1]):
            print(p)
    else:
        sys.exit(__doc__)
