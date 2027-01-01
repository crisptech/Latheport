import json
import zipfile

import numpy as np
import pymupdf
import pytest
import yaml
from PIL import Image

from latheport.assurance import Report
from latheport.errors import ConversionError
from latheport.pipeline import convert, extract

from .conftest import needs

# ---- images


@pytest.mark.parametrize("fmt", ["jpg", "webp", "gif", "bmp", "tiff", "ico", "tga", "heic", "avif",
                                 "ppm", "jp2", "qoi", "dds", "icns", "pcx"])
def test_image_formats(png, fmt):
    out = convert(png, fmt)
    assert out.suffix == f".{fmt}"
    with Image.open(out) as img:
        img.load()
        assert img.width > 0


def test_a_big_heic_gives_up_some_quality_to_open_again(tmp_path):
    """Past about 16 MB of coded picture libde265, the decoder in pillow-heif and many apps, can't open what x265 wrote."""
    np = pytest.importorskip("numpy")
    pillow_heif = pytest.importorskip("pillow_heif")
    src = tmp_path / "detail.png"
    Image.fromarray(np.random.default_rng(1).integers(0, 256, (3450, 3450, 3), dtype=np.uint8)).save(src)
    report = Report()
    out = convert(src, "heic", out_dir=tmp_path, report=report)
    assert len(pillow_heif.open_heif(out).data) == 3450 * 3450 * 3
    assert not report.warnings, report.lines()
    assert any("Quality lowered to" in n for n in report.notes), report.lines()


def test_heic_is_read_through_pixport(heic, pixport_heif, tmp_path, monkeypatch):
    """HEIC is decoded by pixport-native's own HEVC decoder (pillow-heif only writes it): the conversion goes through
    pixport's reader and gives pillow-heif's picture, but for the colours: pillow-heif repeats each over 2 x 2 pixels,
    pixport looks them up between their samples, so they differ only where colours change."""
    import numpy as np
    import pillow_heif
    calls = []
    real = pixport_heif.decode_parts
    monkeypatch.setattr(pixport_heif, "decode_parts", lambda data, bits=0: calls.append(len(data)) or real(data, bits))
    out = convert(heic, "png", out_dir=tmp_path)
    assert calls, "the HEIC wasn't read by pixport"
    ref = np.asarray(pillow_heif.open_heif(heic).to_pillow().convert("RGB"), dtype=np.int16)
    with Image.open(out) as img:
        got = np.asarray(img.convert("RGB"), dtype=np.int16)
    assert got.shape == ref.shape
    # the picture the heic fixture encoded: pixport's is nearer to it than pillow-heif's, and the light is the same
    y, x = np.mgrid[0:96, 0:144].astype(np.float32)
    made = np.stack([128 + 90 * np.sin(x / 11), 128 + 80 * np.cos(y / 9), 128 + 60 * np.sin((x + y) / 17)], -1).astype(np.uint8)
    off = lambda a: np.abs(a - made.astype(np.int16)).mean()
    luma = lambda a: a @ np.array([0.2126, 0.7152, 0.0722])
    assert off(got) < 0.8 * off(ref) and np.abs(luma(got) - luma(ref)).max() <= 3, (off(got), off(ref))


def test_jpg_flattens_alpha_on_white(png):
    with Image.open(convert(png, "jpg")) as img:
        assert img.mode == "RGB"
        r, g, b = img.getpixel((5, 5))
        assert min(r, g, b) > 240


def test_animated_gif_to_webp_keeps_frames(tmp_path):
    frames = [Image.new("RGB", (40, 40), c) for c in ("red", "green", "blue")]
    gif = tmp_path / "anim.gif"
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=80, loop=0)
    with Image.open(convert(gif, "webp")) as img:
        assert img.n_frames == 3


def test_image_to_pdf_and_back(png):
    pdf = convert(png, "pdf")
    with pymupdf.open(pdf) as doc:
        assert doc.page_count == 1
    back = convert(pdf, "png")
    assert back.suffix == ".png" and back.is_file()


def test_multipage_pdf_to_images_folder(tmp_path):
    pdf = tmp_path / "doc.pdf"
    doc = pymupdf.open()
    for i in range(3):
        doc.new_page().insert_text((72, 72), f"page {i}")
    doc.save(pdf)
    out = convert(pdf, "jpg")
    assert out.is_dir()
    assert sorted(p.name for p in out.iterdir()) == ["page-1.jpg", "page-2.jpg", "page-3.jpg"]


def test_svg_to_png(tmp_path):
    svg = tmp_path / "logo.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="64" height="32">'
                   '<rect width="64" height="32" fill="#f00"/></svg>')
    with Image.open(convert(svg, "png")) as img:
        assert img.size == (1024, 512)  # small vectors are rendered crisp


# ---- text & pdf

def test_markdown_to_pdf_has_text(tmp_path):
    md = tmp_path / "notes.md"
    md.write_text("# Hello\n\nLatheport *works*.\n", encoding="utf-8")
    with pymupdf.open(convert(md, "pdf")) as doc:
        assert "Latheport works" in doc[0].get_text()


def test_txt_to_pdf_and_pdf_to_txt(tmp_path):
    txt = tmp_path / "plain.txt"
    txt.write_text("line one\nline two <not a tag>\n", encoding="utf-8")
    pdf = convert(txt, "pdf")
    assert "<not a tag>" in convert(pdf, "txt").read_text(encoding="utf-8")


# ---- data

RECORDS = [{"name": "Ada", "age": 36, "langs": {"main": "math"}}, {"name": "Linus", "age": 28}]


def test_json_yaml_toml_roundtrip(tmp_path):
    src = tmp_path / "people.json"
    src.write_text(json.dumps({"people": RECORDS}), encoding="utf-8")
    y = convert(src, "yaml")
    assert yaml.safe_load(y.read_text(encoding="utf-8"))["people"][0]["name"] == "Ada"
    t = convert(y, "toml")
    back = convert(t, "json", out_dir=tmp_path / "back")
    assert json.loads(back.read_text(encoding="utf-8")) == {"people": RECORDS}


def test_json_to_csv_flattens(tmp_path):
    src = tmp_path / "people.json"
    src.write_text(json.dumps(RECORDS), encoding="utf-8")
    out = convert(src, "csv")
    assert out.read_bytes().startswith(b"\xef\xbb\xbf")  # Excel shows accents only with the BOM
    lines = out.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "name,age,langs.main"
    assert lines[2] == "Linus,28,"


def test_csv_xlsx_roundtrip(tmp_path):
    src = tmp_path / "t.csv"
    src.write_text("a;b\n1;x\n2;y\n", encoding="utf-8")  # semicolon delimiter is sniffed
    xlsx = convert(src, "xlsx")
    data = json.loads(convert(xlsx, "json").read_text(encoding="utf-8"))
    assert data == [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}] or data == [{"a": "1", "b": "x"}, {"a": "2", "b": "y"}]


def test_xml_and_ini(tmp_path):
    src = tmp_path / "cfg.xml"
    src.write_text('<config version="2"><server host="a" /><server host="b" /><name>x</name></config>')
    data = json.loads(convert(src, "json").read_text(encoding="utf-8"))
    assert data == {"config": {"@version": "2", "server": [{"@host": "a"}, {"@host": "b"}], "name": "x"}}
    ini = tmp_path / "app.ini"
    ini.write_text("[db]\nhost = localhost\nport = 5432\n")
    assert yaml.safe_load(convert(ini, "yaml").read_text())["db"]["port"] == "5432"


# ---- fonts

def _make_ttf(path):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((100, 0))
    pen.lineTo((500, 700))
    pen.lineTo((900, 0))
    pen.closePath()
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "A": pen.glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "A": (1000, 100)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Test", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.save(str(path))


def test_font_roundtrip(tmp_path):
    from fontTools.ttLib import TTFont
    ttf = tmp_path / "t.ttf"
    _make_ttf(ttf)
    woff2 = convert(ttf, "woff2")
    assert TTFont(woff2).flavor == "woff2"
    back = convert(woff2, "ttf", out_dir=tmp_path / "back")
    assert "A" in TTFont(back).getGlyphOrder()


# ---- archives

@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "project"
    (root / "sub").mkdir(parents=True)
    (root / "readme.txt").write_text("hi")
    (root / "sub" / "data.bin").write_bytes(bytes(range(256)) * 50)
    return root


def _same_tree(a, b):
    files = lambda r: {p.relative_to(r).as_posix(): p.read_bytes() for p in r.rglob("*") if p.is_file()}
    return files(a) == files(b)


@pytest.mark.parametrize("fmt", ["zip", "7z", "tar", "tar.gz", "tar.bz2", "tar.xz"])
def test_folder_compress_extract_roundtrip(tree, tmp_path, fmt):
    archive = convert(tree, fmt)
    assert archive.name == f"project.{fmt}"
    out = extract(archive, tmp_path / f"out-{fmt}")
    assert out.name == "project"  # single top folder isn't double-nested
    assert _same_tree(tree, out)


@pytest.mark.parametrize("fmt", ["gz", "bz2", "xz", "zip"])
def test_single_file_compress(png, tmp_path, fmt):
    archive = convert(png, fmt)
    if fmt != "zip":
        assert archive.name == f"pic.png.{fmt}"
    out = extract(archive, tmp_path / "x")
    assert out.read_bytes() == png.read_bytes()


def test_repack_zip_to_7z(tree, tmp_path):
    seven = convert(convert(tree, "zip"), "7z")
    assert _same_tree(tree, extract(seven, tmp_path / "x"))


def test_zip_slip_blocked(tmp_path):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../../escaped.txt", "nope")
        zf.writestr("ok.txt", "fine")
    out = extract(evil, tmp_path / "dest")
    assert not (tmp_path / "escaped.txt").exists()
    assert (out / "ok.txt").exists() or out.name == "ok.txt"


# ---- engines (skipped when not installed)

@needs("ffmpeg")
def test_audio_and_video(tmp_path):
    from latheport import engines
    ff = engines.find("ffmpeg")
    wav, mp4 = tmp_path / "tone.wav", tmp_path / "clip.mp4"
    engines.run([ff, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(wav)])
    engines.run([ff, "-y", "-f", "lavfi", "-i", "testsrc=size=161x91:rate=10:duration=1",
                 "-f", "lavfi", "-i", "sine=duration=1", "-shortest", "-pix_fmt", "yuv444p", str(mp4)])
    assert convert(wav, "mp3").stat().st_size > 1000
    assert convert(wav, "flac").stat().st_size > 1000
    assert convert(mp4, "mov").stat().st_size > 1000    # odd 161x91 gets evened out for yuv420p
    assert convert(mp4, "webm").stat().st_size > 1000
    assert convert(mp4, "mp3").stat().st_size > 1000    # audio track extraction
    gif = convert(mp4, "gif")
    with Image.open(gif) as img:
        assert img.n_frames > 1
    assert convert(gif, "mp4", out_dir=tmp_path / "back").stat().st_size > 1000
    silent = tmp_path / "silent.mp4"
    engines.run([ff, "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:duration=1", "-pix_fmt", "yuv420p", str(silent)])
    with pytest.raises(ConversionError, match="has no audio track"):
        convert(silent, "mp3")


def test_office_documents(tmp_path):
    txt = tmp_path / "letter.txt"
    txt.write_text("Dear reader,\nthis came from a text file.\n", encoding="utf-8")
    odt = convert(txt, "odt")
    with pymupdf.open(convert(odt, "pdf")) as doc:
        assert "came from a text file" in doc[0].get_text()
    with pymupdf.open(convert(txt, "pdf", out_dir=tmp_path / "direct")) as doc:  # 16n: officeport, line by line
        assert doc[0].get_text().splitlines()[:2] == ["Dear reader,", "this came from a text file."]


def test_markdown_word_roundtrip(tmp_path):
    md = tmp_path / "r.md"
    md.write_text("# Report\n\nBody *text*.\n\n- one\n- two\n", encoding="utf-8")
    docx = convert(md, "docx")
    with zipfile.ZipFile(docx) as zf:
        assert "Body " in zf.read("word/document.xml").decode()
    back = convert(docx, "md", out_dir=tmp_path / "back").read_text(encoding="utf-8")
    assert "# Report" in back and "*text*" in back and "- one" in back


def test_html_to_markdown(tmp_path):
    page = tmp_path / "p.html"
    page.write_text("<html><head><style>x{}</style></head><body><h2>Hi</h2>"
                    "<p>A <a href='https://example.com'>link</a></p></body></html>", encoding="utf-8")
    md = convert(page, "md").read_text(encoding="utf-8")
    assert md.startswith("## Hi") and "[link](https://example.com)" in md and "x{}" not in md


@pytest.mark.parametrize("fmt", ["md", "org", "rst", "wiki", "adoc", "tex", "typ", "dbk", "textile", "man"])
def test_pdf_to_markup_keeps_the_text(tmp_path, fmt):
    """A PDF rebuilt as editable text on the way to markup: routes through ODT used to come out empty.
    The text of both pages must arrive (a markup file with pictures comes back as a folder)."""
    from latheport import Report

    from .samples import Samples
    report = Report()  # the window's way: the route is chosen with what this PDF holds
    out = convert(Samples(tmp_path / "s")("pdf"), fmt, out_dir=tmp_path / "out", report=report)
    if out.is_dir():
        assert (out / "images").is_dir()
        out = next(out.glob(f"*.{fmt}"))
    text = out.read_text(encoding="utf-8")
    assert "page 1" in text and "page 2" in text


@needs("ffmpeg")
@pytest.mark.parametrize("size", [(4, 4), (8, 40), (17, 12)])
def test_tiny_pictures_make_an_ogv_that_plays(tmp_path, size):
    """FFmpeg can't read back Theora under 18 pixels a side, so it wrote OGV files that no player
    opened: small pictures are enlarged (keeping their shape) and the report says why."""
    from latheport import Report, assurance
    src = tmp_path / "tiny.png"
    Image.new("RGB", size, (200, 30, 30)).save(src)
    report = Report()
    out = convert(src, "ogv", out_dir=tmp_path / "out", report=report)
    facts = assurance.inspect(out, "ogv")  # raises when FFmpeg can't open the result
    assert min(facts["width"], facts["height"]) >= 18
    assert facts["width"] / facts["height"] == pytest.approx(size[0] / size[1], rel=0.15)
    assert not report.warnings, report.lines()
    assert any("18 pixels" in n for n in report.notes)


def _grain(h, w, c=3, seed=4):
    import numpy as np
    y, x = np.mgrid[0:h, 0:w]
    a = np.stack([np.sin(x / 40 + k) * 60 + np.cos(y / 31) * 50 + 128 for k in range(c)], -1)
    return Image.fromarray(np.clip(a + np.random.default_rng(seed).normal(0, 3, a.shape), 0, 255).astype(np.uint8))


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L", "LA"])
def test_a_png_keeps_every_pixel_and_the_photos_details(tmp_path, monkeypatch, mode):
    import numpy as np

    from latheport.converters import images
    img = _grain(120, 170, 4).convert(mode)
    exif = Image.Exif()
    exif[0x010F] = "Camera Co"
    more = {"exif": exif.tobytes(), "icc_profile": b"a profile", "dpi": (300, 300)}
    used = []
    real = images._own_png
    monkeypatch.setattr(images, "_own_png", lambda *a: used.append(real(*a)) or used[-1])
    images.save_image(img, tmp_path / "a.png", "png", info=more)
    with Image.open(tmp_path / "a.png") as got:
        assert (np.asarray(got.convert("RGBA")) == np.asarray(img.convert("RGBA"))).all()
        assert got.getexif()[0x010F] == "Camera Co" and got.info["icc_profile"] == b"a profile"
        assert round(got.info["dpi"][0]) == 300
    monkeypatch.setattr(images, "_own_png", lambda *a: False)  # Pillow's way, as before
    images.save_image(img, tmp_path / "b.png", "png", info=more)
    if used == [True]:
        assert (tmp_path / "a.png").stat().st_size < (tmp_path / "b.png").stat().st_size * 1.03


def test_a_tiff_is_packed_the_way_that_suits_it(tmp_path):
    import numpy as np

    from latheport.converters import images
    photo = _grain(300, 400)
    flat = np.zeros((300, 400, 3), np.uint8) + 255
    flat[::9, ::2] = 0
    exif = Image.Exif()
    exif[0x010F] = "Camera Co"
    for img, way in ((photo, 2), (Image.fromarray(flat), 1)):
        for info in ({}, {"exif": exif.tobytes(), "icc_profile": b"a profile"}):
            images.save_image(img, tmp_path / "a.tiff", "tiff", info=info)
            with Image.open(tmp_path / "a.tiff") as got:
                assert (np.asarray(got) == np.asarray(img)).all() and got.tag_v2.get(317, 1) == way
                assert not info or (got.getexif()[0x010F], got.info["icc_profile"]) == ("Camera Co", b"a profile")
    img = photo
    img.save(tmp_path / "plain.tiff", compression="tiff_lzw")
    images.save_image(img, tmp_path / "a.tiff", "tiff")
    assert (tmp_path / "a.tiff").stat().st_size < (tmp_path / "plain.tiff").stat().st_size * 0.85


def test_a_webp_that_would_be_encoded_again_and_again_is_made_the_fast_way(tmp_path, monkeypatch):
    """libwebp starts over while its first part is over 512 KB, which takes a large grainy picture 23 s instead of 3."""
    from latheport.converters import images
    y, x = np.mgrid[:1000, :1000]
    tile = 128 + 60 * np.sin(x / 90) + 40 * np.sin(y / 70) + np.random.default_rng(1).normal(0, 8, (1000, 1000))
    grain = Image.fromarray(np.tile(tile.clip(0, 255).astype(np.uint8)[..., None].repeat(3, 2), (5, 5, 1)))
    plain = Image.new("RGB", grain.size, (90, 120, 200))
    assert images._webp_overflows(grain, 92) and not images._webp_overflows(plain, 92)
    assert not images._webp_overflows(grain, 30)  # few bits, small first part
    assert not images._webp_overflows(grain.crop((0, 0, 5000, 2000)), 92)
    half = plain.copy()
    half.paste(grain.crop((0, 0, 5000, 1500)), (0, 0))
    assert not images._webp_overflows(half, 92)  # all of the picture is looked at, not its top
    seen = []
    monkeypatch.setattr(Image.Image, "save", lambda self, dst, kind, **o: seen.append((kind, o.get("method"))))
    monkeypatch.setattr(images, "_webp_overflows", lambda img, quality: img is grain and quality in (90, 92))
    for img, fmt, frames in ((grain, "webp", None), (plain, "webp", None), (grain, "webp", [grain, grain]), (grain, "jpg", None)):
        images.save_image(img, tmp_path / "a", fmt, frames)
    assert seen == [("WEBP", 2), ("WEBP", 6), ("WEBP", 6), ("JPEG", None)]
