"""Maths for the Markdown page: TeX read by bookport (bookport.mathml.from_tex, which gives MathML), drawn here
into a picture with a small box layout of our own: rows, scripts, fractions, roots, limits over and under big
operators, tables. draw() returns None when bookport can't read the TeX (the page then shows it as code)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen

FAMILY = "Cambria Math"
_BIG = frozenset("∑∏∐∫∬∭∮⋃⋂⨁⨂")
_SPACED = frozenset("=+−-<>≤≥≠≈≡×÷±→←⇒⇔∈∉"
                    "⊂⊆∪∩∧∨∝∼≅⋅∗")


class Box:
    __slots__ = ("asc", "desc", "draw", "w")

    def __init__(self, w: float, asc: float, desc: float, draw):
        self.w, self.asc, self.desc, self.draw = w, asc, desc, draw


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _font(size: float, italic: bool = False, bold: bool = False) -> QFont:
    f = QFont(FAMILY)
    f.setPixelSize(max(1, round(size)))
    f.setItalic(italic)
    f.setBold(bold)
    return f


def _text(s: str, size: float, italic: bool = False, bold: bool = False, pad: float = 0.0) -> Box:
    f = _font(size, italic, bold)
    fm = QFontMetricsF(f)
    w = fm.horizontalAdvance(s) + 2 * pad
    if italic:
        w += size * 0.08

    def draw(p: QPainter, x: float, y: float) -> None:
        p.setFont(f)
        p.drawText(QPointF(x + pad, y), s)
    return Box(w, fm.ascent() * 0.8, fm.descent() * 0.8, draw)


def _row(boxes: list[Box]) -> Box:
    w = sum(b.w for b in boxes)
    asc = max((b.asc for b in boxes), default=0)
    desc = max((b.desc for b in boxes), default=0)

    def draw(p, x, y):
        for b in boxes:
            b.draw(p, x, y)
            x += b.w
    return Box(w, asc, desc, draw)


def _shift(b: Box, dy: float) -> Box:
    return Box(b.w, b.asc - dy, b.desc + dy, lambda p, x, y: b.draw(p, x, y + dy))


def _scripts(base: Box, sub: Box | None, sup: Box | None, size: float) -> Box:
    up = max(size * 0.42, base.asc - size * 0.3) if sup else 0
    down = max(size * 0.22, base.desc) if sub else 0
    sw = max(sup.w if sup else 0, sub.w if sub else 0)
    asc = max(base.asc, (sup.asc + up) if sup else 0)
    desc = max(base.desc, (sub.desc + down) if sub else 0)

    def draw(p, x, y):
        base.draw(p, x, y)
        if sup:
            sup.draw(p, x + base.w + size * 0.06, y - up)
        if sub:
            sub.draw(p, x + base.w, y + down)
    return Box(base.w + sw + size * 0.1, asc, desc, draw)


def _stack(base: Box, under: Box | None, over: Box | None, size: float) -> Box:
    gap = size * 0.12
    w = max(base.w, under.w if under else 0, over.w if over else 0)
    asc = base.asc + ((over.asc + over.desc + gap) if over else 0)
    desc = base.desc + ((under.asc + under.desc + gap) if under else 0)

    def draw(p, x, y):
        base.draw(p, x + (w - base.w) / 2, y)
        if over:
            over.draw(p, x + (w - over.w) / 2, y - base.asc - gap - over.desc)
        if under:
            under.draw(p, x + (w - under.w) / 2, y + base.desc + gap + under.asc)
    return Box(w, asc, desc, draw)


def _frac(num: Box, den: Box, size: float, colour: QColor, thick: float = 1.0) -> Box:
    axis = size * 0.27
    gap = size * 0.15
    w = max(num.w, den.w) + size * 0.2
    asc = axis + gap + num.desc + num.asc
    desc = -axis + gap + den.asc + den.desc

    def draw(p, x, y):
        num.draw(p, x + (w - num.w) / 2, y - axis - gap - num.desc)
        den.draw(p, x + (w - den.w) / 2, y - axis + gap + den.asc)
        if thick:
            p.setPen(QPen(colour, max(0.8, size / 16 * thick)))
            p.drawLine(QPointF(x + size * 0.05, y - axis), QPointF(x + w - size * 0.05, y - axis))
    return Box(w, asc, max(desc, 0), draw)


def _sqrt(inner: Box, size: float, colour: QColor, index: Box | None = None) -> Box:
    gap = size * 0.12
    lead = size * 0.55
    pre = index.w * 0.7 if index else 0
    asc = inner.asc + gap * 2
    desc = inner.desc

    def draw(p, x, y):
        x0 = x + pre
        top = y - inner.asc - gap
        p.setPen(QPen(colour, max(0.8, size / 16)))
        p.drawPolyline([QPointF(x0, y - size * 0.3), QPointF(x0 + lead * 0.3, y - size * 0.38),
                        QPointF(x0 + lead * 0.6, y + desc), QPointF(x0 + lead, top),
                        QPointF(x0 + lead + inner.w + size * 0.08, top)])
        inner.draw(p, x0 + lead, y)
        if index:
            index.draw(p, x, y - size * 0.45)
    return Box(pre + lead + inner.w + size * 0.12, asc, desc, draw)


def _table(rows: list[list[Box]], size: float) -> Box:
    ncols = max((len(r) for r in rows), default=0)
    colw = [max((r[i].w for r in rows if i < len(r)), default=0) for i in range(ncols)]
    gap_x, gap_y = size * 0.8, size * 0.35
    heights = [(max((b.asc for b in r), default=0), max((b.desc for b in r), default=0)) for r in rows]
    total = sum(a + d for a, d in heights) + gap_y * max(0, len(rows) - 1)
    w = sum(colw) + gap_x * max(0, ncols - 1)
    axis = size * 0.27

    def draw(p, x, y):
        yy = y - axis - total / 2
        for r, (a, d) in zip(rows, heights):
            xx = x
            for i, b in enumerate(r):
                b.draw(p, xx + (colw[i] - b.w) / 2, yy + a)
                xx += colw[i] + gap_x
            yy += a + d + gap_y
    return Box(w, total / 2 + axis, total / 2 - axis, draw)


def layout(el, size: float, colour: QColor, display: bool) -> Box:
    tag = _local(el.tag)
    kids = [k for k in el if _local(k.tag) != "annotation" and _local(k.tag) != "annotation-xml"]
    small = size * 0.7

    def sub(k, s=None, d=False):
        return layout(k, s or size, colour, d)
    if tag in ("mi", "mn", "mo", "mtext", "ms"):
        s = "".join(el.itertext())
        variant = el.get("mathvariant", "")
        italic = tag == "mi" and len(s) == 1 and variant != "normal" and s.isalpha()
        bold = "bold" in variant
        if tag == "mo":
            if display and s in _BIG:
                return _text(s, size * 1.8)
            if s in _SPACED:
                return _text(s, size, pad=size * 0.2)
            if s in ",;":
                return _text(s, size, pad=0) if not el.get("separator") else _text(s + " ", size)
        if tag == "mtext" or (tag == "mi" and len(s) > 1):
            return _text(s, size, italic=False, bold=bold)
        return _text(s, size, italic=italic, bold=bold)
    if tag == "mspace":
        width = el.get("width", "0.25em")
        try:
            w = float(width.replace("em", "")) * size if width.endswith("em") else float(width.rstrip("px"))
        except ValueError:
            w = size * 0.25
        return Box(w, 0, 0, lambda p, x, y: None)
    if tag in ("msup", "msub", "msubsup") and kids:
        base = sub(kids[0], d=display)
        lo = sub(kids[1], small) if tag in ("msub", "msubsup") and len(kids) > 1 else None
        hi = sub(kids[-1], small) if tag in ("msup", "msubsup") and len(kids) > 1 else None
        if tag == "msup":
            lo = None
        big = _local(kids[0].tag) == "mo" and "".join(kids[0].itertext()) in _BIG
        if display and big and "".join(kids[0].itertext()) != "∫":
            return _stack(base, lo, hi, size)
        return _scripts(base, lo, hi, size)
    if tag in ("munder", "mover", "munderover") and kids:
        base = sub(kids[0], d=display)
        lo = sub(kids[1], small) if tag != "mover" and len(kids) > 1 else None
        hi = sub(kids[-1], small) if tag != "munder" and len(kids) > 1 else None
        if tag == "mover" and hi is not None and hi.w < base.w * 0.8 and not display:
            return _stack(base, None, hi, size * 0.6)
        return _stack(base, lo, hi, size)
    if tag == "mfrac" and len(kids) >= 2:
        s = size if display else size * 0.8
        thick = 0.0 if el.get("linethickness") in ("0", "0px", "0pt") else 1.0
        return _frac(sub(kids[0], s), sub(kids[1], s), size, colour, thick)
    if tag == "msqrt":
        return _sqrt(_row([sub(k, d=display) for k in kids]), size, colour)
    if tag == "mroot" and len(kids) >= 2:
        return _sqrt(sub(kids[0], d=display), size, colour, sub(kids[1], size * 0.55))
    if tag == "mtable":
        rows = [[_row([sub(c, d=display) for c in td]) for td in tr] for tr in kids]
        return _table(rows, size)
    if tag == "mphantom":
        b = _row([sub(k) for k in kids])
        return Box(b.w, b.asc, b.desc, lambda p, x, y: None)
    if tag == "semantics" and kids:
        return sub(kids[0], d=display)
    return _row([sub(k, d=display) for k in kids])


def draw(tex: str, display: bool, colour: QColor, size: float = 14.0, dpr: float = 1.0) -> QImage | None:
    """The formula as a picture (transparent background, `colour` ink), or None if bookport can't read it."""
    try:
        from bookport import mathml
        math = mathml.from_tex(tex, display)
    except Exception:  # noqa: BLE001 - TeX bookport can't read is shown as code
        return None
    if math is None:
        return None
    try:
        box = layout(math, size, colour, display)
    except Exception:  # noqa: BLE001
        return None
    pad = 2.0
    w = max(1.0, box.w + 2 * pad)
    h = max(1.0, box.asc + box.desc + 2 * pad)
    if w > 4000 or h > 2000:
        return None
    img = QImage(round(w * dpr), round(h * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.setPen(QPen(colour))
    box.draw(p, pad, pad + box.asc)
    p.end()
    img.setText("baseline", f"{pad + box.asc:.1f}")
    return img


__all__ = ["draw", "layout"]
