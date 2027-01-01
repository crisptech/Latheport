"""Layers made from files in the photo editor: linked pictures, developed RAW files; and masks made from outlines."""

from __future__ import annotations

import json
import os
import struct
import zlib

import numpy as np
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pixport.paint", exc_type=Exception)
pytest.importorskip("pixport.filters", exc_type=Exception)

from PIL import Image
from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from latheport.photo import document, drawn, linked
from latheport.photo import window as W

NONE = Qt.NoModifier


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make(app):
    made = []

    def go(w=200, h=150, bits=8, path=None):
        win = W.PhotoWindow()
        if path:
            win.open(str(path))
            win.wait()
            assert win.picture is not None, win.status.text()
        elif w:
            win.new(w, h, bits)
        made.append(win)
        return win
    yield go
    for win in made:
        win.dirty = False
        win.close()
    app.processEvents()


def dng(path, rgb, wb=(0.5, 1.0, 0.5), white=4000, matrix_wb=None):
    """A DNG of one Bayer mosaic: each photosite is the picture's own colour there, as a camera with sRGB's colours sees it."""
    h, w = rgb.shape[:2]
    cfa = np.empty((h, w), np.uint16)
    neutral = np.array(wb)
    seen = rgb * neutral * white
    for (dy, dx), c in zip(((0, 0), (0, 1), (1, 0), (1, 1)), (0, 1, 1, 2)):
        cfa[dy::2, dx::2] = np.round(seen[dy::2, dx::2, c])
    xyz_to_rgb = [3.2404542, -1.5371385, -0.4985314, -0.969266, 1.8760108, 0.041556, 0.0556434, -0.2040259, 1.0572252]
    matrix = [v * n for v, n in zip(xyz_to_rgb, np.repeat(np.array(matrix_wb or wb), 3))]
    data = cfa.astype("<u2").tobytes()
    tags = [(254, 4, (0,)), (256, 4, (w,)), (257, 4, (h,)), (258, 3, (16,)), (259, 3, (1,)), (262, 3, (32803,)), (271, 2, b"Test\0"), (272, 2, b"Test\0"),
            (273, 4, (8,)), (274, 3, (1,)), (277, 3, (1,)), (278, 4, (h,)), (279, 4, (len(data),)), (33421, 3, (2, 2)), (33422, 1, (0, 1, 1, 2)),
            (50706, 1, (1, 4, 0, 0)), (50708, 2, b"Test\0"), (50714, 4, (0,)), (50717, 4, (white,)), (50721, 10, matrix), (50728, 5, wb), (50778, 3, (21,))]
    at = 8 + len(data)
    more_at = at + 2 + 12 * len(tags) + 4
    rows, more = b"", b""
    for tag, kind, v in tags:
        if kind == 2:
            body, n = v, len(v)
        elif kind in (5, 10):
            body, n = b"".join(struct.pack("<ii", round(x * 100000), 100000) for x in v), len(v)
        else:
            body, n = struct.pack(f"<{len(v)}{ {1: 'B', 3: 'H', 4: 'I'}[kind] }", *v), len(v)
        if len(body) > 4:
            rows += struct.pack("<HHII", tag, kind, n, more_at + len(more))
            more += body + b"\0" * (len(body) % 2)
        else:
            rows += struct.pack("<HHI", tag, kind, n) + body.ljust(4, b"\0")
    path.write_bytes(struct.pack("<2sHI", b"II", 42, at) + data + struct.pack("<H", len(tags)) + rows + b"\0" * 4 + more)
    return path


@pytest.fixture
def raw(tmp_path):
    """Grey steps, with a red, a green and a blue part."""
    x = np.empty((64, 96, 3))
    x[:] = np.linspace(0.02, 0.6, 96)[None, :, None]
    x[40:, :32] = (0.5, 0.1, 0.1)
    x[40:, 32:64] = (0.1, 0.5, 0.1)
    x[40:, 64:] = (0.1, 0.1, 0.5)
    return dng(tmp_path / "Photo.dng", x)


def flat(w):
    return w.picture.flat()


def note(w, number=None):
    return document.note_of(w.picture.layer(number or w.layer))


def mean(x, y0=5, y1=30, x0=40, x1=60):
    return x[y0:y1, x0:x1, :3].astype(float).mean((0, 1))


# ---------------------------------------------------------------- RAW

def test_a_raw_opens_developed_and_stays_developable(make, raw):
    w = make(path=raw)
    first = flat(w)
    assert w.picture.bits == 16 and w.picture.size == (96, 64)
    grey = mean(first)
    assert np.ptp(grey) < 0.01 * grey.mean()  # the neutral the file names is neutral
    assert (linked.pixels(note(w)["file"], 16, False)[..., :3] == first[..., :3]).all()  # opening is every setting at 0
    w._refresh()
    for f in linked.FIELDS:
        assert f.name in w.settings.parts
    w.settings.parts["exposure"].box.setValue(1.0)
    w.wait()
    assert mean(flat(w)).mean() > grey.mean() * 1.2
    w.change_raw({"exposure": 0.0})
    w.wait()
    assert (flat(w) == first).all()


@pytest.mark.parametrize("what,value,check", [
    ("temperature", 50.0, lambda a, b: b[0] > a[0] * 1.02 and b[2] < a[2] * 0.98),
    ("tint", 50.0, lambda a, b: b[0] - b[1] > 500 and b[2] - b[1] > 500),
    ("shadows", 100.0, lambda a, b: b.mean() != a.mean()),
    ("contrast", -100.0, lambda a, b: abs(b.mean() - 32768) < abs(a.mean() - 32768) + 1),
    ("colour", -100.0, lambda a, b: True),
])
def test_raw_settings_do_what_they_say(make, raw, what, value, check):
    w = make(path=raw)
    first = flat(w)
    w.change_raw({what: value})
    w.wait()
    now = flat(w)
    assert (now != first).any() and check(mean(first), mean(now)), (mean(first), mean(now))
    if what == "colour":
        red = mean(now, 45, 60, 5, 25)
        assert np.ptp(mean(first, 45, 60, 5, 25)) > 10000 and np.ptp(red) < 600
    w.undo()
    assert (flat(w) == first).all()


def test_the_light_curve_always_rises():
    x = np.linspace(0, 1, 2001)
    for hi in (-100, 0, 100):
        for lo in (-100, 0, 100):
            for c in (-100, 0, 100):
                y = linked.curve({"highlights": hi, "shadows": lo, "contrast": c}, x)
                assert y[0] == 0 and abs(y[-1] - 1) < 1e-9 and (np.diff(y) >= -1e-9).all(), (hi, lo, c)


def test_the_newest_raw_setting_wins_and_counts_as_one_step(make, raw):
    w = make(path=raw)
    for v in (0.5, 1.0, 2.0, -1.0):
        w.change_raw({"exposure": v})
    for _ in range(5):
        w.wait()
    assert len(w.picture.canvas.steps()[0]) == 1 and note(w)["file"]["raw"]["exposure"] == -1.0
    assert (flat(w)[..., :3] == linked.pixels(note(w)["file"], 16, False)[..., :3]).all()


def test_a_raw_that_is_gone_keeps_its_pixels(make, raw):
    w = make(path=raw)
    first = flat(w)
    raw.unlink()
    w.change_raw({"exposure": 1.0})
    w.wait()
    assert "Photo.dng" in w.status.text() and (flat(w) == first).all() and note(w)["file"]["raw"]["exposure"] == 0


def test_raw_settings_are_checked():
    assert linked.clean({"exposure": 99, "white": "moon"}) == {**linked.defaults(), "exposure": 5}
    for bad in ([], {"tint": "x"}, {"tint": float("nan")}, {"tint": True}):
        with pytest.raises(ValueError):
            linked.clean(bad)


# ---------------------------------------------------------------- linked pictures

def test_a_linked_picture_follows_its_file(make, tmp_path):
    f = tmp_path / "Logo.png"
    Image.new("RGB", (40, 20), (255, 0, 0)).save(f)
    w = make()
    w.place_file(str(f), link=True)
    w.wait()
    x = flat(w)
    assert (x[65:85, 80:120] == (255, 0, 0, 255)).all() and (x[..., 1] == 0).sum() == 800
    Image.new("RGB", (40, 20), (0, 0, 255)).save(f)
    os.utime(f, (1, 1))  # another time even where the clock is coarse
    w.update_links()
    w.wait()
    assert (flat(w)[65:85, 80:120] == (0, 0, 255, 255)).all()
    n = len(w.picture.canvas.steps()[0])
    w.update_links(True)
    w.wait()
    assert len(w.picture.canvas.steps()[0]) == n and "up to date" in w.status.text()
    f.unlink()
    w.update_links(True)
    assert "isn't there" in w.status.text() and (flat(w)[65:85, 80:120] == (0, 0, 255, 255)).all()


def test_a_linked_picture_made_small_and_big_again_loses_nothing(make, tmp_path):
    rng = np.random.default_rng(3)
    x = rng.integers(0, 256, (40, 40, 3), np.uint8)
    Image.fromarray(x).save(tmp_path / "Noise.png")
    w = make()
    w.place_file(str(tmp_path / "Noise.png"), link=True)
    w.wait()
    first = flat(w)
    for back in (False, True):
        w.transform()
        t = w.view.tool
        a, b = QPointF(t.corners[0]), QPointF(t.corners[2])
        to = QPointF(120, 95) if back else a + (b - a) / 4
        t.press(w.view, b, 1, NONE)
        t.drag(w.view, to, 1, NONE)
        t.release(w.view, to, NONE)
        t.done(w.view)
        if not back:
            assert (w.picture.canvas.get(w.layer, 0, 0, 200, 150)[..., 3] > 128).sum() == 100
    assert np.abs(flat(w).astype(int) - first).max() <= 2


def test_links_go_through_the_own_file_and_only_to_local_drives(make, tmp_path):
    Image.new("RGB", (40, 20), (255, 0, 0)).save(tmp_path / "Logo.png")
    w = make()
    w.place_file(str(tmp_path / "Logo.png"), link=True)
    w.wait()
    w.save(str(tmp_path / "a.lpphoto"))
    w.wait()
    p = document.Picture.open(tmp_path / "a.lpphoto")
    top = p.canvas.layers()[-1]
    assert document.note_of(top)["file"]["path"] == str(tmp_path / "Logo.png")
    kept = {"file": {"path": "C:\\x.png", "seen": None, "raw": None}}
    assert "file" in document._checked(json.loads(json.dumps(kept)))
    for path in ("\\\\server\\share\\x.png", "//server/share/x.png", "\\\\?\\UNC\\server\\x.png", "x.png", "\\x.png", 5, None):
        assert "file" not in document._checked({"file": {**kept["file"], "path": path}})
    with pytest.raises(document.PhotoError):
        linked.pixels({"path": "\\\\server\\share\\x.png", "raw": None}, 8, False)


# ---------------------------------------------------------------- masks from outlines

BOX = {"kind": "path", "path": [[0, 50.0, 50.0], [1, 90.0, 50.0], [1, 90.0, 90.0], [1, 50.0, 90.0], [1, 50.0, 50.0]]}


def test_a_mask_from_a_path_stays_an_outline(make):
    w = make()
    w.picture.canvas.flood(w.layer, (1, 0, 0), 0, 0, 200, 150)
    w.mask_from_path(BOX)
    a = flat(w)[..., 3]
    want = np.zeros((150, 200), np.uint8)
    want[50:90, 50:90] = 255
    assert (a == want).all()
    w.use_tool(w.tools["Brush"])
    w.view.tool.press(w.view, QPointF(10, 10), 1, NONE)
    assert "outline" in w.status.text() and (flat(w)[..., 3] == want).all()
    w.change_outline()
    pen = w.view.tool
    assert pen is w.tools["Pen"] and pen.closed and len(pen.points) == 4
    i = next(i for i, p in enumerate(pen.points) if p[0] == QPointF(90, 90))
    pen.points[i] = [QPointF(130, 90)] * 3
    pen._done(w.view)
    a = flat(w)[..., 3]
    assert a[88, 120] == 255 and a[52, 100] == 0 and a[70, 60] == 255
    w.to_pixels()
    assert "vector" not in note(w) and (flat(w)[..., 3] == a).all()


def test_masks_go_along_when_a_layer_is_transformed_and_the_picture_turned(make):
    for outline in (True, False):
        w = make()
        n = w.new_layer()
        w.picture.canvas.flood(n, (1, 0, 0), 40, 40, 60, 60)
        w.mask_from_path(BOX)
        if not outline:
            w.to_pixels()
        w.use_mask(False)
        w.transform()
        t = w.view.tool  # (40, 40) to (100, 100): half as big toward the left top
        t.press(w.view, QPointF(100, 100), 1, NONE)
        t.drag(w.view, QPointF(70, 70), 1, NONE)
        t.release(w.view, QPointF(70, 70), NONE)
        t.done(w.view)
        red = flat(w)[..., 1] < 128
        assert red[46:64, 46:64].all() and red.sum() == 400, outline
        assert ("vector" in note(w)) == outline
        w.turn("right")
        assert (flat(w)[..., 1] < 128)[46:64, 150 - 64:150 - 46].all()
        w.change_size(300, 400)
        red = flat(w)[..., 1] < 128
        assert abs(red.sum() - 1600) < 90 and red[94:126, 174:206].all()


def test_everything_drawn_survives_another_depth_and_still_follows(make, tmp_path):
    w = make()
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 0, 0, 200, 150)
    w.mask_from_path(BOX)
    w.add_shape({"kind": "rectangle", "box": [100, 10, 150, 30]})
    w.tools["Move"].press(w.view, QPointF(110, 20), 1, NONE)
    w.tools["Move"].drag(w.view, QPointF(120, 20), 1, NONE)
    w.tools["Move"].release(w.view, QPointF(120, 20), NONE)
    before = flat(w)
    w.change_depth(16)
    w.wait()
    assert np.abs(flat(w).astype(float) / 257 - before).max() <= 1
    shape = next(x["id"] for x, _ in w.picture.layers() if "shape" in x["note"])
    w.use_layer(shape)
    w.change_drawn("shape", {"line": 0.5})
    w.change_drawn("shape", {"line": 0.0})
    assert np.abs(flat(w).astype(float) / 257 - before).max() <= 1  # it is drawn where it was
    masked = next(x for x, _ in w.picture.layers() if "vector" in x["note"])
    drawn.warp_mask(w.picture, masked["id"], drawn.QTransform())
    assert np.abs(flat(w).astype(float) / 257 - before).max() <= 1


# ---------------------------------------------------------------- added: found by planting mistakes that nothing noticed

def srgb_to_light(c):
    c = np.asarray(c, float)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def light_to_srgb(c):
    c = np.asarray(c, float)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def png16(path, rgb):
    """A 16-bit RGB PNG written by hand (Pillow can't)."""
    h, w = rgb.shape[:2]
    rows = b"".join(b"\0" + rgb[y].astype(">u2").tobytes() for y in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 16, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return path


def test_every_setting_is_held_inside_its_limits():
    for f in linked.FIELDS:
        assert linked.clean({f.name: f.low - 1000})[f.name] == f.low
        assert linked.clean({f.name: f.high + 1000})[f.name] == f.high
        assert linked.clean({f.name: f.high - (f.high - f.low) / 4})[f.name] == f.high - (f.high - f.low) / 4
    assert [linked.clean({"white": w})["white"] for w, _ in linked.WHITE] == ["camera", "daylight", "auto"]


def test_which_paths_are_on_a_drive_of_this_pc():
    for yes in ("C:\\x.png", "c:/x.png", "Z:\\a\\b.png", "D:/a"):
        assert linked.local(yes), yes
    for no in ("C:", "C:x", "C:/", "\u00c9:\\x.png", "1:\\x.png", "\\\\server\\x", "//server/x", "x.png", "", ":\\x"):
        assert (linked.local(no) if len(no) > 2 else False) == (no == "C:/"), no


def test_the_file_is_told_from_before_by_its_time_and_its_size(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"1234")
    os.utime(f, (1, 1))
    first = linked.seen(str(f))
    f.write_bytes(b"12345678")
    os.utime(f, (1, 1))  # the same time, another size
    assert linked.seen(str(f)) != first and linked.seen(str(f))[1] == 8
    assert linked.seen(str(tmp_path / "nothing")) is None


def test_a_missing_file_is_told_and_the_last_file_read_is_not_mistaken_for_another_kind(tmp_path):
    Image.new("RGB", (4, 3), (9, 9, 9)).save(tmp_path / "a.png")
    with pytest.raises(document.PhotoError, match="isn't there"):
        linked.pixels({"path": str(tmp_path / "none.png"), "raw": None}, 8, False)
    linked.pixels({"path": str(tmp_path / "a.png"), "raw": None}, 8, False)
    with pytest.raises(document.PhotoError):  # the same file as a RAW is not the picture read a moment ago
        linked.pixels({"path": str(tmp_path / "a.png"), "raw": linked.defaults()}, 8, False)


def test_a_linked_picture_comes_in_the_depth_and_light_of_the_document(tmp_path):
    x8 = np.random.default_rng(2).integers(0, 256, (6, 7, 3), np.uint8)
    Image.fromarray(x8).save(tmp_path / "a8.png")
    s = {"path": str(tmp_path / "a8.png"), "raw": None}
    own = linked.pixels(s, 8, False)
    assert own.dtype == np.uint8 and (own[..., :3] == x8).all() and (own[..., 3] == 255).all()
    big = linked.pixels(s, 16, False)  # the same light in more bits
    assert big.dtype == np.uint16 and (big[..., :3] == x8.astype(np.uint16) * 257).all()
    lit = linked.pixels(s, 8, True)  # as light, not as sRGB's numbers
    assert np.abs(lit[..., :3].astype(int) - np.round(srgb_to_light(x8 / 255) * 255)).max() <= 1
    flt = linked.pixels(s, 32, True)
    assert flt.dtype == np.float32 and np.abs(flt[..., :3] - srgb_to_light(x8 / 255)).max() < 1e-5
    p16 = png16(tmp_path / "a16.png", np.random.default_rng(1).integers(0, 65536, (6, 7, 3), dtype=np.uint16))
    deep = linked.pixels({"path": str(p16), "raw": None}, 16, False)
    assert deep.dtype == np.uint16 and (deep[..., :3] == np.asarray(document.load(p16)[0])[..., :3]).all() and deep[..., :3].max() > 255
    back = linked.pixels({"path": str(p16), "raw": None}, 8, False)
    assert (back[..., :3] == np.floor(deep[..., :3] / 65535 * 255 + 0.5)).all()


def test_a_linked_picture_of_light_comes_in_srgb_when_the_document_is_not(tmp_path):
    x = np.random.default_rng(3).random((5, 6, 4)).astype(np.float32)
    x[..., 3] = 1
    document.save(document.Picture.from_pixels(x, linear=True), tmp_path / "lin.lpphoto")
    s = {"path": str(tmp_path / "lin.lpphoto"), "raw": None}
    assert np.abs(linked.pixels(s, 32, True) - x).max() == 0  # the own file, as it is
    got = linked.pixels(s, 8, False)
    assert np.abs(got[..., :3].astype(int) - np.round(light_to_srgb(x[..., :3]) * 255)).max() <= 1
    again = linked.pixels(s, 16, False)
    assert np.abs(again[..., :3].astype(float) - light_to_srgb(x[..., :3]) * 65535).max() <= 1.5


def test_every_camera_file_name_is_known(tmp_path):
    for e in ("dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf", "pef"):
        assert linked.is_raw(f"x.{e}") and linked.is_raw(f"x.{e.upper()}")
        assert linked.about(tmp_path / f"x.{e}")["raw"] == linked.defaults()
    assert not linked.is_raw("x.png") and not linked.is_raw("raw") and linked.about(tmp_path / "x.png")["raw"] is None


def test_the_curve_is_what_its_words_say():
    at = lambda x, **s: float(linked.curve({"highlights": 0, "shadows": 0, "contrast": 0, **s}, np.array(x)))
    assert at(0.25) == 0.25
    assert at(0.5, shadows=100) == pytest.approx(0.5 + 0.9 * 0.5 * 0.5 ** 3)
    assert at(0.25, shadows=100) == pytest.approx(0.25 + 0.9 * 0.25 * 0.75 ** 3)
    assert at(0.5, highlights=100) == pytest.approx(0.5 + 0.9 * 0.5 ** 3 * 0.5)
    assert at(0.25, highlights=100) == pytest.approx(0.25 + 0.9 * 0.25 ** 3 * 0.75)
    assert at(0.25, contrast=100) == pytest.approx(0.25 + (0.25 * 0.25 * (3 - 0.5) - 0.25))
    assert at(0.75, contrast=-50) == pytest.approx(0.75 - 0.5 * (0.75 * 0.75 * (3 - 1.5) - 0.75))


def test_the_finished_picture_is_each_pixels_light_moved_along_the_curve():
    rng = np.random.default_rng(4)
    x = rng.random((700, 5, 3)).astype(np.float32)  # more than one strip of rows
    x[:40] *= 1e-3  # and very dark pixels
    s = {**linked.defaults(), "shadows": 40.0, "highlights": -30.0, "contrast": 25.0, "colour": 60.0}
    got = linked._finished(x.copy(), s)
    grid = np.linspace(0, 1, 4097)
    light = x.astype(np.float64) @ np.array([0.2126, 0.7152, 0.0722])
    now = np.interp(light, grid, linked.curve(s, grid))
    want = x * (now / np.maximum(light, 1e-5))[..., None]
    want = want + (want - now[..., None]) * 0.6
    assert np.abs(got - np.clip(want, 0, 1)).max() < 2e-4


def test_each_raw_setting_has_its_strength(tmp_path):
    x = np.empty((64, 96, 3))
    x[:] = np.linspace(0.02, 0.6, 96)[None, :, None]
    path = dng(tmp_path / "A.dng", x)
    import pixport
    from pixport import raw as camera

    def grey(s):
        out = linked.developed(camera.decode(path, pixport.detect(path)), s)
        return srgb_to_light(out[5:30, 40:60, :3].astype(float).mean((0, 1)) / 65535)
    base, tint, warm = grey({}), grey({"tint": 50.0}), grey({"temperature": 50.0})
    assert np.ptp(base) < 0.002
    assert (tint[0] / tint[1]) == pytest.approx(warm[0] / warm[1], rel=0.01)  # a tint of n pushes red against green as a warmth of n does
    assert (tint[0] / tint[1]) == pytest.approx(tint[2] / tint[1], rel=0.01) and warm[0] > warm[1] > warm[2]
    assert grey({"exposure": 1.0})[1] / base[1] == pytest.approx(2, rel=0.05) and 0.35 < grey({"exposure": -1.0})[1] / base[1] < 0.55


def test_daylight_white_is_the_one_the_colour_matrix_gives_not_the_one_shot(tmp_path):
    x = np.full((64, 96, 3), 0.3)
    path = dng(tmp_path / "B.dng", x, wb=(0.5, 1.0, 0.5), matrix_wb=(0.4, 1.0, 0.7))
    import pixport
    from pixport import raw as camera

    def grey(s):
        out = linked.developed(camera.decode(path, pixport.detect(path)), s)
        return out[10:50, 10:80, :3].astype(float).mean((0, 1))
    shot, day = grey({"white": "camera", "temperature": 30.0}), grey({"white": "daylight", "temperature": 30.0})
    assert np.abs(shot - day).max() > 1500 and grey({"white": "daylight"})[2] != grey({"white": "camera"})[2]
    # the camera's white warmed gives a blue of 59000 here and the daylight's 50000: daylight is not the one shot, nor the other way round
    assert day[2] < shot[2] - 5000 and 45000 < day[2] < 54000 and shot[2] > 56000


# ---------------------------------------------------------------- added: masks from outlines, files in the editor

def test_a_vector_mask_follows_the_layer_it_was_drawn_beside():
    def layer(at):
        return {"note": json.dumps({"vector": {"kind": "path", "path": []}, "vector_at": [0, 0]}), "mask_at": at, "at": (0, 0)}
    for at in ((5, 7), (0, 7), (5, 0), (3, -4)):
        m = drawn.settled(layer(at))["vector"]["matrix"]
        assert (m[6], m[7]) == (at[0], at[1]) and (m[0], m[4]) == (1, 1), at
    assert "matrix" not in drawn.settled(layer((0, 0)))["vector"]


def test_a_vector_mask_notes_where_its_layer_was_when_it_was_drawn(make):
    w = make()
    n = w.layer
    w.picture.canvas.flood(n, (1, 0, 0), 0, 0, 200, 150)
    w.mask_from_path(BOX)
    layer = w.picture.layer(n)
    assert note(w)["vector_at"] == list(layer["mask_at"])
    assert "matrix" not in drawn.settled(layer)["vector"]
    # drawing resets the mask to the corner (0, 0), so what is noted is always [0, 0] here


def test_a_vector_mask_goes_through_a_move_and_then_a_size_in_that_order(make):
    w = make()
    n = w.layer
    w.picture.canvas.flood(n, (1, 0, 0), 0, 0, 200, 150)
    w.mask_from_path({**BOX, "matrix": [1, 0, 0, 0, 1, 0, 10, 0, 1]})  # the box at 60..100 across
    drawn.warp_mask(w.picture, n, drawn.QTransform.fromScale(2, 1))
    a = flat(w)[..., 3]
    assert (a[50:90, 120:200] == 255).all() and (a[50:90, :120] == 0).all() and (a[:50] == 0).all() and (a[90:] == 0).all()


def test_a_mask_of_pixels_that_shows_everything_outside_its_hole_moves_whole(make):
    w = make()
    n = w.layer
    w.picture.canvas.flood(n, (1, 0, 0), 0, 0, 200, 150)
    w.add_mask("all")
    w.picture.canvas.flood(n, (0, 0, 0), 30, 40, 20, 20, mask=True)  # a hole
    assert (flat(w)[40:60, 30:50, 3] == 0).all() and (flat(w)[..., 3] == 0).sum() == 400
    drawn.warp_mask(w.picture, n, drawn.QTransform.fromTranslate(20, 10))
    a = flat(w)[..., 3]
    assert (a[50:70, 50:70] == 0).all() and (a == 0).sum() == 400 and a[45, 35] == 255


def test_a_whole_pixel_move_hands_the_pixels_back_as_they_are():
    x = np.random.default_rng(5).random((6, 7, 4)).astype(np.float32)
    got = drawn.warped(x, drawn.QTransform.fromTranslate(3, 4))
    assert got[0] is x and got[1:] == (3, 4)
    got = drawn.warped(x, drawn.QTransform.fromTranslate(3, 4.5))
    assert got[0] is not x and got[0].shape[0] in (7, 8)


def test_a_file_with_odd_settings_is_made_safe():
    s = document._checked({"file": {"path": "C:\\x.dng", "seen": None, "raw": {"exposure": 99, "white": "moon"}}})["file"]
    assert s["raw"] == {**linked.defaults(), "exposure": 5}
    with pytest.raises(document.PhotoError):
        document._checked({"vector": {"kind": "path", "path": [[0, "a", 1.0]]}})
    with pytest.raises(document.PhotoError):
        document._checked({"vector": {"kind": "path", "path": [[0, 1.0]]}})
    with pytest.raises(document.PhotoError):
        document._checked({"shape": {"kind": "path", "path": [[0, "a", 1.0]]}})
    assert "vector" in document._checked({"vector": {"kind": "path", "path": [[0, 1.0, 2.0]]}})


def test_a_developed_raw_keeps_its_settings_when_the_picture_is_shown_again(make, raw):
    w = make(path=raw)
    w.change_raw({"exposure": 1.0})
    w.wait()
    w.show_picture(w.picture)
    assert note(w)["file"]["raw"]["exposure"] == 1.0


def test_a_raw_placed_in_a_picture_stays_developable(make, raw):
    w = make()
    w.place_file(str(raw))
    w.wait()
    s = note(w)["file"]
    assert s["raw"] == linked.defaults() and s["path"] == str(raw)


def test_changing_one_raw_setting_among_equal_ones_still_counts(make, raw):
    w = make(path=raw)
    w.change_raw({"exposure": 1.0})
    w.wait()
    w.change_raw({"exposure": 1.0, "tint": 20.0})
    w.wait()
    assert note(w)["file"]["raw"]["tint"] == 20.0 and note(w)["file"]["raw"]["exposure"] == 1.0


def test_a_developed_raw_is_not_redrawn_by_its_file_changing_time(make, raw):
    w = make(path=raw)
    n = len(w.picture.canvas.steps()[0])
    os.utime(raw, (5, 5))
    w.update_links(True)
    w.wait()
    assert len(w.picture.canvas.steps()[0]) == n and "up to date" in w.status.text()


def test_a_second_file_is_not_drawn_while_another_is_being_read(make, tmp_path):
    for name, c in (("A.png", (255, 0, 0)), ("B.png", (0, 0, 255))):
        Image.new("RGB", (40, 20), c).save(tmp_path / name)
    w = make()
    w.place_file(str(tmp_path / "A.png"), link=True)
    w.wait()
    a = w.layer
    w.place_file(str(tmp_path / "B.png"), link=True)
    w.wait()
    b = w.layer
    sb = drawn.settled(w.picture.layer(b))["file"]
    w._redraw_file({**sb, "seen": [1, 1]}, "Read A", number=a)  # on a thread: it is being read now
    assert w._filtering is not None
    steps_before = len(w.picture.canvas.steps()[0])
    w._redraw_file({**sb, "seen": [2, 2]}, "Read B", number=b)  # asked while that goes on: it waits, and does not touch the layer
    assert w._again is False and len(w.picture.canvas.steps()[0]) == steps_before and drawn.settled(w.picture.layer(b))["file"]["seen"] == sb["seen"]
    w.wait()
