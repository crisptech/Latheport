"""Presentations written as OpenDocument presentations through officeport (M16 16i): pptx, pptm, potx, ppsx, ppt,
pps, vsdx and odg to .odp (cost 2: the kinds are not in slides.ODP_WRITTEN_MOVED, so LibreOffice stayed first until
it was taken out in 16n); a file officeport refuses is refused with a sentence, an officeport that can't load says so,
and a damaged file gives officeport's reason. Before 16i these pairs had no route without LibreOffice."""

import sys
import zipfile
from xml.etree import ElementTree as ET

import pytest

from latheport import registry
from latheport.converters import slides
from latheport.errors import ConversionError, NoRouteError
from latheport.pipeline import convert
from tests.test_slidepages import _shape, _source

TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
DRAW = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"


@pytest.mark.parametrize("src", sorted(slides.ODP_WRITTEN))
def test_odp_is_written_by_officeport(src):
    route = registry.find_route(src, "odp")
    assert [e.func for e in route.edges] == [slides.slides_to_odp]
    assert route.edges[0].cost == (1 if src in slides.ODP_WRITTEN_MOVED else 2)


def test_without_the_new_edges_these_pairs_had_no_route(monkeypatch):
    """Before 16i: taking slides_to_odp out of the registry leaves these pairs with no route (LibreOffice is gone)."""
    saved = {k: list(v) for k, v in registry._edges.items()}
    try:
        for k in list(registry._edges):
            registry._edges[k] = [e for e in registry._edges[k] if e.func is not slides.slides_to_odp]
        for src in sorted(slides.ODP_WRITTEN):
            try:
                route = registry.find_route(src, "odp")
            except NoRouteError:
                route = None  # no route at all
            assert route is None, (src, route.edges)
    finally:
        registry._edges.clear()
        registry._edges.update(saved)


def test_a_deck_becomes_a_valid_odp_with_its_slides_and_text(tmp_path):
    src = _source(tmp_path, "pptx", [_shape("Crème brûlée 4.50"), _shape("Second slide", geom="ellipse")])
    out = convert(src, "odp", out_dir=tmp_path / "out", src_fmt="pptx")
    z = zipfile.ZipFile(out)
    first = z.infolist()[0]
    assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
    assert z.read("mimetype") == b"application/vnd.oasis.opendocument.presentation"
    content = ET.fromstring(z.read("content.xml"))
    pages = content.findall(f".//{DRAW}page")
    assert len(pages) == 2
    assert ["".join(p.itertext()) for p in pages] == ["Crème brûlée 4.50", "Second slide"]
    assert pages[1].find(f".//{DRAW}custom-shape") is not None  # the ellipse keeps its geometry
    import officeport
    assert officeport.convert(out, tmp_path / "back.pdf")["pages"] == 2  # and reads back


def test_a_deck_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    import officeport

    def refuse(*a, **k):
        raise officeport.OfficeportError("The presentation has too many shapes")

    monkeypatch.setattr(officeport, "write_slides", refuse)
    out = tmp_path / "out.odp"
    with pytest.raises(ConversionError) as caught:
        slides.slides_to_odp(_source(tmp_path, "pptx"), out, "pptx", "odp")
    assert str(caught.value) == "Couldn't read this PowerPoint file: the presentation has too many shapes"
    assert not out.exists()


def test_a_damaged_deck_gives_officeports_reason(tmp_path):
    src = _source(tmp_path, "pptx")
    src.write_bytes(src.read_bytes()[:300])
    with pytest.raises(ConversionError, match="^Couldn't read this PowerPoint file: "):
        convert(src, "odp", src_fmt="pptx", out_dir=tmp_path / "out")


def test_officeport_not_loading_says_so(monkeypatch, tmp_path):
    src = _source(tmp_path, "pptx")
    monkeypatch.setitem(sys.modules, "officeport", None)
    with pytest.raises(ConversionError, match="Writing OpenDocument presentations isn't available"):
        convert(src, "odp", out_dir=tmp_path / "out", src_fmt="pptx")


def test_the_move_rule_is_pinned():
    assert slides.ODP_WRITTEN == {"pptx", "pptm", "potx", "ppsx", "ppt", "pps", "vsdx", "odg"}
    assert slides.ODP_WRITTEN_MOVED == set()  # 16i: not every held-out measure won or tied LibreOffice's own
