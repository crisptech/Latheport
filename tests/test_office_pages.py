"""Word, OpenDocument, RTF, plain text, HTML and Markdown among each other, and PDF to Word and OpenDocument, through
bookport (M16 16a): the route is bookport's, the output keeps the content, and a file bookport can't read is refused
with a sentence saying why (LibreOffice is no longer used, 16n)."""

import re
import shutil
import zipfile

import pytest

from latheport import registry
from latheport.converters import writing
from latheport.errors import ConversionError
from latheport.pipeline import convert

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Plan</title></head><body>
<h1>Harbor plan</h1>
<p>Some <b>bold</b>, <i>italic</i>, <u>underlined</u> and <s>struck</s> words with a
<a href="https://example.org/a">harbor link</a>.</p>
<ul><li>apple<ul><li>seed</li></ul></li><li>pear</li></ul>
<ol><li>first</li><li>second</li></ol>
<table><tr><th>Name</th><th>Kind</th><th>Size</th></tr>
<tr><td colspan="2">wide cell</td><td rowspan="2">tall cell</td></tr><tr><td>left</td><td>middle</td></tr></table>
<p dir="rtl">الماء الشمس القمر</p><p>我们的时间</p>
</body></html>"""
MD = """# Harbor plan

Some **bold**, *italic* and ~~struck~~ words with a [harbor link](https://example.org/a).

- apple
  - seed
- pear

1. first
2. second

| Name | Kind | Size |
|---|---|---|
| wide cell | | tall cell |
| left | middle | |

الماء الشمس القمر

我们的时间
"""
TXT = "Harbor plan\n\nSome bold, italic words.\n\n- apple\n- pear\n\nwide cell\ttall cell\nالماء الشمس القمر\n我们的时间\n"
WORDS = ["Harbor plan", "bold", "italic", "apple", "pear", "wide cell", "tall cell", "الماء الشمس القمر", "我们的时间"]
STRUCTURED = ("docx", "odt", "rtf", "html")  # sources that hold lists, merged cells and links
PAIRS = [(s, d) for s, outs in writing.PAGES.items() for d in sorted(outs)] + [("pdf", "docx"), ("pdf", "odt")]


@pytest.fixture(autouse=True, scope="module")
def garbage_collected_here():
    """These tests make many cyclic lxml and bookport objects; collected here, on the main thread, so the cycle
    collector's next run doesn't fall in a later test's thread (see qt_freed_on_qts_thread in conftest.py: with this
    module before tests/test_update.py and no collection here, the full run aborted in its download test 3 of 3)."""
    import gc
    gc.collect()
    yield
    gc.collect()


def _source(tmp_path, fmt):
    """The test page as a fmt file: HTML, Markdown and text written here, the rest written by bookport from the HTML."""
    import bookport
    folder = tmp_path / "src"
    folder.mkdir(exist_ok=True)
    page = folder / "plan.html"
    page.write_text(PAGE, encoding="utf-8")
    if fmt == "html":
        return page
    if fmt == "md":
        (folder / "plan.md").write_text(MD, encoding="utf-8")
        return folder / "plan.md"
    if fmt == "txt":
        (folder / "plan.txt").write_text(TXT, encoding="utf-8")
        return folder / "plan.txt"
    book = bookport.read(page, "html")
    if fmt in ("docm", "dotx"):  # a Word file with macros or a template: the same zip, another content type
        docx = folder / "plan.docx"
        book.write(docx, "docx")
        kind = "macroEnabled.main+xml" if fmt == "docm" else "template.main+xml"
        out = folder / f"plan.{fmt}"
        with zipfile.ZipFile(docx) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    data = data.replace(b"document.main+xml", b"document." + kind.encode())
                zout.writestr(item, data)
        return out
    out = folder / f"plan.{fmt}"
    book.write(out, fmt)
    return out


def _text(path, fmt) -> str:
    """The words of an output, read plainly (zip XML, RTF through bookport, text as it is)."""
    if fmt in ("docx", "odt"):
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml" if fmt == "docx" else "content.xml").decode("utf-8")
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", xml))
    if fmt == "rtf":
        import bookport
        return bookport.read(path, "rtf").text()
    return path.read_text(encoding="utf-8-sig")


def _structure(path, fmt) -> dict:
    """Lists, merged cells and links, as the output's own markup says."""
    if fmt == "docx":
        with zipfile.ZipFile(path) as z:
            x = z.read("word/document.xml").decode("utf-8")
        return {"items": x.count("<w:numPr>"), "across": "<w:gridSpan" in x, "down": "<w:vMerge" in x,
                "link": "<w:hyperlink" in x}
    if fmt == "odt":
        with zipfile.ZipFile(path) as z:
            x = z.read("content.xml").decode("utf-8")
        return {"items": x.count("<text:list-item"), "across": 'table:number-columns-spanned="2"' in x,
                "down": 'table:number-rows-spanned="2"' in x, "link": 'xlink:href="https://example.org/a"' in x}
    if fmt == "rtf":
        x = path.read_text(encoding="ascii")
        return {"items": len(re.findall(r"\\ls\d+\\ilvl\d", x)), "across": True, "down": r"\clvmgf" in x,
                "link": 'HYPERLINK "https://example.org/a"' in x}
    if fmt == "html":
        x = path.read_text(encoding="utf-8")
        return {"items": x.count("<li"), "across": 'colspan="2"' in x, "down": 'rowspan="2"' in x,
                "link": 'href="https://example.org/a"' in x}
    if fmt == "md":
        x = path.read_text(encoding="utf-8")
        return {"items": len(re.findall(r"(?m)^\s*(?:[-*+]|\d+\.)\s+\S", x)), "across": True, "down": True,
                "link": "](https://example.org/a)" in x}
    return {}


@pytest.mark.parametrize(("src", "dst"), PAIRS)
def test_the_route_is_bookport(src, dst):
    route = registry.find_route(src, dst)
    assert [e.func for e in route.edges] == [writing.page_convert], str(route)
    assert route.edges[0].engine is None


@pytest.mark.parametrize(("src", "dst"), [(s, d) for s, outs in writing.WORD_KINDS_KEPT.items() for d in sorted(outs)])
def test_word_kinds_into_each_other_are_officeports(src, dst):
    """bookport reflows the page (fonts, headers and footers, text boxes, page numbers go); officeport's writer keeps it."""
    from latheport.converters import wordpages
    route = registry.find_route(src, dst)
    assert [e.func for e in route.edges] == [wordpages.word_kinds], str(route)


@pytest.mark.parametrize(("src", "dst"), [p for p in PAIRS if p[0] != "pdf"])
def test_the_output_keeps_the_content(tmp_path, src, dst):
    out = convert(_source(tmp_path, src), dst, out_dir=tmp_path / "out")
    text = _text(out, dst)
    for word in WORDS:
        assert word in text, (word, text[:400])
    if src in STRUCTURED or src in ("docm", "dotx", "md"):
        found = _structure(out, dst)
        if found:
            assert found["items"] >= 5, found  # apple, seed, pear, first, second
            assert found["link"], found
            if src != "md":  # Markdown has no merged cells
                assert found["across"] and found["down"], found


@pytest.mark.parametrize("dst", ["docx", "odt"])
def test_a_pdf_becomes_an_editable_document(tmp_path, dst):
    import bookport
    pdf = tmp_path / "plan.pdf"
    bookport.read(_source(tmp_path, "html"), "html").write(pdf, "pdf")
    out = convert(pdf, dst, out_dir=tmp_path / "out")
    text = _text(out, dst)
    for word in ("Harbor plan", "bold", "apple", "wide cell", "我们的时间"):
        assert word in text, word


def test_footnotes_stay_footnotes(tmp_path):
    """A footnote stays a footnote through bookport's RTF, Word and OpenDocument writers (Word kinds into each other
    go to LibreOffice for now, so bookport is called directly), and is an endnote in the page made from the RTF."""
    import bookport
    rtf = tmp_path / "note.rtf"
    rtf.write_bytes(rb"{\rtf1\ansi\deff0 \pard A sentence{\super\chftn}{\footnote\pard\plain {\super\chftn} "
                    rb"The note text.} and more.\par}")
    docx = tmp_path / "note.docx"
    bookport.read(rtf, "rtf").write(docx, "docx")
    with zipfile.ZipFile(docx) as z:
        assert "<w:footnoteReference" in z.read("word/document.xml").decode()
        assert "The note text." in z.read("word/footnotes.xml").decode()
    back, odt = tmp_path / "back.rtf", tmp_path / "note.odt"
    bookport.read(docx, "docx").write(back, "rtf")
    bookport.read(rtf, "rtf").write(odt, "odt")
    assert r"{\footnote" in back.read_text(encoding="ascii")
    with zipfile.ZipFile(odt) as z:
        assert '<text:note ' in z.read("content.xml").decode()
    page = convert(rtf, "html", out_dir=tmp_path / "d").read_text(encoding="utf-8")  # endnotes, no made-up heading
    assert 'role="doc-endnotes"' in page and "The note text." in page
    assert not re.search(r"<h[1-6][^>]*>\s*Notes", page)


def test_a_list_in_a_table_cell_stays_a_list(tmp_path):
    """A Word table whose cell holds a list: the RTF has that list as list paragraphs in the cell, one link field per
    link even when part of it is bold."""
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    item = '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>{}</w:t></w:r></w:p>'
    body = (f'<w:tbl><w:tblGrid><w:gridCol w:w="4000"/><w:gridCol w:w="4000"/></w:tblGrid><w:tr>'
            f'<w:tc>{item.format("alpha")}{item.format("beta")}</w:tc><w:tc><w:p><w:r><w:t>gamma</w:t></w:r></w:p></w:tc>'
            f'</w:tr></w:tbl><w:p><w:hyperlink r:id="rL"><w:r><w:t xml:space="preserve">one </w:t></w:r>'
            f'<w:r><w:rPr><w:b/></w:rPr><w:t>link</w:t></w:r></w:hyperlink></w:p>')
    docx = tmp_path / "cell.docx"
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/'
                   '2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
                   'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName='
                   '"/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.'
                   'document.main+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/'
                   '2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/'
                   '2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/_rels/document.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/relationships"><Relationship Id="rN" Type="http://schemas.'
                   'openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>'
                   '<Relationship Id="rL" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                   'hyperlink" Target="https://example.org/a" TargetMode="External"/></Relationships>')
        z.writestr("word/numbering.xml", f'<?xml version="1.0"?><w:numbering {w}><w:abstractNum w:abstractNumId="0">'
                   '<w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/><w:lvlText w:val="*"/></w:lvl></w:abstractNum>'
                   '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {w}><w:body>{body}</w:body></w:document>')
    import bookport
    rtf = tmp_path / "cell.rtf"
    bookport.read(docx, "docx").write(rtf, "rtf")
    x = rtf.read_text(encoding="ascii")
    assert "alpha" in x and "beta" in x and "gamma" in x
    assert len(re.findall(r"\\intbl\\ls\d+\\ilvl0", x)) == 2
    assert x.count("HYPERLINK") == 1


def test_text_is_taken_line_by_line(tmp_path):
    """A .txt keeps its lines as they are (LibreOffice's way): no chapter headings found, no Markdown read, lines
    not joined, leading spaces kept."""
    src = tmp_path / "notes.txt"
    src.write_bytes("CHAPTER ONE\nfirst line\nsecond line\n# not a heading\n    indented\n".encode("cp1252"))
    with zipfile.ZipFile(convert(src, "docx", out_dir=tmp_path / "out")) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    paras = [re.sub(r"<[^>]+>", "", p) for p in re.findall(r"<w:p[ >].*?</w:p>", xml)]
    assert [p.strip("\u00a0 ") for p in paras if p.strip()] == ["CHAPTER ONE", "first line", "second line",
                                                                "# not a heading", "indented"]
    assert "Heading" not in xml
    assert any(p.startswith("\u00a0" * 4) for p in paras)


def test_a_page_made_from_a_document_runs_nothing(tmp_path):
    """HTML made from someone's document carries no script links (bookport's own clean-up: a second pass through the
    mail cleaner found nothing more to take out, so there is none)."""
    src = tmp_path / "doc.rtf"
    src.write_bytes(rb'{\rtf1\ansi\deff0 \pard {\field{\*\fldinst {HYPERLINK "javascript:alert(1)"}}{\fldrslt {click}}}'
                    rb' and {\field{\*\fldinst {HYPERLINK "https://example.org/"}}{\fldrslt {safe}}}\par}')
    page = convert(src, "html", out_dir=tmp_path / "out").read_text(encoding="utf-8")
    assert "click" in page and 'href="https://example.org/"' in page
    assert "javascript:" not in page.lower()


@pytest.mark.parametrize(("src", "dst", "name"), [("docx", "txt", "Word file"), ("odt", "html", "OpenDocument text file"),
                                                   ("html", "rtf", "HTML file"), ("txt", "docx", "text file"),
                                                   ("pdf", "docx", "PDF file")])
def test_a_file_bookport_cant_read_is_refused_with_a_sentence(monkeypatch, tmp_path, src, dst, name):
    import bookport

    def refuse(*a, **k):
        raise bookport.BookportError("The file is damaged")

    monkeypatch.setattr(bookport, "read", refuse)
    path = tmp_path / f"in.{src}"
    path.write_bytes(b"%PDF-1.4\n" if src == "pdf" else b"anything")
    if src in ("docx", "odt"):
        shutil.copy(_zip_stub(tmp_path, src), path)
    with pytest.raises(ConversionError) as caught:
        convert(path, dst, src_fmt=src, out_dir=tmp_path / "out")
    assert str(caught.value) == f"Couldn't read this {name}: the file is damaged"


def _zip_stub(tmp_path, fmt):
    stub = tmp_path / f"stub.{fmt}"
    with zipfile.ZipFile(stub, "w") as z:
        z.writestr("mimetype" if fmt == "odt" else "[Content_Types].xml", "x")
    return stub


def test_bookports_reason_is_given(monkeypatch, tmp_path):
    import bookport

    def refuse(*a, **k):
        raise bookport.BookportError("this file is damaged")

    monkeypatch.setattr(bookport, "read", refuse)
    src = tmp_path / "in.txt"
    src.write_text("words", encoding="utf-8")
    with pytest.raises(ConversionError, match="^Couldn't read this text file: this file is damaged$"):
        convert(src, "docx", out_dir=tmp_path / "out")


def test_markdown_gives_bookports_refusal_as_it_is(monkeypatch, tmp_path):
    """Markdown never had another reader: bookport's refusal is the answer, unchanged."""
    import bookport

    def refuse(*a, **k):
        raise bookport.BookportError("no")

    monkeypatch.setattr(bookport, "read", refuse)
    src = tmp_path / "in.md"
    src.write_text("# Title\n", encoding="utf-8")
    with pytest.raises(ConversionError, match="^no$"):
        convert(src, "rtf", out_dir=tmp_path / "out")
