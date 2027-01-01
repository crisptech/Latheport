"""Windows metafiles (EMF, EMF+, WMF) to PDF, SVG and PNG through bookport's own reader (M16 16b): the route is
bookport's, the output keeps the picture and its text as text, and a file bookport refuses is refused with a sentence
saying why (LibreOffice is no longer used, 16n).

The test files are built here record by record from Microsoft's [MS-EMF] and [MS-WMF]."""

import struct

import pytest

from latheport import pdfium, registry
from latheport.assurance import Report
from latheport.converters import writing
from latheport.errors import ConversionError
from latheport.pipeline import convert

PAIRS = [(s, d) for s in ("emf", "wmf") for d in ("pdf", "svg", "png")]
WORDS = "Harbor chart"


def _rec(kind: int, payload: bytes = b"") -> bytes:
    payload += b"\0" * (-len(payload) % 4)
    return struct.pack("<II", kind, 8 + len(payload)) + payload


def emf_bytes(extra: bytes = b"") -> bytes:
    """A 200 x 100 mm picture: a red rectangle and a line of Arial text, then ``extra`` records."""
    face = "Arial".encode("utf-16-le").ljust(64, b"\0")
    chars = WORDS.encode("utf-16-le")
    chars += b"\0" * (-len(chars) % 4)
    body = (_rec(39, struct.pack("<IIII", 1, 0, 0x0000FF, 0)) + _rec(37, struct.pack("<I", 1))
            + _rec(37, struct.pack("<I", 0x80000008)) + _rec(43, struct.pack("<4i", 20, 20, 90, 80))
            + _rec(82, struct.pack("<I5i8B", 2, -10, 0, 0, 0, 400, 0, 0, 0, 0, 0, 0, 0, 0) + face)
            + _rec(37, struct.pack("<I", 2)) + _rec(18, struct.pack("<I", 1))
            + _rec(84, struct.pack("<4iIff", 0, 0, -1, -1, 1, 0, 0)
                   + struct.pack("<2iIII4iI", 100, 40, len(WORDS), 76, 0, 0, 0, -1, -1, 0) + chars)
            + extra + _rec(14, struct.pack("<III", 0, 16, 20)))
    head = struct.pack("<II4i4iIIIIHHIII2i2i", 1, 88, 0, 0, 199, 99, 0, 0, 20000, 10000, 0x464D4520, 0x10000, 0, 0,
                       4, 0, 0, 0, 0, 200, 100, 200, 100)
    data = bytearray(head + body)
    struct.pack_into("<I", data, 48, len(data))
    return bytes(data)


def wmf_bytes() -> bytes:
    """A placeable WMF, 1000 x 500 units of 0.2 mm: a red rectangle and the same text."""
    s = WORDS.encode("ascii")
    s += b"\0" * (len(s) % 2)
    recs = (struct.pack("<IHHIH", 7, 0x02FC, 0, 0x0000FF, 0) + struct.pack("<IHH", 4, 0x012D, 0)
            + struct.pack("<IHHhhI", 8, 0x02FA, 5, 0, 0, 0) + struct.pack("<IHH", 4, 0x012D, 1)
            + struct.pack("<IH4h", 7, 0x041B, 400, 450, 100, 100)
            + struct.pack("<IH5h8B", 28, 0x02FB, -50, 0, 0, 0, 400, 0, 0, 0, 0, 0, 0, 0, 0) + b"Arial".ljust(32, b"\0")
            + struct.pack("<IHH", 4, 0x012D, 2) + struct.pack("<IHh", 4, 0x0102, 1)
            + struct.pack("<IHh", 3 + 1 + len(s) // 2 + 2, 0x0521, len(WORDS)) + s + struct.pack("<hh", 300, 500)
            + struct.pack("<IH", 3, 0))
    head = struct.pack("<HHHIHIH", 1, 9, 0x300, (18 + len(recs)) // 2, 3, 28, 0)
    place = struct.pack("<IHhhhhHI", 0x9AC6CDD7, 0, 0, 0, 1000, 500, 127, 0)
    chk = 0
    for k in range(10):
        chk ^= struct.unpack_from("<H", place, 2 * k)[0]
    return place + struct.pack("<H", chk) + head + recs


def _source(tmp_path, fmt: str, extra: bytes = b""):
    path = tmp_path / f"chart.{fmt}"
    path.write_bytes(emf_bytes(extra) if fmt == "emf" else wmf_bytes())
    return path


@pytest.mark.parametrize(("src", "dst"), PAIRS)
def test_the_route_is_bookport(src, dst):
    route = registry.find_route(src, dst)
    assert [e.func for e in route.edges] == [writing.metafile_convert], str(route)
    assert route.edges[0].engine is None


@pytest.mark.parametrize(("src", "dst"), PAIRS)
def test_the_picture_and_its_words_come_out(tmp_path, src, dst):
    out = convert(_source(tmp_path, src), dst, out_dir=tmp_path / "out")
    if dst == "pdf":
        with pdfium.opened(out.read_bytes(), out.name) as doc:
            text = doc[0].get_textpage().get_text_range()
            w, h = doc[0].get_size()
            picture = pdfium.render(doc[0], 1.0).convert("RGB")
        assert WORDS in text
        assert abs(w - 200 * 72 / 25.4) < 1 and abs(h - 100 * 72 / 25.4) < 1
    elif dst == "svg":
        svg = out.read_text(encoding="utf-8")
        assert "<text" in svg and WORDS in svg
        return
    else:
        from PIL import Image
        with Image.open(out) as im:
            picture = im.convert("RGB")
        assert picture.size[0] == round(200 / 25.4 * writing.METAFILE_DPI)  # 150 dpi
    px, py = picture.size
    assert picture.getpixel((int(px * 0.25), int(py * 0.5)))[0] > 200  # inside the red rectangle
    _r, g, b = picture.getpixel((int(px * 0.25), int(py * 0.5)))
    assert g < 60 and b < 60
    assert min(picture.getpixel((int(px * 0.25), int(py * 0.95)))) > 230  # white below it


def test_png_takes_its_dpi(tmp_path):
    from PIL import Image
    out = convert(_source(tmp_path, "emf"), "png", out_dir=tmp_path / "out", options={"dpi": 300})
    with Image.open(out) as im:
        assert im.size[0] == round(200 / 25.4 * 300)


def test_records_not_drawn_are_named_in_the_report(tmp_path):
    report = Report()
    convert(_source(tmp_path, "emf", _rec(102, b"\0" * 8)), "pdf", out_dir=tmp_path / "out", report=report)
    assert any(n.startswith("Records not drawn: GLSRECORD x1") for n in report.notes), report.notes


@pytest.mark.parametrize("dst", ["pdf", "svg", "png"])
def test_a_file_bookport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path, dst):
    import bookport
    from bookport import metafile

    def refuse(*a, **k):
        raise bookport.BookportError("Not an enhanced metafile")

    monkeypatch.setattr(metafile, "to_pdf", refuse)
    monkeypatch.setattr(metafile, "to_svg", refuse)
    with pytest.raises(ConversionError) as caught:
        convert(_source(tmp_path, "emf"), dst, out_dir=tmp_path / "out")
    assert str(caught.value) == "Couldn't read this Windows metafile: not an enhanced metafile"


def test_a_damaged_file_gives_bookports_reason(tmp_path):
    src = tmp_path / "broken.emf"
    src.write_bytes(emf_bytes()[:60])
    with pytest.raises(ConversionError, match="^Couldn't read this Windows metafile: .*metafile"):
        convert(src, "pdf", src_fmt="emf", out_dir=tmp_path / "out")
