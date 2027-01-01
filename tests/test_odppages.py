"""OpenDocument presentations to PDF through officeport (M16 16e-2): an .odp prints one searchable page per shown
slide, at cost 1 since .odp is in slides.ODP_MOVED (won or tied LibreOffice on every held-out measure); a file
officeport refuses is refused with a sentence, and a damaged file gives officeport's reason (LibreOffice is no longer
used, 16n)."""

import zipfile

import pytest

from latheport import pdfium, registry
from latheport.converters import slides
from latheport.errors import ConversionError
from latheport.pipeline import convert

NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
      'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
      'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
      'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
      'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
      'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
      'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"')


def _frame(text: str) -> str:
    return (f'<draw:frame svg:x="1cm" svg:y="1cm" svg:width="20cm" svg:height="3cm"><draw:text-box><text:p>{text}'
            '</text:p></draw:text-box></draw:frame>')


def _source(tmp_path, texts=("Crème brûlée 4.50", "Second slide"), hidden: int | None = None):
    """An .odp: a 25.4 x 14.29 cm master page and a slide for each text (`hidden` one hidden)."""
    auto = ('<style:style style:name="dp1" style:family="drawing-page"><style:drawing-page-properties '
            'presentation:visibility="hidden"/></style:style>')
    pages = "".join(f'<draw:page draw:name="s{k}" draw:master-page-name="M"{" draw:style-name=" + chr(34) + "dp1" + chr(34) if k == hidden else ""}>'
                    f'{_frame(t)}</draw:page>' for k, t in enumerate(texts))
    path = tmp_path / "deck.odp"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.presentation")
        z.writestr("styles.xml", f'<office:document-styles {NS}><office:styles><style:default-style style:family="graphic">'
                   '<style:text-properties fo:font-family="Arial" fo:font-size="24pt"/></style:default-style></office:styles>'
                   '<office:automatic-styles><style:page-layout style:name="PM1"><style:page-layout-properties '
                   'fo:page-width="25.4cm" fo:page-height="14.287cm"/></style:page-layout></office:automatic-styles>'
                   '<office:master-styles><style:master-page style:name="M" style:page-layout-name="PM1"/>'
                   '</office:master-styles></office:document-styles>')
        z.writestr("content.xml", f'<office:document-content {NS}><office:automatic-styles>{auto}</office:automatic-styles>'
                   f'<office:body><office:presentation>{pages}</office:presentation></office:body></office:document-content>')
    return path


def test_odp_goes_through_officeport():
    route = registry.find_route("odp", "pdf")
    assert [e.func for e in route.edges] == [slides.slides_to_pdf], str(route)
    assert route.edges[0].cost == (1 if "odp" in slides.ODP_MOVED else 2)


def test_each_shown_odp_slide_comes_out_as_a_searchable_page(tmp_path):
    deck = _source(tmp_path, ("Crème brûlée 4.50", "Hidden one", "Second slide"), hidden=1)
    out = convert(deck, "pdf", out_dir=tmp_path / "out", src_fmt="odp")
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) == 2
        assert [tuple(round(v) for v in doc[k].get_size()) for k in range(2)] == [(720, 405)] * 2  # the slide size
        text = [doc[k].get_textpage().get_text_range() for k in range(2)]
    assert "Crème brûlée 4.50" in text[0] and "Second slide" in text[1], text
    assert "Hidden" not in "".join(text)


def test_an_odp_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    import officeport

    def refuse(*a, **k):
        raise officeport.OfficeportError("The presentation cannot be drawn (KeyError)")

    monkeypatch.setattr(officeport, "convert_slides", refuse)
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError) as caught:
        slides.slides_to_pdf(_source(tmp_path), out, "odp", "pdf")
    assert str(caught.value) == "Couldn't read this OpenDocument slides file: the presentation cannot be drawn (KeyError)"
    assert not out.exists()


def test_a_damaged_odp_gives_officeports_reason(tmp_path):
    src = _source(tmp_path)
    src.write_bytes(src.read_bytes()[:300])
    with pytest.raises(ConversionError, match="^Couldn't read this OpenDocument slides file: "):
        convert(src, "pdf", src_fmt="odp", out_dir=tmp_path / "out")


def test_odp_is_kept_apart_from_the_powerpoint_kinds():
    assert slides.ODP == {"odp"} and not slides.ODP & slides.SLIDES
    assert slides.ODP_MOVED == {"odp"}  # moved in 16e-2: won or tied LibreOffice on every held-out measure
