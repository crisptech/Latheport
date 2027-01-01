"""Text on pictures and videos in scripts the bundled fonts lack: Arabic, Hebrew, Hindi, Thai, Chinese, Japanese, emoji."""

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from latheport import options, overlay

typeport = pytest.importorskip("typeport")
needs = pytest.mark.skipif(not all(typeport.find_font(f) for f in ("Nirmala UI", "Leelawadee UI", "Segoe UI", "Microsoft YaHei")),
                           reason="needs Windows' fonts")


def layer(text: str, size=(900, 300), **box) -> np.ndarray:
    made = overlay.text_layer(size, [options.check_box({"text": text, "edge": "none", "size": 0.2, **box})])
    return np.asarray(made)[..., 3]


def ink(a: np.ndarray) -> tuple[int, int, int, int]:
    """Left, top, right, bottom of what is drawn."""
    ys, xs = np.nonzero(a > 40)
    return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1


@pytest.mark.parametrize("name", list(overlay.FONT_FILES))
@pytest.mark.parametrize("stroke", [0, 3])
def test_what_a_bundled_font_has_is_drawn_as_pillow_does(name, stroke):
    plain = ImageFont.truetype(str(overlay.FONT_DIR / overlay.FONT_FILES[name]), 40)
    if name == "serif":
        plain.set_variation_by_axes([600])
    out = []
    for f in (plain, overlay.font(name, 40)):
        im = Image.new("L", (500, 120))
        draw = ImageDraw.Draw(im)
        draw.multiline_text((250.4, 60.3), "Naïve café “quotes”\nfi AV 2026", font=f, fill=255, anchor="mm", align="center", stroke_width=stroke)
        out.append((im.tobytes(), draw.textlength("Naïve café", font=f), draw.textbbox((3, 4), "Naïve", font=f, anchor="rd")))
    assert out[0] == out[1] and max(out[0][0]) == 255


@needs
@pytest.mark.parametrize("a,b", [("क", "ख"), ("ก", "ข"), ("ש", "ם"), ("ع", "م"), ("日", "本"), ("한", "글"), ("😀", "🚀")])
@pytest.mark.parametrize("name", ["sans", "serif"])
def test_letters_the_bundled_fonts_lack_are_drawn_and_not_boxes(a, b, name):
    assert not np.array_equal(layer(a, font=name), layer(b, font=name))
    assert ink(layer(a, font=name)) != ink(layer("\U000f1234", font=name))  # the box for a character no font has


@needs
def test_marks_that_only_say_how_to_draw_are_not_drawn():
    assert np.array_equal(layer("❤\ufe0f"), layer("❤")) and np.array_equal(layer("\u200fשלום\u200e"), layer("שלום"))
    assert not np.array_equal(layer("می\u200cخ"), layer("میخ"))  # but it does keep the letters apart
    assert np.array_equal(layer("ab\u200cไทย"), layer("abไทย"))
    assert np.array_equal(layer("日\u200e本\u2060"), layer("日本"))


@needs
def test_arabic_letters_join_and_text_runs_from_the_right():
    assert np.array_equal(layer("سلام"), layer("\ufeb3\ufefc\ufee1"))
    f = overlay.font("sans", 40)
    for text in ("שלום (abc) 12.5", "12.5 שלום", overlay.RLM + "abc שלום"):
        shown = [(what if face is None else "אב", width) for face, what, width, _places in f._parts(text)]
        assert shown[-1][0].strip() == ("אב" if text[0] == "ש" else "12.5" if text[0] == "1" else "abc"), shown
    assert "".join(what for face, what, *_ in f._parts("שלום (abc) 12.5") if face is None) == "12.5 (abc) "
    assert f.getlength(overlay.RLM + "abc") == f.getlength("abc")


@needs
def test_hindi_is_shaped():
    f = overlay.font("sans", 100)
    (_face, glyphs, width, places), = f._parts("क्षि")
    assert len(glyphs) == 2 and places[0][0] < places[1][0] <= width  # four characters: a sign drawn first, and one joined letter
    assert f.getlength("क्षि") == width < sum(f.getlength(ch) for ch in "कषि")


@needs
@pytest.mark.parametrize("text", ["ที่นี่ น้ำ", "Mixed ไทย abc", "שלום עולם", "吾輩は猫である"])
@pytest.mark.parametrize("edge", ["none", "outline"])
def test_the_box_to_click_is_where_the_text_is_drawn(text, edge):
    box = options.check_box({"text": text, "size": 0.2, "x": 0.43, "y": 0.4, "edge": edge})
    left, top, right, bottom = ink(np.asarray(overlay.text_layer((900, 300), [box]))[..., 3])
    (x0, y0, x1, y1), = overlay.text_bounds((900, 300), [box])
    assert abs(x0 - left) <= 6 and abs(x1 - right) <= 6 and abs(y0 - top) <= 3 and abs(y1 - bottom) <= 3
    assert abs((left + right) / 2 - 0.43 * 900) <= 5


@needs
def test_glyphs_stand_where_the_engine_puts_them_in_a_bold_face():
    f = overlay.font("sans", 100)
    for text in ("ക്ഷ്മ", "कें", "क्षि", "မြန်မာ"):
        (face, _glyphs, width, places), = f._parts(text)
        got = face.shape_script(text)
        k = 100 / face.units_per_em
        x = [sum(g[1] for g in got[:i]) for i in range(len(got))]
        assert places == [(pytest.approx((a + g[2]) * k), pytest.approx(g[3] * k)) for a, g in zip(x, got, strict=True)]
        assert any(up for _right, up in places) or text != "ക്ഷ്മ"  # its last letter hangs from the one before
        assert width == pytest.approx(sum(g[1] for g in got) * k) and "Bold" in face.full_name


@needs
def test_an_outline_goes_round_every_letter():
    f = overlay.font("sans", 60)
    for text in ("ไทยที่", "ab ไทย"):  # the outline covers all of the letters, and of the outline of the letter before
        letters, outline = Image.new("L", (400, 120)), Image.new("L", (400, 120))
        ImageDraw.Draw(letters).text((30, 80), text, font=f, fill=255, anchor="ls")
        ImageDraw.Draw(outline).text((30, 80), text, font=f, fill=255, anchor="ls", stroke_width=5)
        assert (np.asarray(outline, int) >= np.asarray(letters, int) - 2).all()
        assert ink(np.asarray(outline))[0] == pytest.approx(ink(np.asarray(letters))[0] - 5, abs=1)
    plain, wide = f.getbbox("ไทย", anchor="ls"), f.getbbox("ไทย", anchor="ls", stroke_width=5)
    assert [round(b - a) for a, b in zip(plain, wide, strict=True)] == pytest.approx([-5, -5, 5, 5], abs=1)
    assert f.getbbox("ไทย", anchor="rs")[2] <= 1 and f.getbbox("ไทย", anchor="ls")[0] >= -1
    assert f.getbbox("ไทย", anchor="ld")[3] <= 1 < f.getbbox("ไทย", anchor="la")[3] and f.getbbox("ไทย", anchor="la")[1] >= -1


@needs
@pytest.mark.parametrize("text", ["การตัดบรรทัดต้องใช้พจนานุกรมช่วยในการแบ่งคำให้ถูกต้องตามความหมายของประโยค", "吾輩は猫である。名前はまだ無い。どこで生れたかとんと見当がつかぬ。"])
def test_text_written_without_spaces_wraps(text):
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    f, lines = overlay._fit(draw, text, "sans", 40, 700)
    assert 1 < len(lines) <= 3 and "".join(lines) == text and all(draw.textlength(ln, font=f) <= 700 for ln in lines)
    assert not any(ln[0] in "。、็่้ิีาะ" for ln in lines)
    assert f.size >= 28  # one line of it would have needed letters half as tall


@needs
def test_lines_of_arabic_all_read_from_the_right():
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    lines = overlay._wrap(draw, "مرحبا بالعالم Latheport 2026", overlay.font("sans", 40), 320)
    assert len(lines) == 2 and all(ln.startswith(overlay.RLM) for ln in lines)
    assert overlay._wrap(draw, "Latheport مرحبا", overlay.font("sans", 40), 2600) == ["Latheport مرحبا"]


@needs
def test_a_watermark_in_hebrew_sits_in_its_corner():
    for corner in ("top-left", "bottom-right"):
        a = np.asarray(overlay.watermark_layer((900, 500), "© שלום 2026", corner))[..., 3]
        left, top, right, bottom = ink(a)
        assert (left < 30 and top < 30) if corner == "top-left" else (right > 870 and bottom > 465)


def test_without_the_engine_a_title_is_still_drawn(monkeypatch):
    monkeypatch.setattr(overlay, "_system_fonts", lambda *_a: (None, None))
    overlay.font.cache_clear()
    assert layer("ไทย abc").any()
    overlay.font.cache_clear()
