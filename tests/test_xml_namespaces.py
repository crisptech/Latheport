"""XML namespaces survive the trip through a dict.

ElementTree hands every namespaced name back as ``{uri}local``, so a dict made
from an Atom feed used to carry ``{http://www.w3.org/2005/Atom}feed`` and the
writer turned that into ``_http___www.w3.org_2005_Atom_feed``. The prefix the
document wrote is what a reader recognises, so it is kept, and the declarations
travel with the element that made them to map the name back on the way out
(#25).

The first test is the control: it fails as soon as the fix is taken out, because
the keys come back as ``{uri}feed`` again.
"""

import json
import xml.etree.ElementTree as ET

from latheport.pipeline import convert

ATOM = "http://www.w3.org/2005/Atom"
DC = "http://purl.org/dc/elements/1.1/"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


def _to_json(tmp_path, xml_text):
    src = tmp_path / "source.xml"
    src.write_text(xml_text, encoding="utf-8")
    out = convert(src, "json", out_dir=tmp_path / "json")
    return json.loads(out.read_text(encoding="utf-8"))


def _to_xml(tmp_path, data):
    src = tmp_path / "back.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    out = convert(src, "xml", out_dir=tmp_path / "xml")
    return ET.parse(out).getroot(), out.read_text(encoding="utf-8")


def test_a_default_namespace_keeps_the_names_the_document_wrote(tmp_path):
    data = _to_json(tmp_path, f'<feed xmlns="{ATOM}" xml:lang="en"><title>T</title></feed>')

    assert list(data) == ["feed"]
    assert data["feed"]["@xmlns"] == ATOM
    assert data["feed"]["@xml:lang"] == "en"
    assert data["feed"]["title"] == "T"


def test_a_prefixed_namespace_keeps_its_prefix(tmp_path):
    data = _to_json(tmp_path, f'<atom:feed xmlns:atom="{ATOM}"><atom:title>T</atom:title></atom:feed>')

    assert list(data) == ["atom:feed"]
    assert data["atom:feed"]["@xmlns:atom"] == ATOM
    assert data["atom:feed"]["atom:title"] == "T"


def test_a_namespaced_attribute_keeps_its_prefix(tmp_path):
    data = _to_json(tmp_path, f'<feed xmlns:dc="{DC}" dc:creator="Ann"/>')

    assert data["feed"]["@dc:creator"] == "Ann"
    assert data["feed"]["@xmlns:dc"] == DC


def test_an_inner_declaration_stays_on_the_element_that_made_it(tmp_path):
    data = _to_json(tmp_path, f'<root><child xmlns="{ATOM}"><leaf/></child></root>')

    assert data["root"]["child"]["@xmlns"] == ATOM
    assert data["root"]["child"]["leaf"] is None


def test_the_default_namespace_round_trips(tmp_path):
    data = _to_json(tmp_path, f'<feed xmlns="{ATOM}" xml:lang="en"><title>T</title></feed>')

    root, text = _to_xml(tmp_path, data)

    assert root.tag == f"{{{ATOM}}}feed"
    assert [child.tag for child in root] == [f"{{{ATOM}}}title"]
    assert root.get(XML_LANG) == "en"
    assert f'xmlns="{ATOM}"' in text


def test_the_prefixed_namespace_round_trips(tmp_path):
    data = _to_json(tmp_path, f'<atom:feed xmlns:atom="{ATOM}"><atom:title>T</atom:title></atom:feed>')

    root, text = _to_xml(tmp_path, data)

    assert root.tag == f"{{{ATOM}}}feed"
    assert [child.tag for child in root] == [f"{{{ATOM}}}title"]
    assert "<atom:feed" in text
    assert f'xmlns:atom="{ATOM}"' in text


def test_a_colon_without_a_declaration_is_still_made_safe(tmp_path):
    root, _ = _to_xml(tmp_path, {"order": {"a:b": "x"}})

    assert root.tag == "order"
    assert root.findtext("a_b") == "x"
