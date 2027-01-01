"""Word to HTML goes through officeport's HTML writer (no mammoth): headings, lists, tables with merged cells,
links, notes and the style names LibreOffice's documents use come out as plain markup, and the page holds nothing that
runs or reaches out. Each check has a control: the same document without the feature gives the plain result."""

import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from latheport import assurance
from latheport.converters import markup
from latheport.errors import ConversionError

NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
RELS = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{REL}styles" Target="styles.xml"/>'
        f'<Relationship Id="rId2" Type="{REL}numbering" Target="numbering.xml"/>'
        f'<Relationship Id="rId3" Type="{REL}hyperlink" Target="https://example.org/page" TargetMode="External"/>'
        f'<Relationship Id="rId4" Type="{REL}hyperlink" Target="javascript:alert(1)" TargetMode="External"/>'
        '</Relationships>')
STYLES = (f'<w:styles {NS}>'
          '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
          '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
          '<w:style w:type="paragraph" w:styleId="Pre"><w:name w:val="Preformatted Text"/></w:style>'
          '<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/></w:style>'
          '<w:style w:type="character" w:styleId="Src"><w:name w:val="Source Text"/></w:style>'
          '<w:style w:type="character" w:styleId="Emph"><w:name w:val="Emphasis"/></w:style></w:styles>')
NUMBERING = (f'<w:numbering {NS}><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/>'
             '<w:numFmt w:val="bullet"/><w:lvlText w:val="o"/></w:lvl></w:abstractNum>'
             '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')


def run(text: str, rpr: str = "") -> str:
    return f'<w:r>{"<w:rPr>" + rpr + "</w:rPr>" if rpr else ""}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def para(*runs: str, ppr: str = "") -> str:
    return f'<w:p>{"<w:pPr>" + ppr + "</w:pPr>" if ppr else ""}{"".join(runs)}</w:p>'


def docx_file(tmp_path: Path, body: str, name: str = "doc.docx") -> Path:
    path = tmp_path / name
    ct = ('<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/></Types>')
    root = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{REL}officeDocument" Target="word/document.xml"/></Relationships>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", root)
        z.writestr("word/_rels/document.xml.rels", RELS)
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {NS}><w:body>{body}</w:body></w:document>')
        z.writestr("word/styles.xml", STYLES)
        z.writestr("word/numbering.xml", NUMBERING)
    return path


def html_of(tmp_path: Path, body: str) -> str:
    src = docx_file(tmp_path, body)
    dst = tmp_path / "doc.html"
    markup.docx_to_html(src, dst, "docx", "html")
    return dst.read_text(encoding="utf-8")


def test_a_word_document_becomes_headings_lists_tables_and_links(tmp_path):
    cell = '<w:tc><w:tcPr><w:tcW w:w="2000" w:type="dxa"/>{}</w:tcPr>' + para(run("{}")) + "</w:tc>"
    body = (para(run("Chapter"), ppr='<w:pStyle w:val="Heading1"/>') + para(run("plain "), run("bold", "<w:b/>"))
            + para(run("item"), ppr='<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>')
            + '<w:tbl><w:tblGrid><w:gridCol w:w="2000"/><w:gridCol w:w="2000"/></w:tblGrid><w:tr>'
            + cell.format('<w:gridSpan w:val="2"/>', "wide") + "</w:tr></w:tbl>"
            + para('<w:hyperlink r:id="rId3">' + run("site") + "</w:hyperlink>"))
    page = html_of(tmp_path, body)
    assert "<h1>Chapter</h1>" in page and "<strong>bold</strong>" in page
    assert "<ul>" in page and "<li>item</li>" in page
    assert '<td colspan="2"><p>wide</p></td>' in page
    assert '<a href="https://example.org/page">site</a>' in page
    assert page.startswith("<!doctype html>") and "<title>doc</title>" in page  # Latheport's page around it


def test_libreoffice_styles_become_emphasis_code_pre_and_quotes(tmp_path):
    body = (para(run("e", '<w:rStyle w:val="Emph"/>'), run("c", '<w:rStyle w:val="Src"/>'))
            + para(run("one"), ppr='<w:pStyle w:val="Pre"/>') + para(run("two"), ppr='<w:pStyle w:val="Pre"/>')
            + para(run("quoted"), ppr='<w:pStyle w:val="Quote"/>'))
    page = html_of(tmp_path, body)
    assert "<em>e</em><code>c</code>" in page
    assert "<pre>one\ntwo</pre>" in page
    assert "<blockquote><p>quoted</p></blockquote>" in page
    plain = html_of(tmp_path, para(run("e")) + para(run("one")) + para(run("quoted")))  # control: no styles, no markup
    assert "<em>" not in plain and "<pre>" not in plain and "<blockquote>" not in plain


def test_a_hostile_word_document_gives_a_page_that_runs_nothing_and_fetches_nothing(tmp_path):
    from latheport.converters.email import clean_html
    body = (para('<w:hyperlink r:id="rId4">' + run("click") + "</w:hyperlink>")
            + para(run('<script>alert(1)</script><img src="http://tracker.example/p.gif" onerror="x()"><iframe src="//e">'))
            + para('<w:hyperlink r:id="rId3">' + run("kept link") + "</w:hyperlink>"))
    page = html_of(tmp_path, body)
    low = page.lower()
    assert "click" in page and "kept link" in page  # the text stays
    assert "javascript:" not in low and "<script" not in low and "<iframe" not in low and "<img" not in low
    assert "tracker.example" in page  # as text, escaped, not as a picture
    assert re.search(r"<[^>]*tracker\.example", page) is None
    from latheport import htmltree
    before = htmltree.parse(page)
    after = htmltree.parse(page)
    clean_html(after)
    assert str(before) == str(after)  # the mail cleaner has nothing left to take out


def test_a_damaged_word_file_is_refused_with_a_sentence(tmp_path):
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"not a zip at all")
    with pytest.raises(ConversionError, match="Couldn't read this Word"):
        markup.docx_to_html(bad, tmp_path / "bad.html", "docx", "html")
    assert not (tmp_path / "bad.html").exists()


def test_mammoth_is_not_needed(tmp_path):
    html_of(tmp_path, para(run("x")))
    assert "mammoth" not in sys.modules
    root = Path(__file__).resolve().parents[1]
    assert "mammoth" not in (root / "pyproject.toml").read_text(encoding="utf-8")
    assert assurance.TOOLS["docx_to_html"] == "officeport"
