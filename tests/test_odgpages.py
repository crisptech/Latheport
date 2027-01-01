"""OpenDocument drawings to PDF through officeport (M16 16h): an .odg prints one searchable page per drawing page, each
page at its own size (cost 2: LibreOffice Draw writes these files, so its own PDF was the truth and stayed first
until LibreOffice was taken out in 16n). A file officeport refuses is refused with a sentence, and a damaged file
gives officeport's reason."""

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
      'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0"')


def _frame(text: str) -> str:
    return (f'<draw:frame svg:x="1cm" svg:y="1cm" svg:width="12cm" svg:height="3cm"><draw:text-box><text:p>{text}'
            '</text:p></draw:text-box></draw:frame>')


def _source(tmp_path):
    """An .odg of two pages of different sizes (A5 landscape and a 10 x 20 cm one)."""
    pages = (f'<draw:page draw:name="one" draw:master-page-name="A">{_frame("Crème brûlée 4.50")}</draw:page>'
             f'<draw:page draw:name="two" draw:master-page-name="B">{_frame("Second page")}</draw:page>')
    path = tmp_path / "plan.odg"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.graphics")
        z.writestr("styles.xml", f'<office:document-styles {NS}><office:styles><style:default-style style:family="graphic">'
                   '<style:text-properties fo:font-family="Arial" fo:font-size="18pt"/></style:default-style></office:styles>'
                   '<office:automatic-styles><style:page-layout style:name="PA"><style:page-layout-properties '
                   'fo:page-width="21cm" fo:page-height="14.8cm"/></style:page-layout>'
                   '<style:page-layout style:name="PB"><style:page-layout-properties fo:page-width="10cm" '
                   'fo:page-height="20cm"/></style:page-layout></office:automatic-styles>'
                   '<office:master-styles><style:master-page style:name="A" style:page-layout-name="PA"/>'
                   '<style:master-page style:name="B" style:page-layout-name="PB"/></office:master-styles>'
                   '</office:document-styles>')
        z.writestr("content.xml", f'<office:document-content {NS}><office:automatic-styles/>'
                   f'<office:body><office:drawing>{pages}</office:drawing></office:body></office:document-content>')
    return path


def _funcs(src, dst):
    return [e.func for e in registry.find_route(src, dst).edges]


def test_odg_goes_through_officeport():
    assert _funcs("odg", "pdf") == [slides.slides_to_pdf]
    assert registry.find_route("odg", "pdf").edges[0].cost == 2


def test_odg_to_png_and_svg_go_on_through_officeports_pdf():
    assert _funcs("odg", "png")[0] is slides.slides_to_pdf  # on through the PDF's pages
    assert _funcs("odg", "svg")[0] is slides.slides_to_pdf


def test_each_odg_page_comes_out_as_a_searchable_page_at_its_own_size(tmp_path):
    out = convert(_source(tmp_path), "pdf", out_dir=tmp_path / "out", src_fmt="odg")
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) == 2
        sizes = [tuple(round(v) for v in doc[k].get_size()) for k in range(2)]
        text = [doc[k].get_textpage().get_text_range() for k in range(2)]
    assert sizes == [(595, 420), (283, 567)], sizes
    assert "Crème brûlée 4.50" in text[0] and "Second page" in text[1], text


def test_an_odg_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    import officeport

    def refuse(*a, **k):
        raise officeport.OfficeportError("The presentation cannot be drawn (KeyError)")

    monkeypatch.setattr(officeport, "convert_slides", refuse)
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError) as caught:
        slides.slides_to_pdf(_source(tmp_path), out, "odg", "pdf")
    assert str(caught.value) == "Couldn't read this OpenDocument drawing file: the presentation cannot be drawn (KeyError)"
    assert not out.exists()


def test_a_damaged_odg_gives_officeports_reason(tmp_path):
    src = _source(tmp_path)
    src.write_bytes(src.read_bytes()[:300])
    with pytest.raises(ConversionError, match="^Couldn't read this OpenDocument drawing file: "):
        convert(src, "pdf", src_fmt="odg", out_dir=tmp_path / "out")


def test_odg_is_kept_apart_and_not_moved():
    assert slides.ODG == {"odg"} and not slides.ODG & (slides.SLIDES | slides.ODP)
    assert slides.ODG_MOVED == set()  # LibreOffice Draw writes these: its PDF is the truth, so it can only be matched
