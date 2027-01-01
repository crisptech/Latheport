"""M16 16b: the metafile test set, made on this PC by Windows itself (no downloads).

    python benchmarks/scorecard/m16_metafiles.py <out dir>            (work/m16/metafiles)

- EMF through GDI (CreateEnhMetaFile and the drawing calls) and WMF through CreateMetaFile, covering header and
  bounds, mapping modes and world transforms, pens, brushes (solid, hatched, pattern), paths, polygons and
  poly-Beziers, arcs and ellipses, text (ExtTextOut: fonts, alignment, rotation; Latin, Arabic and Chinese), bitmaps
  (StretchDIBits, BitBlt, StretchBlt with DIBs), clipping and SaveDC/RestoreDC;
- EMF+ through GDI+ (GdipRecordMetafileFileName, dual and EMF+ only);
- LibreOffice exports (emf, wmf) of SVG drawings made here, with --lo (LibreOffice from documents.py's place);
- the WMF inside the Word corpus (copied out, read only).

Seeded (random.Random(16)); manifest.json lists each file, what it covers and the words it holds."""

from __future__ import annotations

import json
import math
import random
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m16_winapi as G

ROOT = Path(__file__).resolve().parents[2]
RNG = random.Random(16)
LATIN = "The quick brown fox jumps over the lazy dog"
ARABIC = "مرحبا بالعالم"
ARABIC2 = "النص العربي هنا"
CHINESE = "你好世界"
CHINESE2 = "这是一个测试"
MANIFEST: list[dict] = []
CODEPAGES = {1: "cp1252", 0: "cp1252", 178: "cp1256", 134: "gbk", 136: "big5", 128: "cp932"}

# logical drawing area for most cases: 1000 x 750 mapped onto a 160 x 120 mm frame
LW, LH = 1000, 750
FRAME = (0, 0, 16000, 12000)  # 0.01 mm


def color():
    return G.rgb(RNG.randrange(256), RNG.randrange(256), RNG.randrange(256))


class DC:
    """A metafile DC with small helpers; objects made are deleted when the file is closed."""

    def __init__(self, hdc, wmf: bool):
        self.hdc = hdc
        self.wmf = wmf
        self.objs = []
        self.words: list[str] = []

    def keep(self, h):
        self.objs.append(h)
        return h

    def sel(self, h):
        return G.SelectObject(self.hdc, h)

    def pen(self, style=0, width=1, c=0):
        return self.sel(self.keep(G.CreatePen(style, width, c)))

    def xpen(self, style, width, c, dashes=None):
        lb = G.LOGBRUSH(0, c, 0)
        arr = None
        if dashes:
            arr = (G.D * len(dashes))(*dashes)
        return self.sel(self.keep(G.ExtCreatePen(style, width, lb, len(dashes or []), arr)))

    def brush(self, c):
        return self.sel(self.keep(G.CreateSolidBrush(c)))

    def hatch(self, style, c):
        return self.sel(self.keep(G.CreateHatchBrush(style, c)))

    def stock(self, n):
        return self.sel(G.GetStockObject(n))

    def font(self, face, height, weight=400, italic=0, underline=0, strike=0, esc=0, width=0, charset=1):
        self.charset = charset
        return self.sel(self.keep(G.CreateFontW(height, width, esc, esc, weight, italic, underline, strike, charset,
                                                0, 0, 0, 0, face)))

    def text(self, x, y, s, opts=0, rect=None, dx=None):
        rc = G.RECT(*rect) if rect else None
        arr = (G.I * len(dx))(*dx) if dx else None
        if self.wmf and not s.isascii():  # a WMF holds 8-bit text in the font's code page, as Word writes it
            raw = s.encode(CODEPAGES.get(getattr(self, "charset", 1), "cp1252"), "replace")
            G.ExtTextOutA(self.hdc, x, y, opts, ctypes_ref(rc), raw, len(raw), arr)
            s = raw.decode(CODEPAGES.get(getattr(self, "charset", 1), "cp1252"))
        else:
            G.ExtTextOutW(self.hdc, x, y, opts, ctypes_ref(rc), s, len(s), arr)
        self.words.append(s)

    def close(self):
        pass


def ctypes_ref(v):
    import ctypes
    return ctypes.byref(v) if v is not None else None


def std_map(d: DC, w=LW, h=LH, frame=None):
    """MM_ANISOTROPIC: logical (0,0)-(w,h) onto the frame, in the reference device's pixels."""
    frame = frame or FRAME
    hdc = d.hdc
    G.SetMapMode(hdc, 8)
    G.SetWindowOrgEx(hdc, 0, 0, None)
    G.SetWindowExtEx(hdc, w, h, None)
    if d.wmf:
        return
    px = G.GetDeviceCaps(hdc, 8) / G.GetDeviceCaps(hdc, 4)  # HORZRES / HORZSIZE: pixels per mm
    py = G.GetDeviceCaps(hdc, 10) / G.GetDeviceCaps(hdc, 6)
    G.SetViewportOrgEx(hdc, round(frame[0] / 100 * px), round(frame[1] / 100 * py), None)
    G.SetViewportExtEx(hdc, round((frame[2] - frame[0]) / 100 * px), round((frame[3] - frame[1]) / 100 * py), None)


# ---- cases (each draws on d in the logical 1000 x 750 area unless it sets its own mapping)

def c_shapes(d):
    std_map(d)
    for i in range(12):
        d.pen(0, RNG.choice([1, 2, 4, 8]), color())
        d.brush(color())
        x, y = 40 + (i % 4) * 240, 40 + (i // 4) * 240
        [G.Rectangle, G.Ellipse, lambda h, a, b, c_, e: G.RoundRect(h, a, b, c_, e, 60, 40)][i % 3](
            d.hdc, x, y, x + 200, y + 180)


def c_pens(d):
    std_map(d)
    for i, st in enumerate([0, 1, 2, 3, 4, 5, 6]):  # solid dash dot dashdot dashdotdot null insideframe
        d.pen(st, 1 if st in (1, 2, 3, 4) else 6, color())
        G.MoveToEx(d.hdc, 40, 40 + i * 50, None)
        G.LineTo(d.hdc, 460, 40 + i * 50)
    d.stock(5)  # NULL_BRUSH
    G.Rectangle(d.hdc, 40, 400, 460, 700)
    caps = [0x000, 0x100, 0x200]  # round, square, flat
    joins = [0x0000, 0x1000, 0x2000]  # round, bevel, miter
    for i in range(3):
        for j in range(3):
            d.xpen(0x10000 | caps[i] | joins[j], 24, color())  # PS_GEOMETRIC
            x, y = 520 + j * 150, 60 + i * 220
            G.Polyline(d.hdc, G.points([(x, y + 150), (x + 60, y), (x + 120, y + 150)]), 3)
    d.xpen(0x10000 | 7 | 0x200, 6, color(), [30, 10, 6, 10])  # PS_USERSTYLE
    G.MoveToEx(d.hdc, 40, 720, None)
    G.LineTo(d.hdc, 960, 720)


def c_hatch(d):
    std_map(d)
    for i in range(6):
        d.pen(0, 2, 0)
        d.hatch(i, color())
        if i % 2:
            G.SetBkMode(d.hdc, 2)  # OPAQUE
            G.SetBkColor(d.hdc, color())
        else:
            G.SetBkMode(d.hdc, 1)
        x, y = 40 + (i % 3) * 320, 40 + (i // 3) * 360
        (G.Ellipse if i == 4 else G.Rectangle)(d.hdc, x, y, x + 280, y + 320)


def c_pattern(d):
    std_map(d)
    mono = bytes([0xAA, 0, 0x55, 0, 0xAA, 0, 0x55, 0, 0xF0, 0, 0x0F, 0, 0xF0, 0, 0x0F, 0])
    bmp = d.keep(G.CreateBitmap(8, 8, 1, 1, mono))
    G.SetTextColor(d.hdc, G.rgb(200, 0, 0))
    G.SetBkColor(d.hdc, G.rgb(255, 255, 160))
    d.sel(d.keep(G.CreatePatternBrush(bmp)))
    d.pen(0, 3, 0)
    G.Rectangle(d.hdc, 40, 40, 480, 340)
    dib = G.bitmapinfo(8, 8, 24) + G.dib_rows(8, 8, 24, lambda x, y: (255, 128, 0) if (x // 2 + y // 2) % 2 else (0, 64, 200))
    d.sel(d.keep(G.CreateDIBPatternBrushPt(dib, 0)))
    G.Ellipse(d.hdc, 520, 40, 960, 340)
    pal = [(0, 0, 0), (255, 255, 255), (0, 160, 0), (230, 230, 0)]
    dib8 = G.bitmapinfo(16, 16, 8, pal) + G.dib_rows(16, 16, 8, lambda x, y: (x // 4 + y // 4) % 4)
    d.sel(d.keep(G.CreateDIBPatternBrushPt(dib8, 0)))
    G.Polygon(d.hdc, G.points([(60, 700), (500, 400), (940, 700)]), 3)


def c_polys(d):
    std_map(d)
    star = [(250 + 200 * math.cos(math.radians(90 + 144 * i)), 220 - 200 * math.sin(math.radians(90 + 144 * i)))
            for i in range(5)]
    d.pen(0, 2, 0)
    d.brush(color())
    G.SetPolyFillMode(d.hdc, 1)  # ALTERNATE
    G.Polygon(d.hdc, G.points(star), 5)
    G.SetPolyFillMode(d.hdc, 2)  # WINDING
    G.Polygon(d.hdc, G.points([(x + 480, y) for x, y in star]), 5)
    pts = [(60, 460), (300, 460), (300, 720), (60, 720), (120, 520), (240, 520), (240, 660), (120, 660)]
    d.brush(color())
    G.SetPolyFillMode(d.hdc, 1)
    G.PolyPolygon(d.hdc, G.points(pts), (G.I * 2)(4, 4), 2)
    d.pen(0, 3, color())
    zig = [(360 + i * 40, 460 + (i % 2) * 80) for i in range(14)]
    G.Polyline(d.hdc, G.points(zig), len(zig))
    d.pen(0, 5, color())
    G.MoveToEx(d.hdc, 360, 620, None)
    G.PolylineTo(d.hdc, G.points([(500, 720), (640, 600), (780, 720), (940, 600)]), 4)
    d.pen(0, 2, color())
    pp = [(400, 740), (960, 740), (960, 560), (900, 560)]
    G.PolyPolyline(d.hdc, G.points(pp), (G.D * 2)(2, 2), 2)


def c_beziers(d):
    std_map(d)
    d.pen(0, 4, color())
    G.PolyBezier(d.hdc, G.points([(40, 300), (200, 20), (400, 580), (560, 300), (700, 40), (800, 600), (960, 300)]), 7)
    d.pen(0, 2, color())
    G.MoveToEx(d.hdc, 40, 500, None)
    G.PolyBezierTo(d.hdc, G.points([(200, 380), (300, 740), (500, 600), (700, 460), (800, 740), (960, 600)]), 6)
    d.pen(0, 3, color())
    d.brush(color())
    types = bytes([6, 2, 4, 4, 4, 3, 6, 2])  # moveto lineto bezier*3 lineto|close moveto lineto
    G.BeginPath(d.hdc)
    G.PolyDraw(d.hdc, G.points([(100, 650), (300, 650), (350, 560), (450, 740), (500, 650), (600, 650),
                                (700, 700), (900, 700)]), types, 8)
    G.EndPath(d.hdc)
    G.StrokeAndFillPath(d.hdc)


def c_arcs(d):
    std_map(d)
    d.pen(0, 4, color())
    d.brush(color())
    G.Arc(d.hdc, 40, 40, 300, 300, 300, 170, 40, 40)
    G.Chord(d.hdc, 340, 40, 640, 300, 640, 100, 340, 250)
    G.Pie(d.hdc, 680, 40, 960, 300, 960, 170, 820, 40)
    G.SetArcDirection(d.hdc, 2)  # clockwise
    d.pen(0, 3, color())
    G.Arc(d.hdc, 40, 360, 300, 700, 300, 530, 170, 360)
    d.brush(color())
    G.Pie(d.hdc, 340, 360, 640, 700, 640, 530, 490, 360)
    G.SetArcDirection(d.hdc, 1)
    d.pen(0, 5, color())
    G.MoveToEx(d.hdc, 700, 530, None)
    G.ArcTo(d.hdc, 700, 380, 960, 680, 960, 530, 830, 680)
    G.MoveToEx(d.hdc, 780, 720, None)
    G.AngleArc(d.hdc, 830, 720, 60, 30.0, 240.0)


def c_paths(d):
    std_map(d)
    d.pen(0, 6, color())
    d.brush(color())
    G.BeginPath(d.hdc)
    G.MoveToEx(d.hdc, 60, 60, None)
    G.LineTo(d.hdc, 400, 60)
    G.LineTo(d.hdc, 230, 330)
    G.CloseFigure(d.hdc)
    G.Ellipse(d.hdc, 150, 120, 450, 380)
    G.EndPath(d.hdc)
    G.SetPolyFillMode(d.hdc, 1)
    G.StrokeAndFillPath(d.hdc)
    G.BeginPath(d.hdc)
    G.Rectangle(d.hdc, 520, 60, 940, 360)
    G.Ellipse(d.hdc, 600, 120, 860, 300)
    G.EndPath(d.hdc)
    G.SetPolyFillMode(d.hdc, 2)
    G.FillPath(d.hdc)
    d.pen(0, 10, color())
    G.BeginPath(d.hdc)
    G.MoveToEx(d.hdc, 60, 700, None)
    G.PolyBezierTo(d.hdc, G.points([(200, 400), (400, 900), (520, 500)]), 3)
    G.LineTo(d.hdc, 940, 700)
    G.EndPath(d.hdc)
    G.StrokePath(d.hdc)


def c_text_latin(d):
    std_map(d)
    faces = ["Arial", "Times New Roman", "Courier New", "Georgia", "Verdana"]
    y = 20
    for i, face in enumerate(faces):
        d.font(face, -(28 + 6 * i), 700 if i == 1 else 400, italic=1 if i == 2 else 0, underline=1 if i == 3 else 0,
               strike=1 if i == 4 else 0)
        G.SetTextColor(d.hdc, color())
        G.SetBkMode(d.hdc, 1)
        d.text(30, y, f"{face}: {LATIN}"[:40])
        y += 70 + 6 * i
    G.SetTextColor(d.hdc, 0)
    d.font("Arial", -32)
    for j, (al, name) in enumerate([(0, "left top"), (6, "center top"), (2, "right top"), (24, "left baseline"),
                                    (8, "left bottom")]):
        G.SetTextAlign(d.hdc, al)
        d.pen(0, 1, G.rgb(255, 0, 0))
        G.MoveToEx(d.hdc, 500, 450 + j * 60, None)
        G.LineTo(d.hdc, 520, 450 + j * 60)
        d.text(500, 450 + j * 60, f"Align {name}")
    G.SetTextAlign(d.hdc, 0)


def c_text_rotated(d):
    std_map(d)
    G.SetBkMode(d.hdc, 1)
    for i, esc in enumerate([0, 450, 900, 1800, 2700, 3150]):
        d.font("Arial", -36, esc=esc)
        G.SetTextColor(d.hdc, color())
        d.text(500, 375, f"Turned {esc // 10}")
    G.SetGraphicsMode(d.hdc, 2)
    xf = G.XFORM(math.cos(0.4), math.sin(0.4), -math.sin(0.4), math.cos(0.4), 0, 0)
    G.SetWorldTransform(d.hdc, xf)
    d.font("Times New Roman", -40, 700)
    G.SetTextColor(d.hdc, G.rgb(0, 0, 160))
    d.text(200, 0, "World turned text")


def c_text_opaque(d):
    std_map(d)
    d.font("Arial", -40)
    G.SetTextColor(d.hdc, G.rgb(255, 255, 255))
    G.SetBkColor(d.hdc, G.rgb(0, 90, 180))
    d.text(40, 40, "Opaque box", opts=2, rect=(30, 30, 500, 100))  # ETO_OPAQUE
    G.SetBkMode(d.hdc, 2)
    G.SetBkColor(d.hdc, G.rgb(255, 230, 0))
    G.SetTextColor(d.hdc, 0)
    d.text(40, 140, "Opaque background mode")
    G.SetBkMode(d.hdc, 1)
    d.text(40, 240, "Clipped to a short box here", opts=4, rect=(40, 240, 330, 300))  # ETO_CLIPPED
    s = "Spaced out letters"
    d.text(40, 340, s, dx=[38] * len(s))
    G.SetTextAlign(d.hdc, 1)  # TA_UPDATECP
    G.MoveToEx(d.hdc, 40, 460, None)
    d.text(0, 0, "First, ")
    G.SetTextColor(d.hdc, G.rgb(200, 0, 0))
    d.text(0, 0, "then more.")
    G.SetTextAlign(d.hdc, 0)
    d.font("Courier New", 60, 700)  # cell height, not em size
    d.text(40, 560, "Cell height 60")
    d.font("Arial", -40, width=40)
    d.text(560, 560, "Wide font")


def c_text_arabic(d):
    std_map(d)
    G.SetBkMode(d.hdc, 1)
    for i, face in enumerate(["Arial", "Tahoma", "Times New Roman"]):
        d.font(face, -48, charset=178)
        G.SetTextColor(d.hdc, color())
        G.SetTextAlign(d.hdc, 2 if i == 1 else 0)
        d.text(960 if i == 1 else 40, 60 + i * 150, ARABIC if i != 2 else ARABIC2)
    G.SetTextAlign(d.hdc, 0)
    d.font("Arial", -40)
    G.SetTextColor(d.hdc, 0)
    d.text(40, 560, "Mixed: " + ARABIC + " end")


def c_text_chinese(d):
    std_map(d)
    G.SetBkMode(d.hdc, 1)
    for i, face in enumerate(["SimSun", "Microsoft YaHei", "Arial"]):
        d.font(face, -56, charset=134 if i < 2 else 1)
        G.SetTextColor(d.hdc, color())
        d.text(40, 60 + i * 160, (CHINESE if i != 1 else CHINESE2) + (" Latin" if i == 2 else ""))
    d.font("SimSun", -40, esc=900, charset=134)
    d.text(880, 700, CHINESE)


def c_text_mixed(d):
    std_map(d)
    G.SetBkMode(d.hdc, 1)
    d.font("Arial", -36)
    lines = [LATIN, ARABIC + " " + ARABIC2, CHINESE + CHINESE2, "Numbers 1234567890 and signs ?!&%"]
    for i, s in enumerate(lines):
        G.SetTextColor(d.hdc, color())
        d.text(40, 60 + i * 150, s)


def _dib(w, h, bpp, seed):
    r = random.Random(seed)
    if bpp == 24:
        cs = [(r.randrange(256), r.randrange(256), r.randrange(256)) for _ in range(4)]
        return G.bitmapinfo(w, h, 24) + G.dib_rows(w, h, 24, lambda x, y: tuple(
            int(cs[0][k] * (1 - x / w) * (1 - y / h) + cs[1][k] * (x / w) * (1 - y / h) + cs[2][k] * (1 - x / w) * (y / h)
                + cs[3][k] * (x / w) * (y / h)) for k in range(3)))
    if bpp == 8:
        pal = [(r.randrange(256), r.randrange(256), r.randrange(256)) for _ in range(16)]
        return G.bitmapinfo(w, h, 8, pal) + G.dib_rows(w, h, 8, lambda x, y: ((x * 4 // w) + (y * 4 // h) * 4) % 16)
    if bpp == 4:
        pal = [(r.randrange(256), r.randrange(256), r.randrange(256)) for _ in range(16)]
        return G.bitmapinfo(w, h, 4, pal) + G.dib_rows(w, h, 4, lambda x, y: (x // 6 + y // 6) % 16)
    pal = [(20, 20, 120), (250, 250, 200)]
    return G.bitmapinfo(w, h, 1, pal) + G.dib_rows(w, h, 1, lambda x, y: (x // 5 + y // 5) % 2)


def c_bitmaps(d):
    std_map(d)
    G.SetStretchBltMode(d.hdc, 3)  # COLORONCOLOR
    for i, (bpp, box) in enumerate([(24, (40, 40, 300, 200)), (8, (360, 40, 280, 200)), (4, (680, 40, 280, 200)),
                                    (1, (40, 300, 300, 200))]):
        w, h = 48, 32
        dib = _dib(w, h, bpp, i)
        head = 40 + 4 * (2 ** bpp if bpp <= 8 else 0)
        G.StretchDIBits(d.hdc, *box, 0, 0, w, h, dib[head:], dib[:head], 0, 0x00CC0020)
    dib = _dib(40, 40, 24, 7)
    G.StretchDIBits(d.hdc, 760, 700, 200, -360, 0, 0, 40, 40, dib[40:], dib[:40], 0, 0x00CC0020)  # flipped
    G.StretchDIBits(d.hdc, 400, 320, 300, 160, 10, 10, 20, 20, dib[40:], dib[:40], 0, 0x00CC0020)  # part


def c_bitblt(d):
    std_map(d)
    d.brush(G.rgb(0, 160, 0))
    d.pen(0, 1, 0)
    G.Rectangle(d.hdc, 40, 40, 960, 710)
    mem = G.CreateCompatibleDC(None)
    import ctypes
    bits = ctypes.c_void_p()
    info = G.bitmapinfo(64, 64, 24)
    bmp = G.CreateDIBSection(mem, info, 0, ctypes.byref(bits), None, 0)
    old = G.SelectObject(mem, bmp)
    G.PatBlt(mem, 0, 0, 64, 64, 0x00FF0062)
    br = G.CreateSolidBrush(G.rgb(220, 0, 0))
    ob = G.SelectObject(mem, br)
    G.Ellipse(mem, 4, 4, 60, 60)
    G.SelectObject(mem, ob)
    G.DeleteObject(br)
    G.BitBlt(d.hdc, 80, 80, 64, 64, mem, 0, 0, 0x00CC0020)  # SRCCOPY at its own size
    G.StretchBlt(d.hdc, 200, 80, 300, 260, mem, 0, 0, 64, 64, 0x00CC0020)
    G.StretchBlt(d.hdc, 540, 80, 300, 260, mem, 0, 0, 64, 64, 0x008800C6)  # SRCAND
    G.SelectObject(mem, old)
    G.DeleteObject(bmp)
    G.DeleteDC(mem)
    d.brush(G.rgb(0, 0, 200))
    G.PatBlt(d.hdc, 80, 400, 260, 120, 0x00F00021)  # PATCOPY
    G.PatBlt(d.hdc, 400, 400, 260, 120, 0x00550009)  # DSTINVERT
    G.PatBlt(d.hdc, 700, 400, 200, 120, 0x00000042)  # BLACKNESS
    G.PatBlt(d.hdc, 80, 560, 300, 120, 0x00FF0062)  # WHITENESS


def c_clip_rects(d):
    std_map(d)
    G.SaveDC(d.hdc)
    G.IntersectClipRect(d.hdc, 100, 100, 600, 500)
    G.ExcludeClipRect(d.hdc, 250, 200, 400, 350)
    d.pen(0, 1, 0)
    d.brush(color())
    G.Ellipse(d.hdc, 40, 40, 700, 700)
    d.pen(0, 8, color())
    for i in range(0, 1000, 60):
        G.MoveToEx(d.hdc, i, 0, None)
        G.LineTo(d.hdc, i + 300, 750)
    G.RestoreDC(d.hdc, -1)
    d.brush(color())
    G.Rectangle(d.hdc, 720, 400, 960, 700)


def c_clip_regions(d):
    std_map(d)
    hdc = d.hdc
    rg = d.keep(G.CreateEllipticRgn(100, 80, 500, 400))
    G.SelectClipRgn(hdc, rg)
    rg2 = d.keep(G.CreatePolygonRgn(G.points([(450, 380), (900, 300), (800, 700)]), 3, 1))
    G.ExtSelectClipRgn(hdc, rg2, 2)  # RGN_OR
    rg3 = d.keep(G.CreateRectRgn(300, 250, 700, 450))
    G.ExtSelectClipRgn(hdc, rg3, 4)  # RGN_DIFF
    d.pen(0, 1, 0)
    for i in range(10):
        d.brush(color())
        G.Rectangle(hdc, 0, i * 75, 1000, i * 75 + 75)
    G.OffsetClipRgn(hdc, -60, 0)
    d.pen(0, 6, 0)
    G.MoveToEx(hdc, 0, 0, None)
    G.LineTo(hdc, 1000, 750)
    G.SelectClipRgn(hdc, None)
    d.pen(0, 2, G.rgb(0, 0, 255))
    d.stock(5)
    G.Rectangle(hdc, 20, 20, 980, 730)


def c_clip_path(d):
    std_map(d)
    hdc = d.hdc
    G.BeginPath(hdc)
    G.Ellipse(hdc, 100, 50, 600, 700)
    G.Polygon(hdc, G.points([(500, 100), (950, 375), (500, 650)]), 3)
    G.EndPath(hdc)
    G.SetPolyFillMode(hdc, 2)
    G.SelectClipPath(hdc, 5)  # RGN_COPY
    d.pen(0, 12, color())
    for i in range(-750, 1000, 40):
        G.MoveToEx(hdc, i, 0, None)
        G.LineTo(hdc, i + 750, 750)
    G.SelectClipRgn(hdc, None)


def c_regions(d):
    std_map(d)
    hdc = d.hdc
    a = d.keep(G.CreateRoundRectRgn(60, 60, 460, 360, 80, 80))
    b = d.keep(G.CreateEllipticRgn(300, 200, 700, 500))
    both = d.keep(G.CreateRectRgn(0, 0, 1, 1))
    G.CombineRgn(both, a, b, 3)  # RGN_XOR
    br = d.keep(G.CreateSolidBrush(color()))
    G.FillRgn(hdc, both, br)
    br2 = d.keep(G.CreateSolidBrush(color()))
    G.FrameRgn(hdc, b, br2, 8, 8)
    d.brush(color())
    c = d.keep(G.CreatePolygonRgn(G.points([(600, 450), (950, 450), (775, 720)]), 3, 1))
    G.PaintRgn(hdc, c)
    e = d.keep(G.CreateRectRgn(100, 450, 500, 700))
    G.InvertRgn(hdc, e)


def c_world(d):
    std_map(d)
    hdc = d.hdc
    G.SetGraphicsMode(hdc, 2)
    d.pen(0, 4, 0)
    for k in range(8):
        a = math.radians(k * 22.5)
        G.SetWorldTransform(hdc, G.XFORM(math.cos(a), math.sin(a), -math.sin(a), math.cos(a), 300, 375))
        d.brush(color())
        G.Rectangle(hdc, 20, -30, 260, 30)
    G.SetWorldTransform(hdc, G.XFORM(1, 0, 0.6, 1, 600, 150))  # shear
    d.brush(color())
    G.Ellipse(hdc, 0, 0, 200, 200)
    G.ModifyWorldTransform(hdc, G.XFORM(0.5, 0, 0, 1.6, 0, 0), 2)  # left multiply: scale then shear
    d.brush(color())
    G.Rectangle(hdc, 0, 160, 300, 320)
    G.ModifyWorldTransform(hdc, None, 1)  # identity
    d.pen(0, 2, G.rgb(255, 0, 0))
    G.MoveToEx(hdc, 0, 740, None)
    G.LineTo(hdc, 1000, 740)


def c_mapmodes(d):
    hdc = d.hdc
    px = G.GetDeviceCaps(hdc, 8) / G.GetDeviceCaps(hdc, 4)
    G.SetMapMode(hdc, 2)  # MM_LOMETRIC: 0.1 mm, y up
    G.SetViewportOrgEx(hdc, round(10 * px), round(110 * px), None)
    d.pen(0, 10, color())
    d.brush(color())
    G.Rectangle(hdc, 0, 0, 500, 400)  # 50 x 40 mm, upward
    d.font("Arial", -60)
    G.SetBkMode(hdc, 1)
    d.text(0, 520, "LOMETRIC")
    G.SetMapMode(hdc, 3)  # MM_HIMETRIC
    d.brush(color())
    G.Ellipse(hdc, 6000, 0, 10000, 4000)
    G.SetMapMode(hdc, 6)  # MM_TWIPS
    d.brush(color())
    G.RoundRect(hdc, 6200, 3000, 8400, 5600, 400, 400)
    G.SetMapMode(hdc, 4)  # MM_LOENGLISH
    d.pen(0, 3, color())
    G.MoveToEx(hdc, 0, -50, None)
    G.LineTo(hdc, 560, -50)
    d.font("Times New Roman", -30)
    d.text(10, -60, "LOENGLISH")


def c_isotropic(d):
    hdc = d.hdc
    px = G.GetDeviceCaps(hdc, 8) / G.GetDeviceCaps(hdc, 4)
    G.SetMapMode(hdc, 7)  # MM_ISOTROPIC
    G.SetWindowExtEx(hdc, 200, 100, None)
    G.SetViewportExtEx(hdc, round(160 * px), round(-120 * px), None)  # y up; isotropic shrinks to fit
    G.SetWindowOrgEx(hdc, -100, -50, None)
    G.SetViewportOrgEx(hdc, 0, round(120 * px), None)
    d.pen(0, 1, 0)
    d.brush(color())
    G.Rectangle(hdc, -90, -40, 90, 40)
    d.brush(color())
    G.Ellipse(hdc, -40, -40, 40, 40)
    G.OffsetWindowOrgEx(hdc, 30, 0, None)
    d.brush(color())
    G.Polygon(hdc, G.points([(0, 0), (60, 30), (60, -30)]), 3)


def c_savedc(d):
    std_map(d)
    hdc = d.hdc
    G.SetGraphicsMode(hdc, 2)
    d.pen(0, 6, G.rgb(200, 0, 0))
    d.brush(G.rgb(255, 220, 220))
    G.SaveDC(hdc)  # 1
    G.SetWorldTransform(hdc, G.XFORM(1, 0, 0, 1, 300, 0))
    d.pen(0, 2, G.rgb(0, 0, 200))
    G.IntersectClipRect(hdc, 0, 0, 300, 400)
    G.SaveDC(hdc)  # 2
    d.brush(G.rgb(200, 255, 200))
    G.SetWorldTransform(hdc, G.XFORM(0.5, 0, 0, 0.5, 300, 300))
    G.SaveDC(hdc)  # 3
    G.Rectangle(hdc, 0, 0, 400, 400)
    G.RestoreDC(hdc, -2)  # back to 1's state after save 2: translate 300, blue pen, clip
    G.Ellipse(hdc, 50, 50, 400, 500)
    G.RestoreDC(hdc, 1)  # first state
    G.Rectangle(hdc, 600, 450, 950, 700)


def c_chart(d):
    std_map(d)
    hdc = d.hdc
    vals = [RNG.randint(80, 520) for _ in range(7)]
    d.pen(0, 2, 0)
    G.MoveToEx(hdc, 100, 80, None)
    G.LineTo(hdc, 100, 640)
    G.LineTo(hdc, 940, 640)
    d.font("Arial", -22)
    G.SetBkMode(hdc, 1)
    G.SetTextAlign(hdc, 6)
    d.pen(1, 1, G.rgb(160, 160, 160))
    for k in range(0, 600, 100):
        G.MoveToEx(hdc, 100, 640 - k, None)
        G.LineTo(hdc, 940, 640 - k)
    G.SetTextAlign(hdc, 2 | 24)
    for k in range(0, 600, 100):
        d.text(90, 640 - k + 8, str(k))
    G.SetTextAlign(hdc, 6)
    for i, v in enumerate(vals):
        d.pen(0, 1, 0)
        d.brush([G.rgb(68, 114, 196), G.rgb(237, 125, 49)][i % 2])
        x = 130 + i * 115
        G.Rectangle(hdc, x, 640 - v, x + 80, 640)
        d.text(x + 40, 650, f"Q{i + 1}")
    d.font("Arial", -30, 700)
    d.text(520, 20, "Sales by quarter")
    G.SetTextAlign(hdc, 0)


def c_rop2(d):
    std_map(d)
    hdc = d.hdc
    d.pen(0, 1, 0)
    d.brush(G.rgb(255, 200, 0))
    G.Rectangle(hdc, 60, 60, 940, 690)
    for i, mode in enumerate([6, 7, 9, 13]):  # R2_NOT, R2_XORPEN, R2_MASKPEN, R2_COPYPEN
        G.SetROP2(hdc, mode)
        d.pen(0, 30, G.rgb(0, 128, 255))
        G.MoveToEx(hdc, 120 + i * 200, 100, None)
        G.LineTo(hdc, 220 + i * 200, 650)
    G.SetROP2(hdc, 13)


def c_pixels(d):
    std_map(d)
    hdc = d.hdc
    for i in range(200):
        G.SetPixelV(hdc, RNG.randrange(1000), RNG.randrange(750), color())
    d.pen(0, 1, G.rgb(0, 100, 0))
    for i in range(0, 1000, 50):
        G.MoveToEx(hdc, i, 0, None)
        G.LineTo(hdc, i, 750)
    for j in range(0, 750, 50):
        G.MoveToEx(hdc, 0, j, None)
        G.LineTo(hdc, 1000, j)


def c_miter(d):
    std_map(d)
    hdc = d.hdc
    G.SetMiterLimit(hdc, 2.0, None)
    d.xpen(0x10000 | 0x2000, 20, color())
    G.Polyline(hdc, G.points([(60, 300), (200, 60), (340, 300)]), 3)
    G.SetMiterLimit(hdc, 10.0, None)
    d.xpen(0x10000 | 0x2000, 20, color())
    G.Polyline(hdc, G.points([(420, 300), (560, 60), (700, 300)]), 3)
    d.xpen(0x10000 | 0x2000 | 0x200, 20, color())
    G.Polyline(hdc, G.points([(760, 300), (900, 200), (780, 120)]), 3)
    d.xpen(0x10000 | 1, 8, color())  # geometric dashed
    G.Ellipse(hdc, 100, 400, 900, 700)


def make_random(seed):
    def c(d):
        r = random.Random(seed)
        std_map(d)
        hdc = d.hdc
        for _ in range(40):
            k = r.randrange(7)
            d.pen(r.choice([0, 0, 1, 2]), r.choice([1, 2, 3]), G.rgb(r.randrange(256), r.randrange(256), r.randrange(256)))
            d.brush(G.rgb(r.randrange(256), r.randrange(256), r.randrange(256)))
            x, y = r.randrange(900), r.randrange(650)
            w, h = r.randrange(30, 300), r.randrange(30, 300)
            if k == 0:
                G.Rectangle(hdc, x, y, x + w, y + h)
            elif k == 1:
                G.Ellipse(hdc, x, y, x + w, y + h)
            elif k == 2:
                G.Polygon(hdc, G.points([(r.randrange(1000), r.randrange(750)) for _ in range(5)]), 5)
            elif k == 3:
                G.Pie(hdc, x, y, x + w, y + h, r.randrange(1000), r.randrange(750), r.randrange(1000), r.randrange(750))
            elif k == 4:
                G.MoveToEx(hdc, x, y, None)
                G.LineTo(hdc, r.randrange(1000), r.randrange(750))
            elif k == 5:
                d.font(r.choice(["Arial", "Times New Roman", "Courier New"]), -r.randrange(16, 48))
                G.SetBkMode(hdc, 1)
                G.SetTextColor(hdc, G.rgb(r.randrange(200), r.randrange(200), r.randrange(200)))
                words = LATIN.split()
                d.text(x, y, " ".join(r.choice(words) for _ in range(3)))
            else:
                G.RoundRect(hdc, x, y, x + w, y + h, 30, 30)
    return c


EMF_CASES = [("shapes", c_shapes), ("pens", c_pens), ("hatch", c_hatch), ("pattern", c_pattern), ("polys", c_polys),
             ("beziers", c_beziers), ("arcs", c_arcs), ("paths", c_paths), ("text_latin", c_text_latin),
             ("text_rotated", c_text_rotated), ("text_opaque", c_text_opaque), ("text_arabic", c_text_arabic),
             ("text_chinese", c_text_chinese), ("text_mixed", c_text_mixed), ("bitmaps", c_bitmaps),
             ("bitblt", c_bitblt), ("clip_rects", c_clip_rects), ("clip_regions", c_clip_regions),
             ("clip_path", c_clip_path), ("regions", c_regions), ("world", c_world), ("mapmodes", c_mapmodes),
             ("isotropic", c_isotropic), ("savedc", c_savedc), ("chart", c_chart), ("rop2", c_rop2),
             ("pixels", c_pixels), ("miter", c_miter), ("random1", make_random(1)), ("random2", make_random(2))]
EMF_FRAMES = {"random1": (0, 0, 8000, 16000), "random2": (0, 0, 24000, 9000), "pixels": (0, 0, 4000, 3000)}
WMF_CASES = [("shapes", c_shapes), ("pens", c_pens), ("hatch", c_hatch), ("pattern", c_pattern), ("polys", c_polys),
             ("arcs", c_arcs), ("text_latin", c_text_latin), ("text_rotated", c_text_rotated),
             ("text_arabic", c_text_arabic), ("text_chinese", c_text_chinese), ("bitmaps", c_bitmaps),
             ("clip_rects", c_clip_rects), ("regions", c_regions), ("chart", c_chart), ("random3", make_random(3))]
WMF_RAW = {"random3"}  # no placeable header


def make_emf(out: Path, name: str, fn) -> None:
    path = out / f"emf_{name}.emf"
    frame = EMF_FRAMES.get(name, FRAME)
    rc = G.RECT(*frame)
    hdc = G.CreateEnhMetaFileW(None, str(path), rc, f"bookport test\0{name}\0\0")
    d = DC(hdc, False)
    frame_save = globals()["FRAME"]
    globals()["FRAME"] = frame
    try:
        fn(d)
    finally:
        globals()["FRAME"] = frame_save
    h = G.CloseEnhMetaFile(hdc)
    G.DeleteEnhMetaFile(h)
    for o in d.objs:
        G.DeleteObject(o)
    MANIFEST.append({"file": path.name, "kind": "emf", "made": "GDI", "case": name, "words": d.words})


def make_wmf(out: Path, name: str, fn) -> None:
    tmp = out / f"_tmp_{name}.wmf"
    hdc = G.CreateMetaFileW(str(tmp))
    d = DC(hdc, True)
    fn(d)
    h = G.CloseMetaFile(hdc)
    G.DeleteMetaFile(h)
    for o in d.objs:
        G.DeleteObject(o)
    body = tmp.read_bytes()
    tmp.unlink()
    path = out / f"wmf_{name}.wmf"
    if name in WMF_RAW:
        path.write_bytes(body)
    else:
        inch = 1440 // 2  # 1000 logical units over ~139 mm
        head = struct.pack("<IHhhhhHI", 0x9AC6CDD7, 0, 0, 0, LW, LH, inch, 0)
        chk = 0
        for k in range(10):
            chk ^= struct.unpack("<H", head[2 * k:2 * k + 2])[0]
        path.write_bytes(head + struct.pack("<H", chk) + body)
    MANIFEST.append({"file": path.name, "kind": "wmf", "made": "GDI", "case": name, "words": d.words})


# ---- EMF+ through GDI+

def gp_make(out: Path, name: str, fn, kind: int) -> None:
    import ctypes
    G.gdiplus()
    path = out / f"emfplus_{name}.emf"
    ref = G.GetDC(None)
    frame = G.GpRectF(0, 0, 800, 600)
    mf = G.out_handle()
    G.ok(G.GdipRecordMetafileFileName(str(path), ref, kind, ctypes.byref(frame), 2, f"bookport {name}", ctypes.byref(mf)),
         "GdipRecordMetafileFileName")
    g = G.out_handle()
    G.ok(G.GdipGetImageGraphicsContext(mf, ctypes.byref(g)))
    G.GdipSetPageUnit(g, 2)
    words: list[str] = []
    fn(g, words)
    G.GdipDeleteGraphics(g)
    G.GdipDisposeImage(mf)
    G.ReleaseDC(None, ref)
    MANIFEST.append({"file": path.name, "kind": "emf", "made": "GDI+ " + ("dual" if kind == 5 else "EMF+ only"),
                     "case": name, "words": words})


def _h():
    return G.out_handle()


def _solid(c):
    import ctypes
    b = _h()
    G.GdipCreateSolidFill(c, ctypes.byref(b))
    return b


def _pen(c, w=1.0):
    import ctypes
    p = _h()
    G.GdipCreatePen1(c, w, 2, ctypes.byref(p))
    return p


def _gcol(a=255):
    return G.argb(a, RNG.randrange(256), RNG.randrange(256), RNG.randrange(256))


def p_shapes(g, words):
    G.GdipSetSmoothingMode(g, 4)
    for i in range(9):
        b = _solid(_gcol())
        p = _pen(_gcol(), RNG.choice([1.0, 3.0, 6.0]))
        x, y = 30 + (i % 3) * 260, 30 + (i // 3) * 190
        if i % 2:
            G.GdipFillEllipse(g, b, x, y, 220, 160)
            G.GdipDrawEllipse(g, p, x, y, 220, 160)
        else:
            G.GdipFillRectangle(g, b, x, y, 220, 160)
            G.GdipDrawRectangle(g, p, x, y, 220, 160)
        G.GdipDeleteBrush(b)
        G.GdipDeletePen(p)


def p_lines(g, words):
    for i in range(5):
        p = _pen(_gcol(), 2.0 + 3 * i)
        G.GdipSetPenDashStyle(p, i)
        G.GdipSetPenStartCap(p, [0, 1, 2, 0x12, 0x11][i])
        G.GdipSetPenEndCap(p, [0, 2, 1, 0x14, 0x13][i])
        G.GdipDrawLine(g, p, 60, 60 + 100 * i, 500, 60 + 100 * i)
        G.GdipDeletePen(p)
    for j in range(3):
        p = _pen(_gcol(), 18.0)
        G.GdipSetPenLineJoin(p, j)
        pts = G.fpoints([(560 + j * 80, 520), (600 + j * 80, 120), (640 + j * 80, 520)])
        G.GdipDrawLines(g, p, pts, 3)
        G.GdipDeletePen(p)


def p_paths(g, words):
    import ctypes
    G.GdipSetSmoothingMode(g, 4)
    path = _h()
    G.GdipCreatePath(0, ctypes.byref(path))  # alternate
    G.GdipAddPathEllipse(path, 50, 50, 300, 300)
    G.GdipAddPathRectangle(path, 150, 150, 300, 200)
    G.GdipStartPathFigure(path)
    G.GdipAddPathBezier(path, 450, 400, 550, 100, 700, 600, 760, 300)
    G.GdipAddPathLine(path, 760, 300, 760, 560)
    G.GdipClosePathFigure(path)
    b = _solid(_gcol())
    G.GdipFillPath(g, b, path)
    p = _pen(G.argb(255, 0, 0, 0), 3.0)
    G.GdipDrawPath(g, p, path)
    G.GdipDrawBeziers(g, p, G.fpoints([(40, 560), (200, 400), (300, 600), (400, 520)]), 4)
    G.GdipDrawCurve(g, p, G.fpoints([(420, 60), (520, 160), (620, 40), (760, 120)]), 4)
    G.GdipFillClosedCurve(g, b, G.fpoints([(500, 300), (560, 220), (640, 320), (560, 380)]), 4)
    G.GdipDeleteBrush(b)
    G.GdipDeletePen(p)
    G.GdipDeletePath(path)


def p_brushes(g, words):
    import ctypes
    for i in range(4):
        h = _h()
        G.GdipCreateHatchBrush([0, 1, 4, 5][i], _gcol(), G.argb(255, 255, 255, 220), ctypes.byref(h))
        G.GdipFillRectangle(g, h, 30 + i * 190, 30, 170, 220)
        G.GdipDeleteBrush(h)
    lb = _h()
    G.GdipCreateLineBrush(G.fpoints([(30, 300)]), G.fpoints([(400, 560)]), G.argb(255, 255, 0, 0),
                          G.argb(255, 0, 0, 255), 0, ctypes.byref(lb))
    G.GdipFillRectangle(g, lb, 30, 300, 370, 260)
    G.GdipDeleteBrush(lb)
    raw = bytearray()
    for y in range(16):
        for x in range(16):
            raw += bytes((0, 200, 0) if (x // 4 + y // 4) % 2 else (40, 40, 200))
    bmp = _h()
    buf = bytes(raw)  # kept alive: the bitmap draws from it
    G.GdipCreateBitmapFromScan0(16, 16, 48, 0x21808, buf, ctypes.byref(bmp))
    tb = _h()
    G.GdipCreateTexture(bmp, 0, ctypes.byref(tb))
    G.GdipFillEllipse(g, tb, 440, 300, 330, 260)
    G.GdipDeleteBrush(tb)
    G.GdipDisposeImage(bmp)


def _gtext(g, words, s, face, size, x, y, w, h, color, style=0, align=0):
    import ctypes
    fam = _h()
    if G.GdipCreateFontFamilyFromName(face, None, ctypes.byref(fam)) != 0:
        return
    font = _h()
    G.GdipCreateFont(fam, size, style, 2, ctypes.byref(font))
    fmt = _h()
    G.GdipCreateStringFormat(0, 0, ctypes.byref(fmt))
    G.GdipSetStringFormatAlign(fmt, align)
    b = _solid(color)
    rc = G.GpRectF(x, y, w, h)
    G.GdipDrawString(g, s, len(s), font, ctypes.byref(rc), fmt, b)
    words.append(s)
    G.GdipDeleteBrush(b)
    G.GdipDeleteStringFormat(fmt)
    G.GdipDeleteFont(font)
    G.GdipDeleteFontFamily(fam)


def p_text(g, words):
    G.GdipSetTextRenderingHint(g, 4)
    _gtext(g, words, LATIN, "Arial", 30, 30, 30, 740, 90, G.argb(255, 0, 0, 0))
    _gtext(g, words, "Bold italic Times", "Times New Roman", 40, 30, 140, 740, 70, G.argb(255, 160, 0, 0), style=3)
    _gtext(g, words, ARABIC, "Arial", 40, 30, 230, 740, 70, G.argb(255, 0, 100, 0), align=2)
    _gtext(g, words, CHINESE + CHINESE2, "Microsoft YaHei", 40, 30, 320, 740, 70, G.argb(255, 0, 0, 160), align=1)
    _gtext(g, words, "Centered words wrap inside the box when the line is long", "Verdana", 26, 200, 420, 400, 160,
           G.argb(255, 60, 60, 60), align=1)


def p_transforms(g, words):
    import ctypes
    G.GdipSetSmoothingMode(g, 4)
    st = ctypes.c_uint()
    for k in range(6):
        G.GdipSaveGraphics(g, ctypes.byref(st))
        G.GdipTranslateWorldTransform(g, 220, 300, 0)
        G.GdipRotateWorldTransform(g, 30.0 * k, 0)
        b = _solid(_gcol(200))
        G.GdipFillRectangle(g, b, 0, -20, 180, 40)
        G.GdipDeleteBrush(b)
        G.GdipRestoreGraphics(g, st)
    G.GdipSetClipRect(g, 450, 80, 300, 200, 0)
    b = _solid(_gcol())
    G.GdipFillEllipse(g, b, 400, 40, 400, 300)
    G.GdipDeleteBrush(b)
    path = _h()
    G.GdipCreatePath(0, ctypes.byref(path))
    G.GdipAddPathEllipse(path, 450, 330, 300, 240)
    G.GdipSetClipPath(g, path, 0)
    p = _pen(_gcol(), 8.0)
    for i in range(0, 900, 30):
        G.GdipDrawLine(g, p, i, 300, i - 300, 600)
    G.GdipDeletePen(p)
    G.GdipResetClip(g)
    G.GdipDeletePath(path)
    G.GdipScaleWorldTransform(g, 2.0, 0.5, 0)
    _gtext(g, words, "Scaled text", "Arial", 30, 20, 1000, 300, 60, G.argb(255, 0, 0, 0))


def p_images(g, words):
    import ctypes
    raw = bytearray()
    w, h = 64, 48
    for y in range(h):
        for x in range(w):
            raw += bytes((x * 4 % 256, y * 5 % 256, 128))
    bmp = _h()
    buf = bytes(raw)  # kept alive: the bitmap draws from it
    G.GdipCreateBitmapFromScan0(w, h, w * 3, 0x21808, buf, ctypes.byref(bmp))
    G.GdipDrawImageRect(g, bmp, 40, 40, 320, 240)
    G.GdipDrawImageRect(g, bmp, 420, 60, 160, 400)
    G.GdipRotateWorldTransform(g, 15.0, 0)
    G.GdipDrawImageRect(g, bmp, 200, 320, 300, 200)
    G.GdipDisposeImage(bmp)


def p_chart(g, words):
    G.GdipSetSmoothingMode(g, 4)
    p = _pen(G.argb(255, 0, 0, 0), 2.0)
    G.GdipDrawLine(g, p, 80, 60, 80, 520)
    G.GdipDrawLine(g, p, 80, 520, 760, 520)
    vals = [RNG.randint(60, 420) for _ in range(6)]
    for i, v in enumerate(vals):
        b = _solid([G.argb(255, 68, 114, 196), G.argb(255, 237, 125, 49)][i % 2])
        G.GdipFillRectangle(g, b, 110 + i * 110, 520 - v, 70, v)
        G.GdipDeleteBrush(b)
        _gtext(g, words, f"Item {i + 1}", "Arial", 16, 95 + i * 110, 530, 100, 30, G.argb(255, 0, 0, 0), align=1)
    line = [(145 + i * 110, 520 - v * 0.8) for i, v in enumerate(vals)]
    p2 = _pen(G.argb(255, 0, 150, 0), 4.0)
    G.GdipDrawLines(g, p2, G.fpoints(line), len(line))
    _gtext(g, words, "Monthly totals", "Arial", 28, 80, 10, 680, 40, G.argb(255, 0, 0, 0), style=1, align=1)
    G.GdipDeletePen(p)
    G.GdipDeletePen(p2)


def p_pies(g, words):
    import ctypes
    G.GdipSetSmoothingMode(g, 4)
    start = 0.0
    for v in [30, 70, 110, 150]:
        b = _solid(_gcol())
        G.GdipFillPie(g, b, 40, 40, 360, 360, start, float(v))
        G.GdipDeleteBrush(b)
        start += v
    p = _pen(_gcol(), 6.0)
    G.GdipDrawArc(g, p, 440, 40, 320, 320, 200.0, 250.0)
    G.GdipDrawPie(g, p, 440, 380, 300, 200, 0.0, 120.0)
    G.GdipDeletePen(p)
    rf = G.GpRectF(60, 440, 320, 140)
    rgn = _h()
    G.GdipCreateRegionRect(ctypes.byref(rf), ctypes.byref(rgn))
    path = _h()
    G.GdipCreatePath(0, ctypes.byref(path))
    G.GdipAddPathEllipse(path, 150, 400, 200, 200)
    G.GdipCombineRegionPath(rgn, path, 3)  # xor
    b = _solid(_gcol())
    G.GdipFillRegion(g, b, rgn)
    G.GdipDeleteBrush(b)
    G.GdipDeletePath(path)
    G.GdipDeleteRegion(rgn)


def p_alpha(g, words):
    G.GdipSetSmoothingMode(g, 4)
    G.GdipGraphicsClear(g, G.argb(255, 250, 250, 235))
    for i, c in enumerate([G.argb(128, 255, 0, 0), G.argb(128, 0, 160, 0), G.argb(128, 0, 0, 255)]):
        b = _solid(c)
        G.GdipFillEllipse(g, b, 150 + (i % 2) * 200, 80 + (i // 2) * 180 + (i == 1) * 0, 320, 320)
        G.GdipDeleteBrush(b)
    _gtext(g, words, "See-through", "Georgia", 40, 200, 500, 400, 60, G.argb(160, 0, 0, 0), align=1)


PLUS_CASES = [("shapes", p_shapes, 5), ("lines", p_lines, 5), ("paths", p_paths, 4), ("brushes", p_brushes, 5),
              ("text", p_text, 5), ("transforms", p_transforms, 5), ("images", p_images, 5), ("chart", p_chart, 4),
              ("pies", p_pies, 5), ("alpha", p_alpha, 5)]


# ---- LibreOffice exports of SVG drawings

def svg_drawing(seed: int) -> tuple[str, list[str]]:
    r = random.Random(seed)
    parts = []
    words = []
    for _ in range(14):
        c = f"#{r.randrange(0x1000000):06x}"
        k = r.randrange(4)
        x, y = r.randrange(500), r.randrange(350)
        if k == 0:
            parts.append(f'<rect x="{x}" y="{y}" width="{r.randrange(40, 200)}" height="{r.randrange(40, 150)}" '
                         f'fill="{c}" stroke="#000" stroke-width="2"/>')
        elif k == 1:
            parts.append(f'<ellipse cx="{x}" cy="{y}" rx="{r.randrange(20, 120)}" ry="{r.randrange(20, 90)}" fill="{c}"/>')
        elif k == 2:
            parts.append(f'<path d="M{x},{y} C{x + 80},{y - 90} {x + 160},{y + 90} {x + 240},{y}" fill="none" '
                         f'stroke="{c}" stroke-width="5"/>')
        else:
            pts = " ".join(f"{r.randrange(600)},{r.randrange(400)}" for _ in range(4))
            parts.append(f'<polygon points="{pts}" fill="{c}" fill-opacity="1" stroke="#333"/>')
    for i in range(3):
        s = " ".join(r.choice(LATIN.split()) for _ in range(4))
        words.append(s)
        parts.append(f'<text x="{20 + i * 30}" y="{60 + i * 120}" font-family="Arial" font-size="{22 + 4 * i}" '
                     f'fill="#202020">{s}</text>')
    svg = ('<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="600" height="400" '
           'viewBox="0 0 600 400">' + "".join(parts) + "</svg>\n")
    return svg, words


def lo_exports(out: Path, soffice: str, profile: Path) -> None:
    work = out / "_lo_src"
    work.mkdir(exist_ok=True)
    for i, ext in enumerate(["emf", "emf", "wmf", "wmf"]):
        svg, words = svg_drawing(100 + i)
        src = work / f"lo_drawing{i + 1}.svg"
        src.write_text(svg, encoding="utf-8")
        subprocess.run([soffice, "--headless", "--norestore", "--nolockcheck", "--nodefault",
                        f"-env:UserInstallation={profile.as_uri()}", "--convert-to", ext, "--outdir", str(work), str(src)],
                       capture_output=True, timeout=180, check=False)
        made = work / f"lo_drawing{i + 1}.{ext}"
        if made.is_file():
            dst = out / f"lo_drawing{i + 1}.{ext}"
            shutil.move(str(made), str(dst))
            MANIFEST.append({"file": dst.name, "kind": ext, "made": "LibreOffice export of an SVG drawing",
                             "case": f"lo{i + 1}", "words": words})
        else:
            print("LibreOffice made no", made.name)
    shutil.rmtree(work)


def word_corpus(out: Path) -> None:
    docx = ROOT / "work" / "office-corpus" / "word" / "002-un-a-hrc-58-10-en" / "doc.docx"
    with zipfile.ZipFile(docx) as z:
        data = z.read("word/media/image1.wmf")
    dst = out / "word_002_image1.wmf"
    dst.write_bytes(data)
    MANIFEST.append({"file": dst.name, "kind": "wmf", "made": "Word corpus (002-un-a-hrc-58-10-en, image1.wmf)",
                     "case": "word", "words": []})


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--lo", help="soffice.com, for the LibreOffice exports")
    ap.add_argument("--profile", help="LibreOffice profile folder (one that has started once)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, fn in EMF_CASES:
        make_emf(out, name, fn)
    for name, fn in WMF_CASES:
        make_wmf(out, name, fn)
    for name, fn, kind in PLUS_CASES:
        gp_make(out, name, fn, kind)
    if a.lo:
        lo_exports(out, a.lo, Path(a.profile))
    word_corpus(out)
    (out / "manifest.json").write_text(json.dumps(MANIFEST, indent=1, ensure_ascii=False), encoding="utf-8")
    print(len(MANIFEST), "files")


if __name__ == "__main__":
    main()
