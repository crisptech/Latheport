"""Visio drawings to PDF through officeport (M16 16g): a .vsdx prints one searchable page per foreground page, each
page at its own size with its background page behind (cost 2: it wins the one held-out drawing with Visio's own PDF
but loses to LibreOffice on Visio's previews of 38 more, so LibreOffice stayed first until it was taken out in 16n).
Before, a .vsdx had no route at all without LibreOffice. A file officeport refuses is refused with a sentence, and a
damaged file gives officeport's reason."""

import zipfile

import pytest

from latheport import pdfium, registry
from latheport.converters import slides
from latheport.errors import ConversionError
from latheport.pipeline import convert

NS = ("xmlns='http://schemas.microsoft.com/office/visio/2012/main' "
      "xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'")
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
VR = "http://schemas.microsoft.com/visio/2010/relationships"


def _shape(sid: int, text: str) -> str:
    cells = "".join(f"<Cell N='{k}' V='{v}'/>" for k, v in
                    (("PinX", 3), ("PinY", 4), ("Width", 4), ("Height", 1), ("LocPinX", 2), ("LocPinY", 0.5),
                     ("FillForegnd", "#ffcc00"), ("LineColor", "#000000")))
    geometry = ("<Section N='Geometry' IX='0'>" + "".join(
        f"<Row T='{t}' IX='{i}'><Cell N='X' V='{x}'/><Cell N='Y' V='{y}'/></Row>"
        for i, (t, x, y) in enumerate((("MoveTo", 0, 0), ("LineTo", 4, 0), ("LineTo", 4, 1), ("LineTo", 0, 1),
                                       ("LineTo", 0, 0)), 1)) + "</Section>")
    return f"<Shape ID='{sid}' Type='Shape'>{cells}{geometry}<Text>{text}</Text></Shape>"


def _source(tmp_path):
    """A .vsdx with a background page and two foreground pages of different sizes (letter, then A5 landscape)."""
    pages = ((("ID", "1"), ("Name", "Back"), ("Background", "1")), (("ID", "2"), ("Name", "One"), ("BackPage", "1")),
             (("ID", "3"), ("Name", "Two")))
    sizes = ((8.5, 11), (8.5, 11), (8.2677, 5.8268))
    texts = ("Behind every page", "Crème brûlée 4.50", "Second page")
    path = tmp_path / "plan.vsdx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>"
                   "<Override PartName='/visio/document.xml' ContentType='application/vnd.ms-visio.drawing.main+xml'/></Types>")
        z.writestr("_rels/.rels", f"<Relationships xmlns='{RELS}'><Relationship Id='rId1' Type='http://schemas."
                   "openxmlformats.org/officeDocument/2006/relationships/document' Target='visio/document.xml'/></Relationships>")
        z.writestr("visio/_rels/document.xml.rels", f"<Relationships xmlns='{RELS}'><Relationship Id='rId1' "
                   f"Type='{VR}/pages' Target='pages/pages.xml'/></Relationships>")
        z.writestr("visio/document.xml", f"<VisioDocument {NS}><StyleSheets><StyleSheet ID='0'><Cell N='LineWeight' "
                   "V='0.01'/><Cell N='LinePattern' V='1'/><Cell N='FillPattern' V='1'/><Section N='Character'><Row IX='0'>"
                   "<Cell N='Font' V='Arial'/><Cell N='Size' V='0.25'/></Row></Section></StyleSheet></StyleSheets>"
                   "</VisioDocument>")
        z.writestr("visio/pages/pages.xml", f"<Pages {NS}>" + "".join(
            "<Page " + " ".join(f"{k}='{v}'" for k, v in attrs) + f"><PageSheet><Cell N='PageWidth' V='{w}'/>"
            f"<Cell N='PageHeight' V='{h}'/></PageSheet><Rel r:id='rId{n}'/></Page>"
            for n, (attrs, (w, h)) in enumerate(zip(pages, sizes, strict=True), 1)) + "</Pages>")
        z.writestr("visio/pages/_rels/pages.xml.rels", f"<Relationships xmlns='{RELS}'>" + "".join(
            f"<Relationship Id='rId{n}' Type='{VR}/page' Target='page{n}.xml'/>" for n in (1, 2, 3)) + "</Relationships>")
        for n, text in enumerate(texts, 1):
            z.writestr(f"visio/pages/page{n}.xml", f"<PageContents {NS}><Shapes>{_shape(n, text)}</Shapes></PageContents>")
    return path


def _funcs(src, dst):
    return [e.func for e in registry.find_route(src, dst).edges]


def test_vsdx_goes_through_officeport():
    assert _funcs("vsdx", "pdf") == [slides.slides_to_pdf]
    assert registry.find_route("vsdx", "pdf").edges[0].cost == 2
    assert _funcs("vsdx", "png")[0] is slides.slides_to_pdf  # on through the PDF's pages


def test_each_vsdx_page_comes_out_searchable_at_its_own_size_with_its_background(tmp_path):
    out = convert(_source(tmp_path), "pdf", out_dir=tmp_path / "out", src_fmt="vsdx")
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) == 2  # the background page prints only behind the page that shows it
        sizes = [tuple(round(v) for v in doc[k].get_size()) for k in range(2)]
        text = [doc[k].get_textpage().get_text_range() for k in range(2)]
    assert sizes == [(612, 792), (595, 420)], sizes
    assert "Behind every page" in text[0] and "Crème brûlée 4.50" in text[0], text
    assert "Second page" in text[1] and "Behind" not in text[1], text


def test_a_vsdx_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    import officeport

    def refuse(*a, **k):
        raise officeport.OfficeportError("The presentation cannot be drawn (KeyError)")

    monkeypatch.setattr(officeport, "convert_slides", refuse)
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError) as caught:
        slides.slides_to_pdf(_source(tmp_path), out, "vsdx", "pdf")
    assert str(caught.value) == "Couldn't read this Visio file: the presentation cannot be drawn (KeyError)"
    assert not out.exists()


def test_a_damaged_vsdx_gives_officeports_reason(tmp_path):
    src = _source(tmp_path)
    src.write_bytes(src.read_bytes()[:300])
    with pytest.raises(ConversionError, match="^Couldn't read this Visio file: "):
        convert(src, "pdf", src_fmt="vsdx", out_dir=tmp_path / "out")


def test_vsdx_is_kept_apart_and_not_moved():
    assert slides.VSDX == {"vsdx"} and not slides.VSDX & (slides.SLIDES | slides.ODP | slides.ODG | slides.PPT)
    assert slides.VSDX_MOVED == set()  # Visio's previews of the held-out drawings favoured LibreOffice: cost 2
