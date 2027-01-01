"""M16 16b: GDI and GDI+ through ctypes (Windows only), for making metafiles and for drawing them the way Windows does.

Used by m16_metafiles.py (the test set) and m16_meta_measure.py (Windows' picture, the reference)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as W
import struct
from pathlib import Path

gdi = ctypes.WinDLL("gdi32", use_last_error=True)
user = ctypes.WinDLL("user32", use_last_error=True)
gp = ctypes.WinDLL("gdiplus", use_last_error=True)

H = ctypes.c_void_p


class RECT(ctypes.Structure):
    _fields_ = [("left", W.LONG), ("top", W.LONG), ("right", W.LONG), ("bottom", W.LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", W.LONG), ("y", W.LONG)]


class XFORM(ctypes.Structure):
    _fields_ = [(n, ctypes.c_float) for n in ("eM11", "eM12", "eM21", "eM22", "eDx", "eDy")]


class LOGBRUSH(ctypes.Structure):
    _fields_ = [("lbStyle", W.UINT), ("lbColor", W.DWORD), ("lbHatch", ctypes.c_size_t)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG), ("biPlanes", W.WORD),
                ("biBitCount", W.WORD), ("biCompression", W.DWORD), ("biSizeImage", W.DWORD),
                ("biXPelsPerMeter", W.LONG), ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD),
                ("biClrImportant", W.DWORD)]


class GpPointF(ctypes.Structure):
    _fields_ = [("X", ctypes.c_float), ("Y", ctypes.c_float)]


class GpRectF(ctypes.Structure):
    _fields_ = [("X", ctypes.c_float), ("Y", ctypes.c_float), ("Width", ctypes.c_float), ("Height", ctypes.c_float)]


class GdiplusStartupInput(ctypes.Structure):
    _fields_ = [("GdiplusVersion", ctypes.c_uint32), ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", W.BOOL), ("SuppressExternalCodecs", W.BOOL)]


def _fn(dll, name, restype, *args):
    f = getattr(dll, name)
    f.restype = restype
    f.argtypes = list(args)
    return f


I, U, F, P = ctypes.c_int, ctypes.c_uint, ctypes.c_float, ctypes.c_void_p
D = W.DWORD
LPW = ctypes.c_wchar_p
PP = ctypes.POINTER(POINT)

# ---- GDI
CreateEnhMetaFileW = _fn(gdi, "CreateEnhMetaFileW", H, H, LPW, ctypes.POINTER(RECT), LPW)
CloseEnhMetaFile = _fn(gdi, "CloseEnhMetaFile", H, H)
DeleteEnhMetaFile = _fn(gdi, "DeleteEnhMetaFile", W.BOOL, H)
GetEnhMetaFileW = _fn(gdi, "GetEnhMetaFileW", H, LPW)
SetEnhMetaFileBits = _fn(gdi, "SetEnhMetaFileBits", H, U, ctypes.c_char_p)
PlayEnhMetaFile = _fn(gdi, "PlayEnhMetaFile", W.BOOL, H, H, ctypes.POINTER(RECT))
CreateMetaFileW = _fn(gdi, "CreateMetaFileW", H, LPW)
CloseMetaFile = _fn(gdi, "CloseMetaFile", H, H)
DeleteMetaFile = _fn(gdi, "DeleteMetaFile", W.BOOL, H)
SetMetaFileBitsEx = _fn(gdi, "SetMetaFileBitsEx", H, U, ctypes.c_char_p)
PlayMetaFile = _fn(gdi, "PlayMetaFile", W.BOOL, H, H)
GetDeviceCaps = _fn(gdi, "GetDeviceCaps", I, H, I)
GetDC = _fn(user, "GetDC", H, H)
ReleaseDC = _fn(user, "ReleaseDC", I, H, H)

SetMapMode = _fn(gdi, "SetMapMode", I, H, I)
SetWindowExtEx = _fn(gdi, "SetWindowExtEx", W.BOOL, H, I, I, P)
SetWindowOrgEx = _fn(gdi, "SetWindowOrgEx", W.BOOL, H, I, I, P)
SetViewportExtEx = _fn(gdi, "SetViewportExtEx", W.BOOL, H, I, I, P)
SetViewportOrgEx = _fn(gdi, "SetViewportOrgEx", W.BOOL, H, I, I, P)
ScaleViewportExtEx = _fn(gdi, "ScaleViewportExtEx", W.BOOL, H, I, I, I, I, P)
OffsetWindowOrgEx = _fn(gdi, "OffsetWindowOrgEx", W.BOOL, H, I, I, P)
OffsetViewportOrgEx = _fn(gdi, "OffsetViewportOrgEx", W.BOOL, H, I, I, P)
SetGraphicsMode = _fn(gdi, "SetGraphicsMode", I, H, I)
SetWorldTransform = _fn(gdi, "SetWorldTransform", W.BOOL, H, ctypes.POINTER(XFORM))
ModifyWorldTransform = _fn(gdi, "ModifyWorldTransform", W.BOOL, H, ctypes.POINTER(XFORM), D)

CreatePen = _fn(gdi, "CreatePen", H, I, I, D)
ExtCreatePen = _fn(gdi, "ExtCreatePen", H, D, D, ctypes.POINTER(LOGBRUSH), D, ctypes.POINTER(D))
CreateSolidBrush = _fn(gdi, "CreateSolidBrush", H, D)
CreateHatchBrush = _fn(gdi, "CreateHatchBrush", H, I, D)
CreatePatternBrush = _fn(gdi, "CreatePatternBrush", H, H)
CreateDIBPatternBrushPt = _fn(gdi, "CreateDIBPatternBrushPt", H, ctypes.c_char_p, U)
CreateBitmap = _fn(gdi, "CreateBitmap", H, I, I, U, U, ctypes.c_char_p)
GetStockObject = _fn(gdi, "GetStockObject", H, I)
SelectObject = _fn(gdi, "SelectObject", H, H, H)
DeleteObject = _fn(gdi, "DeleteObject", W.BOOL, H)
CreateFontW = _fn(gdi, "CreateFontW", H, I, I, I, I, I, D, D, D, D, D, D, D, D, LPW)

BeginPath = _fn(gdi, "BeginPath", W.BOOL, H)
EndPath = _fn(gdi, "EndPath", W.BOOL, H)
FillPath = _fn(gdi, "FillPath", W.BOOL, H)
StrokePath = _fn(gdi, "StrokePath", W.BOOL, H)
StrokeAndFillPath = _fn(gdi, "StrokeAndFillPath", W.BOOL, H)
CloseFigure = _fn(gdi, "CloseFigure", W.BOOL, H)
SelectClipPath = _fn(gdi, "SelectClipPath", W.BOOL, H, I)
SetPolyFillMode = _fn(gdi, "SetPolyFillMode", I, H, I)
MoveToEx = _fn(gdi, "MoveToEx", W.BOOL, H, I, I, P)
LineTo = _fn(gdi, "LineTo", W.BOOL, H, I, I)
Polyline = _fn(gdi, "Polyline", W.BOOL, H, PP, I)
PolylineTo = _fn(gdi, "PolylineTo", W.BOOL, H, PP, D)
Polygon = _fn(gdi, "Polygon", W.BOOL, H, PP, I)
PolyPolygon = _fn(gdi, "PolyPolygon", W.BOOL, H, PP, ctypes.POINTER(I), I)
PolyPolyline = _fn(gdi, "PolyPolyline", W.BOOL, H, PP, ctypes.POINTER(D), D)
PolyBezier = _fn(gdi, "PolyBezier", W.BOOL, H, PP, D)
PolyBezierTo = _fn(gdi, "PolyBezierTo", W.BOOL, H, PP, D)
PolyDraw = _fn(gdi, "PolyDraw", W.BOOL, H, PP, ctypes.c_char_p, I)
Rectangle = _fn(gdi, "Rectangle", W.BOOL, H, I, I, I, I)
RoundRect = _fn(gdi, "RoundRect", W.BOOL, H, I, I, I, I, I, I)
Ellipse = _fn(gdi, "Ellipse", W.BOOL, H, I, I, I, I)
Arc = _fn(gdi, "Arc", W.BOOL, H, I, I, I, I, I, I, I, I)
ArcTo = _fn(gdi, "ArcTo", W.BOOL, H, I, I, I, I, I, I, I, I)
Chord = _fn(gdi, "Chord", W.BOOL, H, I, I, I, I, I, I, I, I)
Pie = _fn(gdi, "Pie", W.BOOL, H, I, I, I, I, I, I, I, I)
AngleArc = _fn(gdi, "AngleArc", W.BOOL, H, I, I, D, F, F)
SetArcDirection = _fn(gdi, "SetArcDirection", I, H, I)
SetMiterLimit = _fn(gdi, "SetMiterLimit", W.BOOL, H, F, P)
SetPixelV = _fn(gdi, "SetPixelV", W.BOOL, H, I, I, D)

SetTextAlign = _fn(gdi, "SetTextAlign", U, H, U)
SetTextColor = _fn(gdi, "SetTextColor", D, H, D)
SetBkColor = _fn(gdi, "SetBkColor", D, H, D)
SetBkMode = _fn(gdi, "SetBkMode", I, H, I)
SetROP2 = _fn(gdi, "SetROP2", I, H, I)
SetStretchBltMode = _fn(gdi, "SetStretchBltMode", I, H, I)
ExtTextOutW = _fn(gdi, "ExtTextOutW", W.BOOL, H, I, I, U, ctypes.POINTER(RECT), LPW, U, ctypes.POINTER(I))
ExtTextOutA = _fn(gdi, "ExtTextOutA", W.BOOL, H, I, I, U, ctypes.POINTER(RECT), ctypes.c_char_p, U, ctypes.POINTER(I))
TextOutW = _fn(gdi, "TextOutW", W.BOOL, H, I, I, LPW, I)

StretchDIBits = _fn(gdi, "StretchDIBits", I, H, I, I, I, I, I, I, I, I, ctypes.c_char_p, ctypes.c_char_p, U, D)
SetDIBitsToDevice = _fn(gdi, "SetDIBitsToDevice", I, H, I, I, D, D, I, I, U, U, ctypes.c_char_p, ctypes.c_char_p, U)
CreateCompatibleDC = _fn(gdi, "CreateCompatibleDC", H, H)
DeleteDC = _fn(gdi, "DeleteDC", W.BOOL, H)
CreateDIBSection = _fn(gdi, "CreateDIBSection", H, H, ctypes.c_char_p, U, ctypes.POINTER(ctypes.c_void_p), H, D)
BitBlt = _fn(gdi, "BitBlt", W.BOOL, H, I, I, I, I, H, I, I, D)
StretchBlt = _fn(gdi, "StretchBlt", W.BOOL, H, I, I, I, I, H, I, I, I, I, D)
PatBlt = _fn(gdi, "PatBlt", W.BOOL, H, I, I, I, I, D)
GdiFlush = _fn(gdi, "GdiFlush", W.BOOL)

IntersectClipRect = _fn(gdi, "IntersectClipRect", I, H, I, I, I, I)
ExcludeClipRect = _fn(gdi, "ExcludeClipRect", I, H, I, I, I, I)
CreateRectRgn = _fn(gdi, "CreateRectRgn", H, I, I, I, I)
CreateEllipticRgn = _fn(gdi, "CreateEllipticRgn", H, I, I, I, I)
CreateRoundRectRgn = _fn(gdi, "CreateRoundRectRgn", H, I, I, I, I, I, I)
CreatePolygonRgn = _fn(gdi, "CreatePolygonRgn", H, PP, I, I)
CombineRgn = _fn(gdi, "CombineRgn", I, H, H, H, I)
SelectClipRgn = _fn(gdi, "SelectClipRgn", I, H, H)
ExtSelectClipRgn = _fn(gdi, "ExtSelectClipRgn", I, H, H, I)
OffsetClipRgn = _fn(gdi, "OffsetClipRgn", I, H, I, I)
FillRgn = _fn(gdi, "FillRgn", W.BOOL, H, H, H)
FrameRgn = _fn(gdi, "FrameRgn", W.BOOL, H, H, H, I, I)
PaintRgn = _fn(gdi, "PaintRgn", W.BOOL, H, H)
InvertRgn = _fn(gdi, "InvertRgn", W.BOOL, H, H)
SaveDC = _fn(gdi, "SaveDC", I, H)
RestoreDC = _fn(gdi, "RestoreDC", W.BOOL, H, I)

# ---- GDI+
GdiplusStartup = _fn(gp, "GdiplusStartup", I, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(GdiplusStartupInput), P)
PF = ctypes.POINTER(GpPointF)
PH = ctypes.POINTER(ctypes.c_void_p)
GdipRecordMetafileFileName = _fn(gp, "GdipRecordMetafileFileName", I, LPW, H, I, ctypes.POINTER(GpRectF), I, LPW, PH)
GdipGetImageGraphicsContext = _fn(gp, "GdipGetImageGraphicsContext", I, H, PH)
GdipCreateMetafileFromFile = _fn(gp, "GdipCreateMetafileFromFile", I, LPW, PH)
GdipCreateFromHDC = _fn(gp, "GdipCreateFromHDC", I, H, PH)
GdipDrawImageRectI = _fn(gp, "GdipDrawImageRectI", I, H, H, I, I, I, I)
GdipDrawImageRect = _fn(gp, "GdipDrawImageRect", I, H, H, F, F, F, F)
GdipDeleteGraphics = _fn(gp, "GdipDeleteGraphics", I, H)
GdipDisposeImage = _fn(gp, "GdipDisposeImage", I, H)
GdipSetSmoothingMode = _fn(gp, "GdipSetSmoothingMode", I, H, I)
GdipSetTextRenderingHint = _fn(gp, "GdipSetTextRenderingHint", I, H, I)
GdipSetPageUnit = _fn(gp, "GdipSetPageUnit", I, H, I)
GdipSetPageScale = _fn(gp, "GdipSetPageScale", I, H, F)
GdipGraphicsClear = _fn(gp, "GdipGraphicsClear", I, H, D)
GdipCreateSolidFill = _fn(gp, "GdipCreateSolidFill", I, D, PH)
GdipCreateHatchBrush = _fn(gp, "GdipCreateHatchBrush", I, I, D, D, PH)
GdipCreateLineBrush = _fn(gp, "GdipCreateLineBrush", I, PF, PF, D, D, I, PH)
GdipCreateTexture = _fn(gp, "GdipCreateTexture", I, H, I, PH)
GdipDeleteBrush = _fn(gp, "GdipDeleteBrush", I, H)
GdipCreatePen1 = _fn(gp, "GdipCreatePen1", I, D, F, I, PH)
GdipSetPenDashStyle = _fn(gp, "GdipSetPenDashStyle", I, H, I)
GdipSetPenLineJoin = _fn(gp, "GdipSetPenLineJoin", I, H, I)
GdipSetPenStartCap = _fn(gp, "GdipSetPenStartCap", I, H, I)
GdipSetPenEndCap = _fn(gp, "GdipSetPenEndCap", I, H, I)
GdipDeletePen = _fn(gp, "GdipDeletePen", I, H)
GdipFillRectangle = _fn(gp, "GdipFillRectangle", I, H, H, F, F, F, F)
GdipDrawRectangle = _fn(gp, "GdipDrawRectangle", I, H, H, F, F, F, F)
GdipFillEllipse = _fn(gp, "GdipFillEllipse", I, H, H, F, F, F, F)
GdipDrawEllipse = _fn(gp, "GdipDrawEllipse", I, H, H, F, F, F, F)
GdipDrawLine = _fn(gp, "GdipDrawLine", I, H, H, F, F, F, F)
GdipDrawLines = _fn(gp, "GdipDrawLines", I, H, H, PF, I)
GdipFillPolygon = _fn(gp, "GdipFillPolygon", I, H, H, PF, I, I)
GdipDrawPolygon = _fn(gp, "GdipDrawPolygon", I, H, H, PF, I)
GdipDrawBeziers = _fn(gp, "GdipDrawBeziers", I, H, H, PF, I)
GdipDrawArc = _fn(gp, "GdipDrawArc", I, H, H, F, F, F, F, F, F)
GdipFillPie = _fn(gp, "GdipFillPie", I, H, H, F, F, F, F, F, F)
GdipDrawPie = _fn(gp, "GdipDrawPie", I, H, H, F, F, F, F, F, F)
GdipDrawCurve = _fn(gp, "GdipDrawCurve", I, H, H, PF, I)
GdipFillClosedCurve = _fn(gp, "GdipFillClosedCurve", I, H, H, PF, I)
GdipCreatePath = _fn(gp, "GdipCreatePath", I, I, PH)
GdipDeletePath = _fn(gp, "GdipDeletePath", I, H)
GdipAddPathEllipse = _fn(gp, "GdipAddPathEllipse", I, H, F, F, F, F)
GdipAddPathRectangle = _fn(gp, "GdipAddPathRectangle", I, H, F, F, F, F)
GdipAddPathBezier = _fn(gp, "GdipAddPathBezier", I, H, F, F, F, F, F, F, F, F)
GdipAddPathLine = _fn(gp, "GdipAddPathLine", I, H, F, F, F, F)
GdipAddPathArc = _fn(gp, "GdipAddPathArc", I, H, F, F, F, F, F, F)
GdipAddPathPolygon = _fn(gp, "GdipAddPathPolygon", I, H, PF, I)
GdipClosePathFigure = _fn(gp, "GdipClosePathFigure", I, H)
GdipStartPathFigure = _fn(gp, "GdipStartPathFigure", I, H)
GdipFillPath = _fn(gp, "GdipFillPath", I, H, H, H)
GdipDrawPath = _fn(gp, "GdipDrawPath", I, H, H, H)
GdipCreateRegionRect = _fn(gp, "GdipCreateRegionRect", I, ctypes.POINTER(GpRectF), PH)
GdipCombineRegionPath = _fn(gp, "GdipCombineRegionPath", I, H, H, I)
GdipFillRegion = _fn(gp, "GdipFillRegion", I, H, H, H)
GdipDeleteRegion = _fn(gp, "GdipDeleteRegion", I, H)
GdipTranslateWorldTransform = _fn(gp, "GdipTranslateWorldTransform", I, H, F, F, I)
GdipRotateWorldTransform = _fn(gp, "GdipRotateWorldTransform", I, H, F, I)
GdipScaleWorldTransform = _fn(gp, "GdipScaleWorldTransform", I, H, F, F, I)
GdipResetWorldTransform = _fn(gp, "GdipResetWorldTransform", I, H)
GdipSetClipRect = _fn(gp, "GdipSetClipRect", I, H, F, F, F, F, I)
GdipSetClipPath = _fn(gp, "GdipSetClipPath", I, H, H, I)
GdipResetClip = _fn(gp, "GdipResetClip", I, H)
GdipSaveGraphics = _fn(gp, "GdipSaveGraphics", I, H, ctypes.POINTER(ctypes.c_uint))
GdipRestoreGraphics = _fn(gp, "GdipRestoreGraphics", I, H, ctypes.c_uint)
GdipCreateFontFamilyFromName = _fn(gp, "GdipCreateFontFamilyFromName", I, LPW, H, PH)
GdipDeleteFontFamily = _fn(gp, "GdipDeleteFontFamily", I, H)
GdipCreateFont = _fn(gp, "GdipCreateFont", I, H, F, I, I, PH)
GdipDeleteFont = _fn(gp, "GdipDeleteFont", I, H)
GdipCreateStringFormat = _fn(gp, "GdipCreateStringFormat", I, I, W.LANGID, PH)
GdipSetStringFormatAlign = _fn(gp, "GdipSetStringFormatAlign", I, H, I)
GdipDeleteStringFormat = _fn(gp, "GdipDeleteStringFormat", I, H)
GdipDrawString = _fn(gp, "GdipDrawString", I, H, LPW, I, H, ctypes.POINTER(GpRectF), H, H)
GdipCreateBitmapFromScan0 = _fn(gp, "GdipCreateBitmapFromScan0", I, I, I, I, I, ctypes.c_char_p, PH)

_token = None


def gdiplus() -> None:
    global _token
    if _token is None:
        tok = ctypes.c_size_t()
        inp = GdiplusStartupInput(1, None, False, False)
        if GdiplusStartup(ctypes.byref(tok), ctypes.byref(inp), None) != 0:
            raise OSError("GdiplusStartup failed")
        _token = tok


def ok(status: int, what: str = "GDI+") -> None:
    if status != 0:
        raise OSError(f"{what} failed with status {status}")


def out_handle() -> ctypes.c_void_p:
    return ctypes.c_void_p()


def points(pts) -> ctypes.Array:
    arr = (POINT * len(pts))()
    for i, (x, y) in enumerate(pts):
        arr[i].x, arr[i].y = round(x), round(y)
    return arr


def fpoints(pts) -> ctypes.Array:
    arr = (GpPointF * len(pts))()
    for i, (x, y) in enumerate(pts):
        arr[i].X, arr[i].Y = x, y
    return arr


def rgb(r: int, g: int, b: int) -> int:
    return r | (g << 8) | (b << 16)


def argb(a: int, r: int, g: int, b: int) -> int:
    return (a << 24) | (r << 16) | (g << 8) | b


def bitmapinfo(w: int, h: int, bpp: int, palette: list[tuple[int, int, int]] | None = None) -> bytes:
    pal = b"".join(struct.pack("<BBBB", b, g, r, 0) for r, g, b in (palette or []))
    return struct.pack("<IiiHHIIiiII", 40, w, h, 1, bpp, 0, 0, 2835, 2835, len(palette or []), 0) + pal


def dib_rows(w: int, h: int, bpp: int, pixel) -> bytes:
    """Bottom-up DIB rows; pixel(x, y) -> (r, g, b) for 24/32 bit, an index for 1/4/8 bit; y counts from the top."""
    stride = ((w * bpp + 31) // 32) * 4
    out = bytearray()
    for y in range(h - 1, -1, -1):
        row = bytearray(stride)
        for x in range(w):
            v = pixel(x, y)
            if bpp == 24:
                row[3 * x:3 * x + 3] = bytes((v[2], v[1], v[0]))
            elif bpp == 32:
                row[4 * x:4 * x + 4] = bytes((v[2], v[1], v[0], 255))
            elif bpp == 8:
                row[x] = v
            elif bpp == 4:
                row[x // 2] |= (v & 15) << (4 if x % 2 == 0 else 0)
            elif bpp == 1 and v:
                row[x // 8] |= 0x80 >> (x % 8)
        out += row
    return bytes(out)


class Canvas:
    """A white 24-bit picture with a memory DC on it."""

    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.dc = CreateCompatibleDC(None)
        bits = ctypes.c_void_p()
        self.bmp = CreateDIBSection(self.dc, bitmapinfo(w, -h, 24), 0, ctypes.byref(bits), None, 0)
        if not self.bmp:
            raise OSError("CreateDIBSection failed")
        self.bits = bits
        self.old = SelectObject(self.dc, self.bmp)
        PatBlt(self.dc, 0, 0, w, h, 0x00FF0062)  # WHITENESS

    def image(self):
        from PIL import Image
        GdiFlush()
        stride = ((self.w * 24 + 31) // 32) * 4
        raw = ctypes.string_at(self.bits, stride * self.h)
        return Image.frombuffer("RGB", (self.w, self.h), raw, "raw", "BGR", stride, 1).copy()

    def close(self) -> None:
        SelectObject(self.dc, self.old)
        DeleteObject(self.bmp)
        DeleteDC(self.dc)


def emf_header(data: bytes) -> dict:
    bounds = struct.unpack("<4i", data[8:24])
    frame = struct.unpack("<4i", data[24:40])
    dev = struct.unpack("<2i", data[72:80])
    mm = struct.unpack("<2i", data[80:88])
    return {"bounds": bounds, "frame": frame, "device": dev, "mm": mm}


def has_emfplus(data: bytes) -> bool:
    off = 0
    n = 0
    while off + 8 <= len(data) and n < 50:
        typ, size = struct.unpack("<II", data[off:off + 8])
        if typ == 70 and data[off + 12:off + 16] == b"EMF+":
            return True
        if size < 8:
            break
        off += size
        n += 1
    return False


def reference(path, size: int = 640):
    """The metafile as Windows draws it: PlayEnhMetaFile (GDI+'s DrawImage for a file with EMF+ records, which GDI
    skips) or PlayMetaFile, into a white picture whose long side is ``size``, frame (EMF) or placeable box (WMF) to
    the whole picture."""
    data = Path(path).read_bytes()
    if data[40:44] != b" EMF":
        return _wmf_reference(data, size)
    hd = emf_header(data)
    l, t, r, b = hd["frame"]
    fw, fh = max(r - l, 1), max(b - t, 1)
    w, h = (size, max(1, round(size * fh / fw))) if fw >= fh else (max(1, round(size * fw / fh)), size)
    c = Canvas(w, h)
    try:
        if has_emfplus(data):
            gdiplus()
            img = out_handle()
            ok(GdipCreateMetafileFromFile(str(path), ctypes.byref(img)), "GdipCreateMetafileFromFile")
            g = out_handle()
            ok(GdipCreateFromHDC(c.dc, ctypes.byref(g)))
            ok(GdipDrawImageRectI(g, img, 0, 0, w, h), "GdipDrawImageRectI")
            GdipDeleteGraphics(g)
            GdipDisposeImage(img)
        else:
            hemf = SetEnhMetaFileBits(len(data), data)
            rc = RECT(0, 0, w, h)
            PlayEnhMetaFile(c.dc, hemf, ctypes.byref(rc))
            DeleteEnhMetaFile(hemf)
        return c.image()
    finally:
        c.close()


def wmf_box(data: bytes):
    """(left, top, right, bottom, inch) of a placeable WMF, else the window the records set (inch 0)."""
    if data[:4] == b"\xd7\xcd\xc6\x9a":
        l, t, r, b, inch = struct.unpack("<hhhhH", data[6:16])
        return l, t, r, b, inch
    org, ext = (0, 0), None
    off = 18
    while off + 6 <= len(data):
        size, fn = struct.unpack("<IH", data[off:off + 6])
        if size < 3:
            break
        if fn == 0x020B:
            y, x = struct.unpack("<hh", data[off + 6:off + 10])
            org = (x, y)
        elif fn == 0x020C:
            y, x = struct.unpack("<hh", data[off + 6:off + 10])
            ext = (x, y)
        off += 2 * size
    if ext is None:
        ext = (1000, 1000)
    return org[0], org[1], org[0] + ext[0], org[1] + ext[1], 0


def _wmf_reference(data: bytes, size: int):
    l, t, r, b, _inch = wmf_box(data)
    body = data[22:] if data[:4] == b"\xd7\xcd\xc6\x9a" else data
    fw, fh = max(abs(r - l), 1), max(abs(b - t), 1)
    w, h = (size, max(1, round(size * fh / fw))) if fw >= fh else (max(1, round(size * fw / fh)), size)
    c = Canvas(w, h)
    try:
        hmf = SetMetaFileBitsEx(len(body), body)
        SetMapMode(c.dc, 8)  # MM_ANISOTROPIC
        SetWindowOrgEx(c.dc, l, t, None)
        SetWindowExtEx(c.dc, r - l, b - t, None)
        SetViewportOrgEx(c.dc, 0, 0, None)
        SetViewportExtEx(c.dc, w, h, None)
        PlayMetaFile(c.dc, hmf)
        DeleteMetaFile(hmf)
        return c.image()
    finally:
        c.close()
