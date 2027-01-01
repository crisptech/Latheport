"""Pages, Numbers and Keynote as Apple's stored preview (M16 16l): with LibreOffice missing a .pages, .numbers or
.key had no route at all; now PNG, JPG and PDF come from the picture (or PDF) inside the package, the only route since
2.0 took LibreOffice out (16n). Packages are made here, so nothing needs the downloaded corpus."""

import hashlib
import io
import zipfile

import pytest
from PIL import Image

from latheport import pdfium, registry
from latheport.converters import iwork
from latheport.errors import ConversionError
from latheport.pipeline import convert

KINDS = ("pages", "numbers", "key")
SIZES = {"preview.jpg": (320, 200), "preview-web.jpg": (160, 100), "preview-micro.jpg": (40, 25)}
COLORS = {"preview.jpg": (200, 30, 30), "preview-web.jpg": (30, 200, 30), "preview-micro.jpg": (30, 30, 200)}


def _jpeg(size, color) -> bytes:
    img = Image.new("RGB", size, color)
    for x in range(0, size[0], 7):  # not one flat colour: a mix-up of pictures would show
        for y in range(0, size[1], 11):
            img.putpixel((x, y), (255 - color[0], 255 - color[1], 255 - color[2]))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def _package(tmp_path, kind="pages", extra=None, previews=None, flags=0):
    path = tmp_path / f"doc.{kind}"
    previews = SIZES if previews is None else previews
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Index/Document.iwa", b"\x00\x01iwa" * 50)
        z.writestr("Metadata/Properties.plist", b"<plist/>")
        for name in previews:  # the small ones are written first: the largest is not simply the first
            z.writestr(name, _jpeg(SIZES[name], COLORS[name]))
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    if flags:  # the "encrypted" bit in every local and central header, as a password-protected zip has it
        raw = bytearray(path.read_bytes())
        for sig, at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            pos = 0
            while (pos := raw.find(sig, pos)) >= 0:
                raw[pos + at] |= flags
                pos += 4
        path.write_bytes(raw)
    return path


def _size(path) -> tuple[int, int]:
    with Image.open(path) as img:
        return img.size


def _pixels(data: bytes) -> str:
    return hashlib.sha256(Image.open(io.BytesIO(data)).convert("RGB").tobytes()).hexdigest()


def _plain_pdf() -> bytes:
    import pypdfium2 as pdf
    doc = pdf.PdfDocument.new()
    doc.new_page(200, 300)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def test_the_three_kinds_have_a_route_and_it_needs_no_engine():
    for kind in KINDS:
        for out in ("png", "jpg", "pdf"):
            route = registry.find_route(kind, out)
            assert [e.func for e in route.edges] == [iwork.iwork_preview], (kind, out)
            assert route.missing_engines == [], (kind, out)


@pytest.mark.parametrize("kind", KINDS)
def test_png_and_jpg_are_the_largest_stored_picture_pixel_for_pixel(kind, tmp_path):
    src = _package(tmp_path, kind)
    big = _jpeg(SIZES["preview.jpg"], COLORS["preview.jpg"])
    png = convert(src, "png", out_dir=tmp_path / "o1", src_fmt=kind)
    jpg = convert(src, "jpg", out_dir=tmp_path / "o2", src_fmt=kind)
    assert _size(png) == (320, 200), "the smallest preview was taken, not the largest"
    assert _pixels(png.read_bytes()) == _pixels(big)
    assert _pixels(jpg.read_bytes()) == _pixels(big)
    assert jpg.read_bytes() == big  # a JPEG goes out as it is, not compressed again


def test_the_largest_wins_whatever_the_order_of_the_members(tmp_path):
    src = _package(tmp_path, "key", previews={"preview-micro.jpg": 0, "preview.jpg": 0, "preview-web.jpg": 0})
    assert _size(convert(src, "png", out_dir=tmp_path / "o", src_fmt="key")) == (320, 200)


def test_the_pdf_is_one_page_the_size_of_the_picture(tmp_path):
    out = convert(_package(tmp_path, "numbers"), "pdf", out_dir=tmp_path / "o", src_fmt="numbers")
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) == 1
        assert tuple(round(v) for v in doc[0].get_size()) == (320, 200)


def test_a_stored_pdf_comes_out_byte_for_byte_and_the_pictures_are_drawn_from_it(tmp_path):
    pdf = _plain_pdf()
    src = _package(tmp_path, "pages", previews={},
                   extra={"QuickLook/Preview.pdf": pdf, "QuickLook/Thumbnail.jpg": _jpeg((50, 70), (9, 9, 9))})
    assert convert(src, "pdf", out_dir=tmp_path / "o1", src_fmt="pages").read_bytes() == pdf
    png = convert(src, "png", out_dir=tmp_path / "o2", src_fmt="pages")
    assert _size(png) == (400, 600)  # the PDF's 200 x 300 points at twice the size, not the 50 x 70 thumbnail


def test_the_user_is_told_only_the_stored_preview_is_kept():
    for out in ("png", "jpg", "pdf"):
        said = " ".join(item.text for item in registry.find_route("pages", out).lost)
        assert "preview" in said and "first page or slide" in said, said


def test_a_package_with_no_preview_is_refused_in_words(tmp_path):
    src = _package(tmp_path, "pages", previews={})
    with pytest.raises(ConversionError, match="no preview picture"):
        convert(src, "png", out_dir=tmp_path / "o", src_fmt="pages")


def test_a_password_protected_package_is_refused_in_words(tmp_path):
    src = _package(tmp_path, "numbers", flags=0x1)
    with pytest.raises(ConversionError, match="password"):
        convert(src, "png", out_dir=tmp_path / "o", src_fmt="numbers")


def test_a_package_folder_is_refused_in_words(tmp_path):
    folder = tmp_path / "doc.key"
    (folder / "Index").mkdir(parents=True)
    with pytest.raises(ConversionError, match="folder"):
        iwork.iwork_preview(folder, tmp_path / "x.png", "key", "png")


def test_a_cut_short_file_is_refused_in_words(tmp_path):
    src = _package(tmp_path, "pages")
    src.write_bytes(src.read_bytes()[:200])
    with pytest.raises(ConversionError, match="readable|damaged"):
        convert(src, "pdf", out_dir=tmp_path / "o", src_fmt="pages")


def test_a_damaged_picture_is_refused_in_words(tmp_path):
    src = tmp_path / "doc.pages"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("preview.jpg", b"\xff\xd8\xff\xe0" + b"junk" * 40)
    with pytest.raises(ConversionError, match="no preview picture|damaged"):
        convert(src, "png", out_dir=tmp_path / "o", src_fmt="pages")


def test_a_preview_that_says_it_is_gigabytes_is_refused_before_it_is_read(tmp_path):
    src = _package(tmp_path, "key")
    raw = bytearray(src.read_bytes())
    for sig, off, name_at in ((b"PK\x01\x02", 24, 46), (b"PK\x03\x04", 22, 30)):
        pos = 0
        while (pos := raw.find(sig, pos)) >= 0:
            if raw[pos + name_at:pos + name_at + 11] == b"preview.jpg":
                raw[pos + off:pos + off + 4] = (0xF0000000).to_bytes(4, "little")
            pos += 4
    src.write_bytes(raw)
    with pytest.raises(ConversionError, match="too big"):
        convert(src, "png", out_dir=tmp_path / "o", src_fmt="key")


def test_a_real_deflate_bomb_stops_at_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(iwork, "MEMBER_LIMIT", 1 << 20)
    src = tmp_path / "doc.numbers"
    with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("preview.jpg", b"\x00" * (3 << 20))  # 3 MB of zeros: a few KB stored
    with pytest.raises(ConversionError, match="too big|unpacks to more"):
        convert(src, "png", out_dir=tmp_path / "o", src_fmt="numbers")
