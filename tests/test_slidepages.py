"""PowerPoint presentations to PDF through officeport (M16 16e): every kind prints one searchable page per shown slide,
what is not drawn yet is named in the report, a file officeport refuses is refused with a sentence, and a build whose
officeport can't load says so. Kinds in slides.SLIDES_MOVED have cost 1, the others cost 2 (LibreOffice is no longer
used, 16n)."""

import sys
import zipfile

import pytest

from latheport import pdfium, registry
from latheport.assurance import Report
from latheport.converters import slides
from latheport.errors import ConversionError
from latheport.pipeline import convert

KINDS = sorted(slides.SLIDES)
MAIN = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    "pptm": "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
    "potx": "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
    "ppsx": "application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml",
}
NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
TREE = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'


def _shape(text: str, geom: str = "rect", rpr: str = "") -> str:
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="t"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="457200" '
            f'y="457200"/><a:ext cx="6000000" cy="900000"/></a:xfrm><a:prstGeom prst="{geom}"><a:avLst/></a:prstGeom>'
            f'</p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="fr-FR" sz="2400">{rpr}</a:rPr><a:t>'
            f'{text}</a:t></a:r></a:p></p:txBody></p:sp>')


def _source(tmp_path, kind: str, slides_xml=None, hidden: int | None = None):
    """A deck of `kind`: a master, a layout, and slides (by default two, with text)."""
    slides_xml = slides_xml or [_shape("Crème brûlée 4.50"), _shape("Second slide")]
    path = tmp_path / f"deck.{kind}"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/><Default Extension="rels" ContentType='
                   '"application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/ppt/presentation.xml" '
                   f'ContentType="{MAIN[kind]}"/></Types>')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{RELS}"><Relationship Id="rId1" Type="{REL}officeDocument" '
                   'Target="ppt/presentation.xml"/></Relationships>')
        ids = "".join(f'<p:sldId id="{256 + k}" r:id="rId{10 + k}"/>' for k in range(len(slides_xml)))
        z.writestr("ppt/presentation.xml", f'<p:presentation {NS}><p:sldMasterIdLst><p:sldMasterId id="2147483648" '
                   f'r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst>{ids}</p:sldIdLst><p:sldSz cx="9144000" cy="5143500"/>'
                   '</p:presentation>')
        rels = "".join(f'<Relationship Id="rId{10 + k}" Type="{REL}slide" Target="slides/slide{k + 1}.xml"/>'
                       for k in range(len(slides_xml)))
        z.writestr("ppt/_rels/presentation.xml.rels", f'<Relationships xmlns="{RELS}"><Relationship Id="rId1" '
                   f'Type="{REL}slideMaster" Target="slideMasters/slideMaster1.xml"/>{rels}</Relationships>')
        z.writestr("ppt/slideMasters/slideMaster1.xml", f'<p:sldMaster {NS}><p:cSld><p:spTree>{TREE}</p:spTree></p:cSld>'
                   '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3='
                   '"accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
                   '</p:sldMaster>')
        z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", f'<Relationships xmlns="{RELS}"><Relationship '
                   f'Id="rId2" Type="{REL}slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>')
        z.writestr("ppt/slideLayouts/slideLayout1.xml", f'<p:sldLayout {NS}><p:cSld><p:spTree>{TREE}</p:spTree></p:cSld>'
                   '</p:sldLayout>')
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", f'<Relationships xmlns="{RELS}"><Relationship '
                   f'Id="rId1" Type="{REL}slideMaster" Target="../slideMasters/slideMaster1.xml"/></Relationships>')
        for k, tree in enumerate(slides_xml):
            show = ' show="0"' if hidden == k else ""
            z.writestr(f"ppt/slides/slide{k + 1}.xml", f'<p:sld {NS}{show}><p:cSld><p:spTree>{TREE}{tree}</p:spTree>'
                       '</p:cSld></p:sld>')
            z.writestr(f"ppt/slides/_rels/slide{k + 1}.xml.rels", f'<Relationships xmlns="{RELS}"><Relationship '
                       f'Id="rId1" Type="{REL}slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>')
    return path


@pytest.mark.parametrize("src", KINDS)
def test_the_route_is_officeport_at_the_cost_its_verdict_gave(src):
    route = registry.find_route(src, "pdf")
    assert [e.func for e in route.edges] == [slides.slides_to_pdf], str(route)
    assert route.edges[0].cost == (1 if src in slides.SLIDES_MOVED else 2)


def test_the_converters_package_registers_the_route():
    """Not only when a test imports slides: a fresh process that loads the converters as the app does finds it."""
    import subprocess
    code = ("import latheport.converters, sys; from latheport import registry; "
            "print(sorted(m for m in sys.modules if m.endswith('converters.slides')), "
            "all(any(e.func.__name__ == 'slides_to_pdf' and e.dst == 'pdf' for e in registry._edges[k]) "
            "for k in ('pptx', 'pptm', 'potx', 'ppsx')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False)
    assert out.stdout.strip() == "['latheport.converters.slides'] True", out.stdout + out.stderr


@pytest.mark.parametrize("src", KINDS)
def test_each_shown_slide_comes_out_as_a_searchable_page(tmp_path, src):
    deck = _source(tmp_path, src, [_shape("Crème brûlée 4.50"), _shape("Hidden one"), _shape("Second slide")], hidden=1)
    out = convert(deck, "pdf", out_dir=tmp_path / "out", src_fmt=src)
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) == 2
        assert [tuple(round(v) for v in doc[k].get_size()) for k in range(2)] == [(720, 405)] * 2  # the slide size
        text = [doc[k].get_textpage().get_text_range() for k in range(2)]
    assert "Crème brûlée 4.50" in text[0] and "Second slide" in text[1], text
    assert "Hidden" not in "".join(text)


def test_what_is_not_drawn_is_named_in_the_report(tmp_path):
    # every preset the standard defines is drawn; a name it doesn't (a newer Office's, say) is drawn as a box and named
    deck = _source(tmp_path, "pptx", [_shape("Odd shape", "futureShape", '<a:latin typeface="No Such Font Here"/>')])
    report = Report()
    convert(deck, "pdf", out_dir=tmp_path / "out", src_fmt="pptx", report=report)
    assert any(n.startswith("Not drawn yet: ") and "futureShape" in n for n in report.notes), report.notes
    assert any(n.startswith("Font not on this system: No Such Font Here") for n in report.notes), report.notes


@pytest.mark.parametrize("src", KINDS)
def test_a_file_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path, src):
    import officeport

    from latheport.formats import label

    def refuse(*a, **k):
        raise officeport.OfficeportError("The presentation cannot be drawn (KeyError)")

    monkeypatch.setattr(officeport, "convert_slides", refuse)
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError) as caught:
        slides.slides_to_pdf(_source(tmp_path, src), out, src, "pdf")
    assert str(caught.value) == f"Couldn't read this {label(src)} file: the presentation cannot be drawn (KeyError)"
    assert not out.exists()


def test_a_damaged_file_gives_officeports_reason(tmp_path):
    src = _source(tmp_path, "pptx")
    src.write_bytes(src.read_bytes()[:300])
    with pytest.raises(ConversionError, match="^Couldn't read this PowerPoint file: "):
        convert(src, "pdf", src_fmt="pptx", out_dir=tmp_path / "out")


def test_officeport_not_loading_says_so(monkeypatch, tmp_path):
    src = _source(tmp_path, "pptx")
    monkeypatch.setitem(sys.modules, "officeport", None)
    with pytest.raises(ConversionError, match="Slide pages aren't available"):
        convert(src, "pdf", out_dir=tmp_path / "out", src_fmt="pptx")
