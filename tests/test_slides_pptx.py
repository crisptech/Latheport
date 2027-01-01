"""Presentations written as PowerPoint presentations through officeport (M16 16o): ppt, pps, odp, odg and vsdx to .pptx
(cost 2 unless the kind is in slides.PPTX_WRITTEN_MOVED). The PresentationML kinds (pptm, potx, ppsx) keep their
package rewrite (packages.py). A file officeport refuses is refused with a sentence, an officeport that can't load
says so, and a damaged file gives officeport's reason. Before 16o these pairs were formats.NOT_YET sentences."""

import sys
import zipfile
from xml.etree import ElementTree as ET

import pytest

from latheport import formats, registry
from latheport.converters import packages, slides
from latheport.errors import ConversionError, NoRouteError
from latheport.pipeline import convert
from tests.test_slidepages import _shape, _source

P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


@pytest.mark.parametrize("src", sorted(slides.PPTX_WRITTEN))
def test_pptx_is_written_by_officeport(src):
    route = registry.find_route(src, "pptx")
    assert [e.func for e in route.edges] == [slides.slides_to_pptx]
    assert route.edges[0].cost == (1 if src in slides.PPTX_WRITTEN_MOVED else 2)
    assert formats.dropped(src, "pptx") is None


def test_the_presentationml_kinds_keep_their_package_rewrite():
    for src in ("pptm", "potx", "ppsx"):
        funcs = [e.func for e in registry.find_route(src, "pptx").edges]
        assert slides.slides_to_pptx not in funcs and funcs[0].__module__ == packages.__name__


def test_without_the_new_edges_these_pairs_had_no_route():
    """Before 16o: taking slides_to_pptx out of the registry leaves these pairs with no route."""
    saved = {k: list(v) for k, v in registry._edges.items()}
    try:
        for k in list(registry._edges):
            registry._edges[k] = [e for e in registry._edges[k] if e.func is not slides.slides_to_pptx]
        for src in sorted(slides.PPTX_WRITTEN):
            assert registry.all_routes(src).get("pptx") is None, src
            with pytest.raises(NoRouteError):
                registry.find_route(src, "pptx")
    finally:
        registry._edges.clear()
        registry._edges.update(saved)


def test_an_odp_becomes_a_valid_pptx_with_its_slides_and_text(tmp_path):
    deck = _source(tmp_path, "pptx", [_shape("Crème brûlée 4.50"), _shape("Second slide", geom="ellipse")])
    odp = convert(deck, "odp", out_dir=tmp_path / "odp", src_fmt="pptx")
    out = convert(odp, "pptx", out_dir=tmp_path / "out", src_fmt="odp")
    from officeport import pptxwrite
    assert pptxwrite.check(out) == []
    z = zipfile.ZipFile(out)
    pres = ET.fromstring(z.read("ppt/presentation.xml"))
    assert len(pres.findall(f"{P}sldIdLst/{P}sldId")) == 2
    texts = ["".join(t.text or "" for t in ET.fromstring(z.read(f"ppt/slides/slide{k}.xml")).iter(A + "t"))
             for k in (1, 2)]
    assert texts == ["Crème brûlée 4.50", "Second slide"]
    import officeport
    assert officeport.convert(out, tmp_path / "back.pdf")["pages"] == 2  # and reads back


def test_a_deck_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    import officeport

    def refuse(*a, **k):
        raise officeport.OfficeportError("The presentation has too many shapes")

    monkeypatch.setattr(officeport, "write_slides", refuse)
    out = tmp_path / "out.pptx"
    with pytest.raises(ConversionError) as caught:
        slides.slides_to_pptx(tmp_path / "in.odp", out, "odp", "pptx")
    assert str(caught.value).startswith("Couldn't read this ")
    assert str(caught.value).endswith("the presentation has too many shapes")
    assert not out.exists()


def test_a_damaged_deck_gives_officeports_reason(tmp_path):
    src = tmp_path / "broken.odp"
    src.write_bytes(b"PK\x03\x04" + b"\x00" * 200)
    with pytest.raises(ConversionError, match="^Couldn't read this "):
        convert(src, "pptx", src_fmt="odp", out_dir=tmp_path / "out")


def test_officeport_not_loading_says_so(monkeypatch, tmp_path):
    deck = _source(tmp_path, "pptx")
    odp = convert(deck, "odp", out_dir=tmp_path / "odp", src_fmt="pptx")
    monkeypatch.setitem(sys.modules, "officeport", None)
    with pytest.raises(ConversionError, match="Writing PowerPoint presentations isn't available"):
        convert(odp, "pptx", out_dir=tmp_path / "out", src_fmt="odp")


def test_the_move_rule_is_pinned():
    assert slides.PPTX_WRITTEN == {"ppt", "pps", "odp", "odg", "vsdx"}
    assert slides.PPTX_WRITTEN_MOVED == set()
