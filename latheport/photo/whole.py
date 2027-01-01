"""Changes to the whole picture, each layer and mask on its own so that all of them stay: turning and mirroring, another
size, another depth. Text and shapes are drawn anew from their settings, so they stay sharp."""

from __future__ import annotations

import json
import math

import numpy as np
from PySide6.QtGui import QTransform

from . import drawn
from .document import FULL, Picture, Selection, _find, canvas_type, note_of, to_type

TURNS = ("right", "left", "half", "across", "down")


def _planes(p: Picture):
    """(layer, whether its mask) of everything that holds pixels."""
    for n, _ in list(p.layers()):
        if n["kind"] == "pixels":
            yield n, False
        if n["mask"]:
            yield n, True


def _matrices(p: Picture, m: QTransform, notes: dict[int, dict]) -> None:
    """Draws text and shapes again, through `m` (from the picture as it was to what it is now)."""
    for number, note in notes.items():
        if what := drawn.kind_of(note):
            s = {**note[what], "matrix": drawn.numbers(drawn.matrix_of(note[what]) * m)}
            if what != "file":
                drawn.draw(p, number, what, s)
            else:  # its pixels went with all the others: the file may be gone, and reading it takes time
                n = p.layer(number)
                p.canvas.set(number, note=json.dumps({**note_of(n), what: s, "at": list(n["at"])}))
        if "vector" in note:
            drawn.draw_mask(p, number, {**note["vector"], "matrix": drawn.numbers(drawn.matrix_of(note["vector"]) * m)})


def _notes(p: Picture) -> dict[int, dict]:
    return {n["id"]: drawn.settled(n) for n, _ in p.layers() if {*drawn.KINDS, "vector"} & note_of(n).keys()}


def _anew(notes: dict[int, dict], number: int, mask: bool) -> bool:
    """Whether a layer's pixels, or its mask's, are drawn anew from settings."""
    note = notes.get(number, {})
    return "vector" in note if mask else bool({"text", "shape"} & note.keys())


def turn(p: Picture, how: str) -> None:
    """Turns by a quarter ("right", "left") or a half, or mirrors "across" or "down". Nothing is worked out anew: every
    pixel keeps its value. Part of a step."""
    c, (w, h), notes = p.canvas, p.size, _notes(p)

    def turned(x: np.ndarray) -> np.ndarray:
        return {"right": lambda: np.rot90(x, -1), "left": lambda: np.rot90(x, 1), "half": lambda: np.rot90(x, 2),
                "across": lambda: x[:, ::-1], "down": lambda: x[::-1]}[how]()

    def place(x: int, y: int, bw: int, bh: int) -> tuple[int, int]:
        return {"right": (h - y - bh, x), "left": (y, w - x - bw), "half": (w - x - bw, h - y - bh), "across": (w - x - bw, y),
                "down": (x, h - y - bh)}[how]
    had = [(n["id"], mask, box, np.ascontiguousarray(turned(np.asarray(c.get(n["id"], *box, mask=mask)))))
           for n, mask in _planes(p) if (box := c.bounds(n["id"], mask=mask)) is not None and not _anew(notes, n["id"], mask)]
    sel = p.selection
    if how in ("right", "left"):
        c.resize(h, w, 0, 0)
    for number, mask, box, x in had:
        c.clear(number, mask=mask)
        c.put(number, *place(*box), x, mask=mask)
    _matrices(p, {"right": QTransform(0, 1, -1, 0, h, 0), "left": QTransform(0, -1, 1, 0, 0, w), "half": QTransform(-1, 0, 0, -1, w, h),
                  "across": QTransform(-1, 0, 0, 1, w, 0), "down": QTransform(1, 0, 0, -1, 0, h)}[how], notes)
    p._choose(None if sel is None else Selection(*place(*sel.box), np.ascontiguousarray(turned(sel.mask))))


def size(p: Picture, width: int, height: int, how: str = "lanczos", progress=None) -> None:
    """Every layer at another size. Part of a step."""
    c, (w, h), notes = p.canvas, p.size, _notes(p)
    sx, sy = width / w, height / h
    planes = list(_planes(p))
    out = []
    for i, (n, mask) in enumerate(planes):
        if _anew(notes, n["id"], mask):
            continue
        got = _sized(c, n, mask, (w, h), (width, height), how, p.bits)
        if got is not None:
            out.append((n["id"], mask, *got))
        if progress:
            progress((i + 1) / len(planes))
    sel = p.selection
    c.resize(width, height, 0, 0)
    for number, mask, x, left, top in out:
        c.clear(number, mask=mask)
        c.put(number, left, top, x, mask=mask)
    _matrices(p, QTransform.fromScale(sx, sy), notes)
    if sel is not None:
        x = np.zeros((*sel.mask.shape, 4), np.float32)
        x[..., 3] = sel.mask
        y, left, top = _scaled(x, sel.x, sel.y, (w, h), (width, height), how)
        sel = Selection(left, top, np.ascontiguousarray(np.clip(y[..., 3], 0, 1))).tidy(width, height)
    p._choose(sel)


def _sized(c, n: dict, mask: bool, was: tuple[int, int], now: tuple[int, int], how: str, bits: int):
    box = c.bounds(n["id"], mask=mask)
    if box is None:
        return None
    x = np.asarray(c.get(n["id"], *box, mask=mask))
    if not mask:
        rows, cols = np.flatnonzero(x[..., 3].any(1)), np.flatnonzero(x[..., 3].any(0))
        if not len(rows):
            return None
        x = x[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
        return _scaled(np.ascontiguousarray(x), box[0] + int(cols[0]), box[1] + int(rows[0]), was, now, how)
    # a mask goes as the alpha of nothing: as how far it is from what it is outside its pixels
    f = x[..., 0].astype(np.float32) / FULL[bits]
    outside = n["mask_outside"]
    y = np.zeros((*f.shape, 4), np.float32)
    y[..., 3] = np.abs(f - outside) if outside in (0, 1) else f
    z, left, top = _scaled(y, box[0], box[1], was, now, how)
    z = z[..., 3]
    z = outside + (1 if outside == 0 else -1) * z if outside in (0, 1) else z
    return to_type(np.clip(z, 0, 1), bits)[..., None], left, top


def _scaled(x: np.ndarray, left: int, top: int, was: tuple[int, int], now: tuple[int, int], how: str):
    """(pixels, left, top) of a piece of the picture at the other size. Where it reaches the picture's edge its last row
    goes on, so that the edge doesn't turn soft."""
    from pixport import filters
    sx, sy = now[0] / was[0], now[1] / was[1]
    h, w = x.shape[:2]
    px, py = math.ceil(4 / min(sx, 1)) + 1, math.ceil(4 / min(sy, 1)) + 1
    sides = ((top <= 0, top + h >= was[1]), (left <= 0, left + w >= was[0]))
    for axis, (room, (first, last)) in enumerate(zip((py, px), sides)):
        shape = [(0, 0)] * 3
        shape[axis] = (room if first else 0, room if last else 0)
        x = np.pad(x, shape, "edge")
    x0, y0 = left - (px if sides[1][0] else 0), top - (py if sides[0][0] else 0)
    l2 = math.floor(left * sx) if sides[1][0] else math.floor(left * sx - 4)
    t2 = math.floor(top * sy) if sides[0][0] else math.floor(top * sy - 4)
    r2 = math.ceil((left + w) * sx - 1e-6) if sides[1][1] else math.ceil((left + w) * sx + 4)
    b2 = math.ceil((top + h) * sy - 1e-6) if sides[0][1] else math.ceil((top + h) * sy + 4)
    # from the middles of the piece's pixels to the middles of the new ones
    m = np.array([[sx, 0, (x0 + 0.5) * sx - l2 - 0.5], [0, sy, (y0 + 0.5) * sy - t2 - 0.5], [0, 0, 1]], np.float64)
    return filters.transform(np.ascontiguousarray(x), m, max(1, r2 - l2), max(1, b2 - t2), how), l2, t2


def convert(p: Picture, bits: int, progress=None) -> Picture:
    """The same picture at another depth, as a new one without steps. 32 bits hold linear light."""
    if bits == p.bits:
        return p
    from . import adjust
    w, h = p.size
    linear = bits == 32
    q = Picture(canvas_type()(w, h, bits), p.path, p.icc, p.dpi, linear, exif=p.exif)
    old, new = p.canvas, q.canvas

    def light(x: np.ndarray) -> np.ndarray:
        """Colours in the numbers of the new picture."""
        if p.linear == linear:
            return x
        from pixport.image import linear_to_srgb, srgb_to_linear
        return srgb_to_linear(x) if linear else linear_to_srgb(np.clip(x, 0, 1))

    def colours(v):
        return [float(c) for c in light(np.array(v, np.float32))]
    numbers: dict[int, int] = {}
    total = max(1, sum(1 for _ in p.layers()))

    def walk(nodes: list[dict], group: int | None) -> None:
        for n in nodes:
            note = {k: v for k, v in (drawn.settled(n)).items() if k != "psd"}
            for what, keys in (("text", ("colour",)), ("shape", ("fill", "line_colour"))):
                for k in keys:
                    if note.get(what, {}).get(k) is not None:
                        note[what][k] = colours(note[what][k])
            if what := drawn.kind_of(note):
                note["at"] = [0, 0]  # what it is moved by is in its matrix now; see below
            if "vector" in note:
                note["vector_at"] = [0, 0]
            for s in note.get("style", {}).values():
                if "colour" in s:
                    s["colour"] = colours(s["colour"])
            if n["kind"] in ("pixels", "group", "pass"):
                m = new.add(n["kind"], name=n["name"], group=group)
            elif n["kind"] == "fill":
                m = new.add("fill", (*colours(n["values"][:3]), n["values"][3]), name=n["name"], group=group)
            elif "adjust" in note:
                m = new.add(*adjust.engine(*note["adjust"]), name=n["name"], group=group)
            else:
                m = new.add(n["kind"], n["values"], name=n["name"], group=group)
            numbers[n["id"]] = m
            if n["kind"] == "pixels" and (box := old.bounds(n["id"])):
                x = np.asarray(old.get(n["id"], *box)).astype(np.float32) / FULL[p.bits]
                x[..., :3] = light(x[..., :3])
                new.put(m, box[0], box[1], to_type(x, bits))
            if n["mask"]:
                new.set_mask(m, n["mask_outside"])
                if box := old.bounds(n["id"], mask=True):
                    x = np.asarray(old.get(n["id"], *box, mask=True)).astype(np.float32) / FULL[p.bits]
                    new.put(m, box[0], box[1], to_type(x, bits), mask=True)
                new.set(m, masked=n["masked"])
            new.set(m, mode=n["mode"], opacity=n["opacity"], fill=n["fill"], shown=n["shown"], clipped=n["clipped"],
                    note="")
            here = new.layer(m) if hasattr(new, "layer") else _find(new.layers(), m)
            for key, at in (("at", "at"), ("vector_at", "mask_at")):
                if key in note:
                    note[key] = list(here[at])
            new.set(m, note=json.dumps(note) if note else "")
            if progress:
                progress(len(numbers) / total)
            if "layers" in n:
                walk(n["layers"], m)
    walk(old.layers(), None)
    drawn.relink(q, numbers)
    q._choose(p.selection)
    return q


def merged(p: Picture, numbers: list[int]) -> tuple[np.ndarray, int, int] | None:
    """Layers side by side mixed as they look together: (samples, left, top) of where there is something. None when
    nothing is to be seen."""
    boxes = []
    nodes = p.canvas.layers()
    todo = [_find(nodes, n) for n in numbers]
    while todo:
        n = todo.pop()
        if n["kind"] == "fill":
            boxes.append((0, 0, *p.size))
        elif n["kind"] == "pixels" and (b := p.canvas.bounds(n["id"])):
            boxes.append(b)
        todo += n.get("layers", [])
    if not boxes:
        return None
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    x = to_type(p.canvas.flat(x0, y0, x1 - x0, y1 - y0, 0, numbers), p.bits)
    return x, x0, y0
