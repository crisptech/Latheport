"""PowerPoint 97-2003 presentations (.ppt, .pps; a .pot is read as a .ppt) to PDF through officeport (M16 16f): a .ppt
prints one searchable page per shown slide (cost 2 until slides.PPT_MOVED says otherwise; LibreOffice is no longer
used, 16n); a file officeport refuses is refused with a sentence, and a damaged file gives officeport's reason. tests/data/deck.ppt was written by officeport's test builder
(tests/pptmake.py): three 10 x 5.625 inch slides, the second hidden."""

import shutil
from pathlib import Path

import pytest

from latheport import pdfium, registry
from latheport.converters import slides
from latheport.errors import ConversionError
from latheport.pipeline import convert

DECK = Path(__file__).parent / "data" / "deck.ppt"


@pytest.mark.parametrize("kind", ["ppt", "pps"])
def test_ppt_goes_through_officeport(kind):
    route = registry.find_route(kind, "pdf")
    assert [e.func for e in route.edges] == [slides.slides_to_pdf] and not route.missing_engines
    assert route.edges[0].cost == (1 if kind in slides.PPT_MOVED else 2)


@pytest.mark.parametrize("kind", ["ppt", "pps"])
def test_each_shown_ppt_slide_comes_out_as_a_searchable_page(tmp_path, kind):
    src = tmp_path / f"deck.{kind}"
    shutil.copyfile(DECK, src)
    out = convert(src, "pdf", out_dir=tmp_path / "out", src_fmt=kind)
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) == 2
        assert [tuple(round(v) for v in doc[k].get_size()) for k in range(2)] == [(720, 405)] * 2  # the slide size
        text = [doc[k].get_textpage().get_text_range() for k in range(2)]
    assert "Crème brûlée 4.50" in text[0] and "Second slide" in text[1], text
    assert "Hidden" not in "".join(text)


def test_a_ppt_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    import officeport

    def refuse(*a, **k):
        raise officeport.OfficeportError("The presentation cannot be drawn (KeyError)")

    monkeypatch.setattr(officeport, "convert_slides", refuse)
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError) as caught:
        slides.slides_to_pdf(DECK, out, "ppt", "pdf")
    assert str(caught.value) == "Couldn't read this PowerPoint 97-2003 file: the presentation cannot be drawn (KeyError)"
    assert not out.exists()


def test_a_damaged_ppt_gives_officeports_reason(tmp_path):
    src = tmp_path / "deck.ppt"
    src.write_bytes(DECK.read_bytes()[:700])
    with pytest.raises(ConversionError, match="^Couldn't read this PowerPoint 97-2003 file: "):
        convert(src, "pdf", src_fmt="ppt", out_dir=tmp_path / "out")


def test_ppt_is_kept_apart_from_the_package_kinds():
    assert slides.PPT == {"ppt", "pps"} and not slides.PPT & (slides.SLIDES | slides.ODP)
    assert slides.PPT_MOVED == set()  # cost 2: it lost held-out measures to LibreOffice (16f)
