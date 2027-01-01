"""A drawing's first page as one PNG (M16 step 1): .odg and .vsdx get a PNG edge of their own, so the
picture can go on to video, EXR, HDR and JXL, which a PDF route can't reach inside three kinds (pdf -> png is the end of
its road). Drawing to PNG itself still goes through the PDF with every page: the new edge costs more than that route."""

import numpy as np
import pytest
from PIL import Image, ImageChops

from latheport import registry
from latheport.converters import slides
from latheport.pipeline import convert

from .test_odgpages import _source as odg_source
from .test_vsdxpages import _source as vsdx_source

SOURCES = {"odg": odg_source, "vsdx": vsdx_source}
ONWARD = ("jxl", "exr", "hdr", "mp4", "webm")  # the kinds the category limit cut


def _steps(src, dst):
    return [(e.src, e.dst) for e in registry.find_route(src, dst).edges]


@pytest.mark.parametrize("src", sorted(SOURCES))
@pytest.mark.parametrize("dst", ONWARD)
def test_the_picture_goes_on(src, dst):
    route = registry.find_route(src, dst)
    assert route.missing_engines == []
    assert route.edges[0].func is slides.drawing_to_png and (src, "png") == _steps(src, dst)[0]


@pytest.mark.parametrize("src", sorted(SOURCES))
def test_a_drawing_to_png_still_goes_through_the_pdf_with_every_page(src):
    assert _steps(src, "png") == [(src, "pdf"), ("pdf", "png")]
    assert registry.find_route(src, "png").edges[0].func is slides.slides_to_pdf


def test_the_one_that_stays_without_a_route_says_why():
    from latheport.errors import DroppedError
    for src, dst in (("vsdx", "odg"),):  # .odg and .vsdx to .pptx are written since 16o
        assert registry.all_routes(src).get(dst) is None
        with pytest.raises(DroppedError, match="^Latheport 2.0 can't write "):  # formats.NOT_YET (16n, decision B)
            registry.find_route(src, dst)


@pytest.mark.parametrize("src", sorted(SOURCES))
def test_the_page_is_the_pdf_routes_first_page_pixel_for_pixel(tmp_path, src):
    path = SOURCES[src](tmp_path)
    png = tmp_path / "direct.png"
    slides.drawing_to_png(path, png, src, "png")
    via_pdf = convert(path, "png", out_dir=tmp_path / "out", src_fmt=src)
    first = min(via_pdf.iterdir())
    a, b = Image.open(png).convert("RGB"), Image.open(first).convert("RGB")
    assert a.size == b.size and a.size[0] > 500
    assert float(np.asarray(ImageChops.difference(a, b)).max()) == 0.0
    assert float((np.asarray(a.convert("L")) < 128).mean()) > 0.001  # the control: it drew something


@pytest.mark.parametrize("src", sorted(SOURCES))
@pytest.mark.parametrize("dst", ("jxl", "exr"))
def test_a_real_conversion_goes_on_to_the_next_format(tmp_path, src, dst):
    out = convert(SOURCES[src](tmp_path), dst, out_dir=tmp_path / "out", src_fmt=src)
    assert out.is_file() and out.suffix == "." + dst and out.stat().st_size > 1000


def test_only_the_first_page_is_drawn_and_it_is_said(tmp_path):
    reg = registry
    found: list[str] = []
    tokens = reg.running({}, found, [])
    try:
        slides.drawing_to_png(odg_source(tmp_path), tmp_path / "p.png", "odg", "png")
    finally:
        reg.reset(tokens)
    assert any("Only the first of 2 pages is drawn" in line for line in found)
    edge = next(e for e in registry._edges["odg"] if e.func is slides.drawing_to_png)
    assert [n.text for n in edge.notes("odg", "png", {})] == ["Only the first page is drawn"]


def test_control_without_the_edge_the_picture_has_no_route(monkeypatch):
    for src in SOURCES:
        monkeypatch.setitem(registry._edges, src, [e for e in registry._edges[src] if e.func is not slides.drawing_to_png])
    registry._route_cache.clear()
    try:
        for src in SOURCES:
            assert [d for d in ONWARD if d in registry.all_routes(src) and not registry.find_route(src, d).missing_engines] == []
    finally:
        registry._route_cache.clear()
