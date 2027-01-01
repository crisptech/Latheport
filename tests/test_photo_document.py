"""Pictures in the photo editor: what is opened is what the file holds, and what is saved comes back, layers and all."""

from __future__ import annotations

import io
import json
import struct
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageCms

from latheport import engines
from latheport.photo import document as doc
from latheport.photo import psd

paint = pytest.importorskip("pixport.paint", exc_type=Exception)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "photo"))
import psd_cases

R = psd.Rect


def noise(h, w, bits=8, ch=4, seed=1):
    x = np.random.default_rng(seed).random((h, w, ch))
    return doc.to_type(x, bits)


def layered(bits=8):
    """A picture with a bit of everything the editor's own file and a PSD both hold."""
    p = doc.Picture.new(120, 90, bits)
    c = p.canvas
    g = c.add("group", name="Gruppe äöü 写真")
    c.set(g, opacity=0.6, mode="multiply")
    a = c.add("pixels", name="in it", group=g)
    c.put(a, -10, 5, noise(50, 70, bits))
    c.set(a, mode="screen", opacity=102 / 255)
    b = c.add("pixels", name="clipped", group=g)
    c.put(b, 20, 20, noise(30, 30, bits, seed=2))
    c.set(b, clipped=True, fill=0.2)
    t = c.add("pass", name="through")
    d = c.add("pixels", name="masked", group=t)
    c.put(d, 40, 30, noise(60, 80, bits, seed=3))
    c.set_mask(d, 1.0)
    c.put(d, 50, 40, noise(20, 20, bits, 1, seed=4), mask=True)
    e = c.add("pixels", name="hidden")
    c.put(e, 0, 0, noise(5, 5, bits, seed=5))
    c.set(e, shown=False)
    return p


def same(p, q, settings=True):
    def about(nodes):
        return [(n["name"], n["kind"], n["mode"], round(n["opacity"], 6), round(n["fill"], 6), n["shown"], n["clipped"], n["mask"],
                 about(n.get("layers", []))) for n in nodes]
    if settings:
        assert about(p.canvas.layers()) == about(q.canvas.layers())
    assert p.size == q.size and p.bits == q.bits
    assert (p.flat() == q.flat()).all()


@pytest.mark.parametrize("bits", [8, 16, 32])
@pytest.mark.parametrize("ext", ["psd", "psb", "lpphoto"])
def test_layers_come_back(tmp_path, bits, ext):
    p = layered(bits)
    p.dpi = 300.0
    p.linear = bits == 32
    out = tmp_path / f"a.{ext}"
    assert doc.save(p, out) == []
    q = doc.Picture.open(out)
    same(p, q)
    assert (q.dpi, q.linear, q.told) == (300.0, bits == 32, [])
    assert [f.name for f in tmp_path.iterdir()] == [out.name]
    doc.save(q, out)  # over the file it came from
    same(p, doc.Picture.open(out))


def test_untouched_psd_layers_are_saved_as_they_were(tmp_path):
    """Also what can't be shown: a text layer's blocks stay until its pixels change."""
    src = tmp_path / "a.psd"
    doc.save(layered(), src)
    d = psd.read(src)
    text = (psd.Block(b"TySh", b"\0\1whatever"), psd.Block(b"lfx2", b"style bits"), psd.Block(b"zzzz", b"who knows?"))
    layers = list(d.layers)
    at = next(i for i, n in enumerate(layers) if n.name == "in it")
    layers[at] = psd.replace(layers[at], blocks=text)
    psd.write(psd.replace(d, layers=tuple(layers), resources=(*d.resources, psd.Resource(4321, "x", b"mine"))), src)
    p = doc.Picture.open(src)
    assert len(p.told) == 2 and "Text" in p.told[0] and "styles" in p.told[1]
    out = tmp_path / "b.psd"
    n = next(n for n, _ in p.layers() if n["name"] == "in it")
    p.canvas.set(n["id"], opacity=1.0)
    doc.save(p, out)
    was, now = (next(x for x in psd.read(f).layers if x.name == "in it") for f in (src, out))
    assert now.blocks == was.blocks == text and now.opacity == 255
    assert [c.payload.read() for c in now.channels] == [c.payload.read() for c in was.channels]  # the very bytes
    assert psd.read(out).resource(4321).data == b"mine"
    p.canvas.flood(n["id"], (0, 0, 0), 0, 0, 5, 5)
    doc.save(p, out)
    now = next(x for x in psd.read(out).layers if x.name == "in it")
    assert [b.key for b in now.blocks] == [b"lfx2", b"zzzz"]  # pixels of their own: no text any more
    p.canvas.step("")
    p.canvas.undo()


def test_a_moved_layer_keeps_its_bytes_and_moves(tmp_path):
    src, out = tmp_path / "a.psd", tmp_path / "b.psd"
    doc.save(layered(), src)
    p = doc.Picture.open(src)
    n = next(n for n, _ in p.layers() if n["name"] == "masked")
    p.canvas.shift(n["id"], 7, -3)
    doc.save(p, out)
    was, now = (next(x for x in psd.read(f).layers if x.name == "masked") for f in (src, out))
    assert (now.rect.left - was.rect.left, now.rect.top - was.rect.top) == (7, -3)
    assert (now.masks.user.rect.left - was.masks.user.rect.left, now.masks.user.rect.top - was.masks.user.rect.top) == (7, -3)
    assert [c.payload.read() for c in now.channels] == [c.payload.read() for c in was.channels]
    same(p, doc.Picture.open(out))


def test_pillow_sees_the_same_picture(tmp_path):
    p = layered()
    doc.save(p, tmp_path / "a.psd")
    with Image.open(tmp_path / "a.psd") as im:
        assert (np.asarray(im.convert("RGB")) == p.flat()[..., :3]).all()


def test_blend_mode_files_look_as_their_formulas_say(tmp_path):
    """The PSDs of benchmarks/photo/psd_cases.py, whose merged picture is worked out from the published formulas."""
    psd_cases.write_all(tmp_path)
    seen = 0
    for f in sorted(tmp_path.glob("*.psd")):
        p = doc.Picture.open(f)
        want = p.source.merged.pixels()
        for rows in (slice(0, 21), slice(21, 42)):  # full and half opacity; the rest has no published answer
            part = want[:3, rows].transpose(1, 2, 0)
            if (part == psd_cases.GREY).all() or "style" in f.name:
                continue
            off = np.abs(p.flat()[rows][..., :3].astype(int) - part).max()
            assert off <= 1, (f.name, rows, off)
            seen += 1
    assert seen >= 30


def test_flat_and_grey_and_other_psds(tmp_path):
    x = noise(40, 50, 8, 3)
    flat = psd.Document(50, 40, 8, psd.RGB, 3, merged=psd.Merged(50, 40, 8, 3, array=x.transpose(2, 0, 1)))
    psd.write(flat, tmp_path / "flat.psd")
    p = doc.Picture.open(tmp_path / "flat.psd")
    assert (p.flat()[..., :3] == x).all() and (p.flat()[..., 3] == 255).all()
    grey = psd.Document(50, 40, 8, psd.GRAYSCALE, 1, merged=psd.Merged(50, 40, 8, 1, array=x[None, ..., 0]))
    psd.write(grey, tmp_path / "grey.psd")
    p = doc.Picture.open(tmp_path / "grey.psd")
    assert (p.flat()[..., :3] == x[..., :1]).all()
    doc.save(p, tmp_path / "grey2.psd")
    assert psd.read(tmp_path / "grey2.psd").mode == psd.GRAYSCALE
    p.canvas.flood(p.canvas.layers()[0]["id"], (1, 0, 0), 0, 0, 5, 5)
    doc.save(p, tmp_path / "grey2.psd")
    q = doc.Picture.open(tmp_path / "grey2.psd")
    assert psd.read(tmp_path / "grey2.psd").mode == psd.RGB and (q.flat() == p.flat()).all()
    cmyk = psd.Document(50, 40, 8, psd.CMYK, 4, merged=psd.Merged(50, 40, 8, 4, array=noise(4, 40, 8, 50)))
    psd.write(cmyk, tmp_path / "cmyk.psd")
    p = doc.Picture.open(tmp_path / "cmyk.psd")
    assert "CMYK" in p.told[0] and p.size == (50, 40)


def test_the_own_file_is_what_its_description_says(tmp_path):
    """Read here with nothing of the editor's, as another program would."""
    p = layered(16)
    doc.save(p, tmp_path / "a.lpphoto")
    with zipfile.ZipFile(tmp_path / "a.lpphoto") as z:
        about = json.loads(z.read("picture.json"))
        assert (about["width"], about["height"], about["bits"]) == (120, 90, 16)
        inside = about["layers"][1]["layers"][0]
        x = np.load(io.BytesIO(z.read(f"{inside['number']}.npy")), allow_pickle=False)
        left, top = inside["at"]
        assert (x[5 - top:55 - top, -10 - left:60 - left] == noise(50, 70, 16)).all()
        assert Image.open(io.BytesIO(z.read("look.png"))).size == (120, 90)


def test_damaged_own_files_are_refused(tmp_path):
    doc.save(layered(), tmp_path / "a.lpphoto")
    data = (tmp_path / "a.lpphoto").read_bytes()
    bad = tmp_path / "b.lpphoto"
    for n in (0, 10, len(data) // 2, len(data) - 5):
        bad.write_bytes(data[:n])
        with pytest.raises(doc.PhotoError):
            doc.Picture.open(bad)

    def changed(**new):
        with zipfile.ZipFile(tmp_path / "a.lpphoto") as a, zipfile.ZipFile(bad, "w") as b:
            for i in a.namelist():
                d = a.read(i)
                if i == "picture.json":
                    d = json.dumps({**json.loads(d), **new}).encode()
                b.writestr(i, d)
    for new in ({"width": 10 ** 9}, {"width": 200000, "height": 200000}, {"bits": 12}, {"version": 99}, {"layers": 5}, {"format": "x"},
                {"layers": [{"name": "x", "kind": "pixels"}]}):
        changed(**new)
        with pytest.raises(doc.PhotoError):
            doc.Picture.open(bad)
    deep: dict = {"name": "", "kind": "group", "number": 1, "mode": "normal", "opacity": 1, "fill": 1, "shown": True, "clipped": False}
    nodes = [deep]
    for _ in range(150):
        nodes = [{**deep, "layers": nodes}]
    changed(layers=nodes)
    with pytest.raises(doc.PhotoError, match="deep"):
        doc.Picture.open(bad)
    with zipfile.ZipFile(tmp_path / "a.lpphoto") as a, zipfile.ZipFile(bad, "w") as b:  # an array that claims a lot
        for i in a.namelist():
            d = a.read(i)
            if i.endswith(".npy"):
                buf = io.BytesIO()
                np.lib.format.write_array_header_1_0(buf, {"descr": "|u1", "fortran_order": False, "shape": (30000, 30000, 4)})
                d = buf.getvalue() + b"\0" * 100
            b.writestr(i, d)
    with pytest.raises(doc.PhotoError, match="cut short"):
        doc.Picture.open(bad)


@pytest.mark.parametrize("ext", ["png", "jpg", "tiff", "webp", "bmp", "gif", "tga", "pdf", "avif", "heic", "jxl"])
def test_other_formats_are_written(tmp_path, ext):
    p = doc.Picture.new(64, 48)
    p.canvas.flood(p.canvas.layers()[0]["id"], (1.0, 0.5, 0.0), 0, 0, 32, 48)
    out = tmp_path / f"a.{ext}"
    doc.save(p, out)
    if ext == "pdf":
        assert out.read_bytes()[:5] == b"%PDF-"
        return
    q = doc.Picture.open(out)
    assert q.size == (64, 48)
    off = np.abs(q.flat().astype(int) - p.flat())[:, 4:28]
    assert off.max() <= (0 if ext in ("png", "tiff", "bmp", "tga", "gif") else 30)


@pytest.mark.skipif(not engines.find("ffmpeg"), reason="needs FFmpeg")
@pytest.mark.parametrize("ext", ["png", "tiff"])
def test_sixteen_bits_stay_sixteen(tmp_path, ext):
    x = noise(50, 60, 16)
    p = doc.Picture.from_pixels(x)
    assert doc.save(p, tmp_path / f"a.{ext}") == []
    q = doc.Picture.open(tmp_path / f"a.{ext}")
    assert q.bits == 16
    seen = x[..., 3] > 0
    assert (q.flat()[seen] == x[seen]).all() and len(np.unique(q.flat()[..., 0])) > 1000


def test_light_formats(tmp_path):
    x = noise(40, 30, 32) * np.float32(4)
    x[..., 3] = 1
    p = doc.Picture.from_pixels(x, linear=True)
    doc.save(p, tmp_path / "a.exr")
    q = doc.Picture.open(tmp_path / "a.exr")
    assert q.linear and q.bits == 32 and np.abs(q.canvas.get(1, 0, 0, 30, 40) - x).max() < 2e-3  # half floats
    doc.save(p, tmp_path / "a.png")  # with the sRGB curve, 16 bits
    with Image.open(tmp_path / "a.png") as im:
        v = np.clip(p.canvas.flat(0, 0, 1, 1)[0, 0, 0], 0, 1)
        want = 1.055 * v ** (1 / 2.4) - 0.055 if v > 0.0031308 else 12.92 * v
        assert abs(np.asarray(im.convert("RGB"))[0, 0, 0] / 255 - want) < 0.01


def test_profiles_turning_and_odd_modes(tmp_path):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    im = Image.fromarray(noise(20, 30, 8, 3))
    exif = im.getexif()
    for turn in range(1, 9):
        exif[0x0112] = turn
        im.save(tmp_path / "t.png", exif=exif, icc_profile=icc, dpi=(150, 150))
        p = doc.Picture.open(tmp_path / "t.png")
        from PIL import ImageOps
        assert (p.flat()[..., :3] == np.asarray(ImageOps.exif_transpose(Image.open(tmp_path / "t.png")))).all()
        assert (doc._upright(noise(20, 30, 8, 3), turn) == p.flat()[..., :3]).all()
        assert p.icc == icc and round(p.dpi) == 150
    doc.save(p, tmp_path / "u.png")
    with Image.open(tmp_path / "u.png") as q:
        assert q.info["icc_profile"] == icc and round(q.info["dpi"][0]) == 150
    for mode in ("1", "L", "LA", "P", "CMYK", "I;16", "YCbCr", "F"):
        im = Image.fromarray(noise(20, 30, 8, 3))
        ext = "tiff" if mode in ("CMYK", "I;16", "YCbCr", "F") else "png"
        (im.convert("L").convert("I").convert(mode) if mode == "I;16" else im.convert(mode)).save(tmp_path / f"m.{ext}")
        assert doc.Picture.open(tmp_path / f"m.{ext}").size == (30, 20), mode


def test_what_cant_be_opened_or_saved_is_said_and_leaves_no_file(tmp_path):
    for name, data in (("a.png", b"\x89PNG\r\n\x1a\nno"), ("b.psd", b"8BPS\0\1" + b"\0" * 30), ("c.txt", b"hello"), ("d.lpphoto", b"PK\3\4"),
                       ("e.exr", struct.pack("<I", 20000630) + b"\2\0\0\0x")):
        (tmp_path / name).write_bytes(data)
        with pytest.raises(doc.PhotoError):
            doc.Picture.open(tmp_path / name)
    with pytest.raises(doc.PhotoError, match="open"):
        doc.Picture.open(tmp_path / "missing.png")
    for w, h in ((0, 5), (400000, 1), (200000, 200000)):
        with pytest.raises(doc.PhotoError):
            doc.Picture.new(w, h)
    p = doc.Picture.new(20, 20)
    kept = tmp_path / "kept.png"
    kept.write_bytes(b"what was there")

    def stop(f):
        raise RuntimeError("stopped")
    for out in (tmp_path / "f.xyz", tmp_path / "no" / "such.png"):
        with pytest.raises(doc.PhotoError):
            doc.save(p, out)
    for name in ("kept.png", "new.psd", "new.lpphoto"):
        with pytest.raises(RuntimeError):
            doc.save(p, tmp_path / name, stop)
    assert kept.read_bytes() == b"what was there" and not list(tmp_path.glob(".saving*")) and not list(tmp_path.glob("new*"))


def test_selections_combine_as_sets_do():
    rng = np.random.default_rng(7)
    for _ in range(60):
        a, b = (doc.Selection(int(rng.integers(0, 20)), int(rng.integers(0, 20)),
                              rng.random((int(rng.integers(1, 20)), int(rng.integers(1, 20))), np.float32)) for _ in range(2))
        x, y = a.within(0, 0, 40, 40), b.within(0, 0, 40, 40)
        for how, want in (("new", y), ("add", np.maximum(x, y)), ("subtract", np.minimum(x, 1 - y)), ("both", np.minimum(x, y))):
            got = doc.combined(a, b, how)
            got = np.zeros((40, 40), np.float32) if got is None else got.within(0, 0, 40, 40)
            assert (got == want).all(), how
    assert doc.combined(None, b, "add") is b and doc.combined(None, b, "subtract") is None
    assert doc.combined(a, None, "both") is None and doc.combined(a, None, "add") is a


def test_a_selection_is_cut_to_the_picture_and_to_what_is_selected():
    m = np.zeros((30, 40), np.float32)
    m[5:8, 10:20] = 0.5
    assert doc.Selection(-12, 3, m).tidy(100, 100).box == (0, 8, 8, 3)
    assert doc.Selection(95, 95, m).tidy(100, 100) is None
    assert doc.Selection(0, 0, m * 0).tidy(100, 100) is None
    assert doc.Selection(-200, -200, m).tidy(100, 100) is None


def test_undo_brings_the_selection_back_with_the_pixels():
    p = doc.Picture.new(50, 50)
    n = p.canvas.layers()[0]["id"]
    a = doc.Selection(5, 5, np.ones((10, 10), np.float32))
    b = doc.Selection(20, 20, np.ones((5, 5), np.float32))

    def fill():
        p.step("Fill")
        p.canvas.flood(n, (0, 0, 0), 0, 0, 50, 50)

    def dark():
        return int((p.flat()[..., 0] == 0).sum())
    p.select(a)
    fill()
    assert dark() == 100
    p.select(b)
    fill()
    assert dark() == 125
    boxes = []
    while p.undo() is not None:
        boxes.append((p.selection and p.selection.box, dark()))
    assert boxes == [(b.box, 100), (a.box, 100), (a.box, 0), (None, 0)]
    for _ in range(4):
        assert p.redo() is not None
    assert p.redo() is None and p.selection.box == b.box and dark() == 125
    p.undo()
    p.undo()
    fill()  # what is selected reaches the engine after an undo as well
    assert dark() == 100 and p.redo() is None
    p.select(None)
    p.select(None)  # nothing selected twice isn't a step
    assert len(p.canvas.steps()[0]) == 4


def test_steps_are_kept_to_a_number(monkeypatch):
    monkeypatch.setattr(doc, "MOST_STEPS", 5)
    p = doc.Picture.new(10, 10)
    for i in range(12):
        p.select(doc.Selection(i % 9, 0, np.ones((1, 1), np.float32)))
    n = 0
    while p.undo() is not None:
        n += 1
    assert n == 5


def test_a_png_or_tiff_keeps_its_bits_and_its_size_on_paper(tmp_path):
    """16-bit files lost their dots per inch, and 16-bit PNGs their depth where FFmpeg wasn't there."""
    from latheport import engines
    x = noise(40, 60, 16, 4)
    for ext in ("png", "tiff"):
        p = doc.Picture.from_pixels(x, dpi=300.0, icc=None)
        assert doc.save(p, tmp_path / f"a.{ext}") == []
        with Image.open(tmp_path / f"a.{ext}") as img:
            assert round(float(img.info["dpi"][0])) == 300, ext
    was, engines.find = engines.find, lambda *_: None
    try:
        q = doc.Picture.open(tmp_path / "a.png")
    finally:
        engines.find = was
    assert q.bits == 16 and (q.flat() == x).all() and round(q.dpi) == 300


def test_layers_read_ahead_are_the_layers(tmp_path, monkeypatch):
    p = doc.Picture.from_pixels(noise(200, 300, 8, 4))
    for i in range(12):
        g = p.canvas.add("group", name=f"g{i}") if i % 4 == 0 else None
        n = p.canvas.add("pixels", name=str(i), group=g)
        p.canvas.put(n, i * 9 - 20, i * 5 - 10, noise(60 + i * 7, 80 + i, 8, 4))
    doc.save_psd(p, tmp_path / "a.psd")
    want = [ch.pixels() for lay in psd.read(tmp_path / "a.psd").layers for ch in lay.channels]
    for most in (0, 5000, 1 << 30):  # nothing ahead, a little, everything
        monkeypatch.setattr(doc._Ahead, "MOST", most)
        q = doc.Picture.open(tmp_path / "a.psd")
        assert (q.flat() == p.flat()).all()
    monkeypatch.setattr(psd, "_fast", None)  # and NumPy and Pillow read the same out of it
    slow = [ch.pixels() for lay in psd.read(tmp_path / "a.psd").layers for ch in lay.channels]
    assert len(want) > 40 and all((a == b).all() for a, b in zip(want, slow, strict=True))
    doc.save_psd(p, tmp_path / "b.psd")
    assert (tmp_path / "a.psd").read_bytes() == (tmp_path / "b.psd").read_bytes()


def test_a_damaged_layer_is_said_from_the_thread(tmp_path):
    p = doc.Picture.from_pixels(noise(64, 64, 8, 4))
    doc.save_psd(p, tmp_path / "a.psd")
    d = bytearray((tmp_path / "a.psd").read_bytes())
    at = psd.read(tmp_path / "a.psd").layers[0].channels[1].payload
    d[at.offset:at.offset + 128] = b"\xff" * 128  # the row byte counts
    (tmp_path / "b.psd").write_bytes(d)
    with pytest.raises(doc.PhotoError, match="run past the end"):
        doc.Picture.open(tmp_path / "b.psd")


def test_a_photo_keeps_its_details(tmp_path):
    """Date, camera and place were gone from every photo saved, without a word."""
    im = Image.fromarray(noise(20, 30, 8, 3))
    exif = im.getexif()
    exif[0x010F], exif[0x0112] = "Crisp", 6  # who made it; lying on its side
    exif.get_ifd(0x8769).update({0x9003: "2026:12:26 10:00:00", 0xA002: 30, 0xA003: 20})
    exif.get_ifd(0x8825).update({1: "N", 2: (52.0, 5.0, 0.0)})
    im.save(tmp_path / "in.jpg", exif=exif)
    p = doc.Picture.open(tmp_path / "in.jpg")
    assert p.size == (20, 30)

    def check(f, size=(20, 30)):
        with Image.open(f) as got:
            e = got.getexif()
            inner = e.get_ifd(0x8769)
            assert e[0x010F] == "Crisp" and e.get(0x0112, 1) == 1 and got.size == size, f
            assert inner[0x9003] == "2026:12:26 10:00:00" and (inner[0xA002], inner[0xA003]) == size, f
            assert [float(x) for x in e.get_ifd(0x8825)[2]] == [52.0, 5.0, 0.0], f
    for ext in ("jpg", "png", "webp", "avif", "heic"):
        assert doc.save(p, tmp_path / f"a.{ext}") == [], ext
        check(tmp_path / f"a.{ext}")
    for ext in ("lpphoto", "psd"):  # and through the kinds that keep layers
        assert doc.save(p, tmp_path / f"b.{ext}") == []
        q = doc.Picture.open(tmp_path / f"b.{ext}")
        doc.save(q, tmp_path / f"b-{ext}.jpg")
        check(tmp_path / f"b-{ext}.jpg")
    from latheport.photo import whole
    doc.save(whole.convert(p, 16), tmp_path / "deep.png")
    check(tmp_path / "deep.png")
    for ext, name in (("tiff", "TIFF"), ("bmp", "BMP")):
        assert doc.save(p, tmp_path / f"c.{ext}") == [f"The photo's details (date, camera, place) aren't in the {name}"]
    long = doc.Picture.open(tmp_path / "in.jpg")
    long.exif += b"\0" * 66_000  # more than a JPEG has room for
    assert len(doc.save(long, tmp_path / "long.jpg")) == 1
    with Image.open(tmp_path / "long.jpg") as got:
        assert got.size == (20, 30)


def test_a_pictures_layout_and_damaged_details_arent_taken_for_a_photos(tmp_path):
    im = Image.fromarray(noise(20, 30, 8, 3))
    im.save(tmp_path / "a.tiff", compression="tiff_lzw")  # its tags say only how its pixels lie
    im.save(tmp_path / "b.jpg", exif=b"Exif\0\0garbage, not a TIFF")
    im.save(tmp_path / "c.png")
    for f in ("a.tiff", "b.jpg", "c.png"):
        p = doc.Picture.open(tmp_path / f)
        assert p.exif is None and doc.save(p, tmp_path / "out.bmp") == [], f
