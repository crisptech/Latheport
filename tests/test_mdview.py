"""The Markdown page (latheport.mdview), driven offscreen: anchors scroll, task boxes report their source line,
links are reported and never followed, pictures come from the file's folder while web pictures wait for a click,
hostile HTML runs and fetches nothing, alerts, code colours, maths, Mermaid, tables, and the theme switch."""

import os
import random
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QTextCursor, QTextListFormat
from PySide6.QtTest import QTest

from latheport import codecolour, mdview

from .test_html_safety import HOSTILE, KEEP, PNG, TRICKS, _assert_safe


def _png(w: int = 4, h: int = 3) -> bytes:
    """A small valid PNG (the one in test_html_safety is only ever looked at as text)."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x20\x60\xa0" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


PNG_BYTES = _png()


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


class Recorder:
    """Every resource the page asks for, and every web fetch."""

    def __init__(self):
        self.asked: list[str] = []
        self.fetched: list[str] = []

    def fetch(self, url):
        self.fetched.append(url)
        return PNG_BYTES


@pytest.fixture
def view(app):
    rec = Recorder()
    v = mdview.MarkdownView(fetch=rec.fetch)
    original = v.loadResource

    def load(kind, url):
        rec.asked.append(url.toString())
        return original(kind, url)
    v.loadResource = load
    v.rec = rec
    v.resize(800, 600)
    v.show()
    yield v
    v.close()
    v.deleteLater()


def anchors(v) -> list[tuple[int, str]]:
    """(position, href) of every link on the page."""
    out = []
    block = v.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.charFormat().isAnchor() and frag.charFormat().anchorHref():
                out.append((frag.position(), frag.charFormat().anchorHref()))
            it += 1
        block = block.next()
    return out


def images(v) -> list[str]:
    out = []
    block = v.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            fmt = it.fragment().charFormat()
            if fmt.isImageFormat():
                out.append(fmt.toImageFormat().name())
            it += 1
        block = block.next()
    return out


def click_at(app, v, pos: int) -> None:
    """A real mouse click on the character at `pos`."""
    cur = QTextCursor(v.document())
    cur.setPosition(pos)
    v.setTextCursor(cur)
    v.ensureCursorVisible()
    rect = v.cursorRect(cur)
    point = QPoint(rect.right() + 4, rect.center().y())
    QTest.mouseClick(v.viewport(), Qt.LeftButton, Qt.NoModifier, point)
    app.processEvents()


# ---- anchors

def test_a_link_to_a_heading_scrolls_the_page_there(app, view):
    filler = "\n\n".join(f"Paragraph {i} with some words in it." for i in range(120))
    view.set_markdown(f"# Top\n\n[to the end](#the-end)\n\n{filler}\n\n## The end\n\nlast\n")
    app.processEvents()
    assert view.verticalScrollBar().value() == 0
    links = [a for a in anchors(view) if a[1] == "#the-end"]
    assert links
    click_at(app, view, links[0][0])
    assert view.verticalScrollBar().value() > 1000
    top = view.cursorForPosition(QPoint(10, 10)).block().text()
    assert "The end" in top or view.verticalScrollBar().value() == view.verticalScrollBar().maximum()


def test_every_heading_has_its_anchor_and_a_missing_one_is_reported(app, view):
    missing = []
    view.anchor_missing.connect(missing.append)
    view.set_markdown("# One\n\n## Same\n\n## Same\n\n[x](#nowhere)\n")
    html = view.document().toHtml()
    for ident in ("one", "same", "same-1"):
        assert f'name="{ident}"' in html, ident
    view.anchorClicked.emit(QUrl("#nowhere"))
    assert missing == ["nowhere"]


# ---- task boxes

TASKS = "# Tasks\n\n- [ ] first\n- [x] second\n  - [ ] nested\n\ntext\n\n1. [X] numbered\n"


def test_task_boxes_are_drawn_ticked_or_not_and_a_click_gives_the_source_line(app, view):
    got = []
    view.task_clicked.connect(lambda line, ticked: got.append((line, ticked)))
    view.set_markdown(TASKS)
    app.processEvents()
    boxes = [n for n in images(view) if n.startswith("latheport-box:")]
    assert boxes == ["latheport-box:0", "latheport-box:1", "latheport-box:0", "latheport-box:1"]
    tasks = [a for a in anchors(view) if a[1].startswith("latheport-task:")]
    assert [h for _, h in tasks] == ["latheport-task:3", "latheport-task:4", "latheport-task:5",
                                     "latheport-task:9"]
    for pos, _ in tasks:
        click_at(app, view, pos)
    assert got == [(3, True), (4, False), (5, True), (9, False)]
    lines = TASKS.split("\n")
    assert lines[2].startswith("- [ ]") and lines[3].startswith("- [x]") and lines[8].startswith("1. [X]")


# ---- links

def test_links_are_reported_and_nothing_is_opened(app, view, tmp_path):
    web, files = [], []
    view.web_link.connect(web.append)
    view.file_link.connect(lambda p, f: files.append((p, f)))
    view.set_markdown("[w](https://example.com/a) [m](mailto:a@example.com) [f](other.md#part) [s](sub/x.md) "
                      "[j](javascript:alert(1))", tmp_path)
    hrefs = [h for _, h in anchors(view)]
    assert "https://example.com/a" in hrefs and "other.md#part" in hrefs
    assert not any("javascript" in h.lower() for h in hrefs)
    for pos, href in anchors(view):
        click_at(app, view, pos)
    assert web == ["https://example.com/a", "mailto:a@example.com"]
    assert files == [(str(tmp_path / "other.md"), "part"), (str(tmp_path / "sub" / "x.md"), "")]


def test_a_link_to_another_computer_is_not_kept():
    assert mdview._link_target("\\\\server\\share\\a.md") is None
    assert mdview._link_target("file://server/share/a.md") is None
    assert mdview._link_target("&#106;avascript:alert(1)") is None
    assert mdview._link_target("notes.md") == "notes.md"


# ---- pictures

def test_local_pictures_come_from_the_files_folder(app, view, tmp_path):
    (tmp_path / "img").mkdir()
    (tmp_path / "img" / "a.png").write_bytes(PNG_BYTES)
    view.set_markdown("![a](img/a.png)\n\n![gone](img/missing.png)\n", tmp_path)
    app.processEvents()
    assert (tmp_path / "img" / "a.png").as_uri() in images(view)
    assert "Picture not found: gone" in view.toPlainText()


def test_a_wide_picture_is_drawn_at_the_columns_width(app, view, tmp_path):
    from PySide6.QtGui import QImage
    img = QImage(3000, 100, QImage.Format_RGB32)
    img.fill(QColor("#336699"))
    img.save(str(tmp_path / "wide.png"))
    view.set_markdown("![w](wide.png)\n", tmp_path)
    app.processEvents()
    block = view.document().begin()
    widths = []
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            fmt = it.fragment().charFormat()
            if fmt.isImageFormat():
                widths.append(fmt.toImageFormat().width())
            it += 1
        block = block.next()
    assert widths and 0 < widths[0] <= view.viewport().width()


def test_a_web_picture_waits_for_a_click_then_shows(app, view):
    view.set_markdown("# P\n\n![badge](https://img.example.com/badge.png)\n")
    app.processEvents()
    assert view.rec.fetched == []
    assert not any("example.com" in a for a in view.rec.asked)
    assert "Picture from img.example.com" in view.toPlainText()
    assert view.held_pictures() == ["https://img.example.com/badge.png"]
    held = [a for a in anchors(view) if a[1].startswith("latheport-web-picture:")]
    assert held
    click_at(app, view, held[0][0])
    for _ in range(200):
        app.processEvents()
        if any(n.startswith("latheport-web:") for n in images(view)):
            break
        QTest.qWait(10)
    assert view.rec.fetched == ["https://img.example.com/badge.png"]
    assert any(n.startswith("latheport-web:") for n in images(view))
    assert view.held_pictures() == []


def test_held_pictures_are_those_of_the_page_shown(app, view):
    view.set_markdown("![a](https://img.example.com/a.png)\n")
    assert view.held_pictures() == ["https://img.example.com/a.png"]
    view.set_markdown("no pictures here\n")
    assert view.held_pictures() == []
    view.show_web_pictures()
    assert view.rec.fetched == []


# ---- hostile HTML

def test_hostile_html_runs_nothing_and_fetches_nothing(app, view, tmp_path):
    view.set_markdown(f"# Title\n\n{HOSTILE}\n\n{KEEP}\n\n![own](data:image/png;base64,{PNG})\n\n"
                      "[md](javascript:alert(2)) <style>body {display:none}</style>\n", tmp_path)
    app.processEvents()
    page = view.document().toHtml()
    _assert_safe(page)
    assert "display:none" not in page.replace(" ", "")
    assert "forty-two" in page and "kept bold" in view.toPlainText() and "styled" in view.toPlainText()
    assert view.rec.fetched == []
    assert not [a for a in view.rec.asked if "example" in a or a.startswith(("http", "//"))]


@pytest.mark.parametrize("fragment", TRICKS)
def test_tricks_are_never_taken_as_the_readers_own_html_and_come_out_inert(app, view, fragment):
    """Shown as text (the reader escapes what isn't a whole tag) or cleaned: no tag on the page carries a handler,
    no link runs script, nothing is fetched."""
    import re
    view.set_markdown(f"para\n\n{fragment}\n")
    page = view.document().toHtml().lower()
    assert re.search(r"<[^>]*\son\w+\s*=", page) is None
    assert not any("javascript" in h.lower() or "t.example" in h for _, h in anchors(view))
    assert not any("t.example" in n for n in images(view)) and "t.example" not in page
    assert not [a for a in view.rec.asked if "example" in a or a.startswith(("http", "//"))]


def test_the_readers_own_blocks_skip_the_cleaner_and_raw_html_does_not(monkeypatch):
    from bookport.fmt import gfm
    page = gfm.to_html("# A\n\n- [x] t\n\n| a |\n|:-|\n| 1 |\n\n```py\nx < 1\n```\n\n> [!NOTE]\n> n\n\nx[^1]\n\n"
                       "[^1]: f\n", tagfilter=False)
    blocks = mdview.split_blocks(page)
    assert len(blocks) >= 6 and all(mdview.reader_only(b) for b in blocks)
    calls = []
    from latheport.converters import email
    real = email.clean_fragment
    monkeypatch.setattr(email, "clean_fragment", lambda f: calls.append(f) or real(f))
    for b in blocks:
        assert mdview.safe_block(b) == b
    assert calls == []
    raw = mdview.split_blocks(gfm.to_html(HOSTILE + "\n\n# H\n", tagfilter=False))
    assert not mdview.reader_only(raw[0])
    mdview.safe_block(raw[0])
    assert len(calls) == 1


# ---- alerts, code, maths, Mermaid, tables

def test_alerts_have_their_icons_and_colours(app, view):
    view.set_markdown("".join(f"> [!{k.upper()}]\n> text {k}\n\n" for k in mdview.ALERTS))
    app.processEvents()
    icons = [n for n in images(view) if n.startswith("latheport-alert:")]
    assert icons == [f"latheport-alert:{k}" for k in mdview.ALERTS]
    html = view.document().toHtml().lower()
    for k in mdview.ALERTS:
        assert view.colours[f"alert_{k}"].lower() in html, k
    assert all(f"latheport-alert:{k}" in view.rec.asked for k in mdview.ALERTS)


def test_code_is_coloured_by_its_language(app, view):
    view.set_markdown("```python\ndef f():\n    return 'x'  # c\n```\n\n```\ndef plain():\n```\n")
    html = view.document().toHtml().lower()
    for kind in ("keyword", "string", "comment", "function"):
        assert view.code_colours[kind].lower() in html, kind
    assert "def plain():" in view.toPlainText()


def test_the_lexer_gives_back_the_code_exactly_for_every_language():
    sample = "x = \"a\\\"b\" + 'c' // d /* e */ # f -- g <h i=\"j\"> 0x1F 3.5e2 $v @at\n"
    for lang in ("python", "js", "ts", "json", "html", "xml", "css", "c", "cpp", "cs", "java", "rust", "go", "sh",
                 "powershell", "sql", "yaml", "md", "diff", "kotlin", "ruby", "toml", "nothing"):
        assert "".join(t for _, t in codecolour.tokens(sample, lang)) == sample, lang
    assert codecolour.language("brainfuck") is None
    assert ("keyword", "def") in codecolour.tokens("def f(): pass", "python")
    assert ("inserted", "+a") in codecolour.tokens("+a\n-b\n", "diff")


def test_a_long_unclosed_comment_or_string_is_coloured_in_linear_time():
    import time
    for code in ("/* " * 20000, '"' + "a" * 200000, "<!-- " * 20000):
        t = time.perf_counter()
        codecolour.tokens(code, "c" if not code.startswith("<") else "html")
        assert time.perf_counter() - t < 1.0


def test_maths_is_drawn_and_unreadable_tex_is_shown_as_code(app, view):
    view.set_markdown("Energy $E = mc^2$ here.\n\n$$\n\\frac{a}{b}\n$$\n\nCosts $5 and $10.\n")
    app.processEvents()
    maths = [n for n in images(view) if n.startswith("latheport-math:")]
    assert len(maths) == 2
    assert "$5 and $10" in view.toPlainText()
    assert "$E" not in view.toPlainText()


def test_mermaid_shows_as_its_code_with_a_note(app, view):
    view.set_markdown("```mermaid\ngraph TD\n  A --> B\n```\n")
    text = view.toPlainText()
    assert "Mermaid diagram, shown as its code" in text and "A --> B" in text


def test_tables_are_tables(app, view):
    view.set_markdown("| a | b |\n|:-|-:|\n| 1 | 2 |\n")
    cur = QTextCursor(view.document())
    found = False
    while not cur.atEnd():
        if cur.currentTable() is not None and cur.currentTable().rows() == 2:
            found = True
            break
        cur.movePosition(QTextCursor.NextCharacter)
    assert found


def test_emoji_codes_become_emoji_but_not_in_code(app, view):
    view.set_markdown(":rocket: :+1: :not_a_code: `:rocket:`\n")
    text = view.toPlainText()
    assert "\U0001F680" in text and "\U0001F44D" in text and ":not_a_code:" in text and ":rocket:" in text


def test_plain_items_in_a_list_with_task_boxes_keep_their_bullets(app, view):
    """GitHub takes the bullet off a task item only: Fast and Small keep theirs (found judging 33-readme)."""
    view.set_markdown("- Fast\n- Small\n- [x] Tested\n  - inner\n  - [ ] inner task\n\nbetween\n\n- plain list\n- only\n")
    app.processEvents()
    marks = [n for n in images(view) if n.startswith(("latheport-bullet:", "latheport-box:"))]
    assert marks == ["latheport-bullet:0", "latheport-bullet:0", "latheport-box:1", "latheport-bullet:1",
                     "latheport-box:0"]
    # a list with no task box keeps Qt's own bullets (no drawn ones)
    lists = []
    block = view.document().begin()
    while block.isValid():
        if block.textList() is not None and block.text().strip() in ("plain list", "only"):
            lists.append(block.textList().format().style())
        block = block.next()
    assert lists == [QTextListFormat.ListDisc, QTextListFormat.ListDisc]


@pytest.mark.parametrize("after", ["> [!NOTE]\n> Body.\n", "> quoted\n", "```\ncode\n```\n",
                                   "| a | b |\n|---|---|\n| 1 | 2 |\n"])
@pytest.mark.parametrize("before", ["Para one.\n", "- item\n"])
def test_a_paragraph_or_list_keeps_its_gap_above_a_boxed_block(app, view, before, after):
    """Qt drops a block's bottom margin when a table follows it, and alerts, quotes, code and tables are tables
    here: the box after a paragraph or list starts 16 px lower, as on GitHub (found judging 33-readme)."""
    view.set_markdown(f"{before}\n{after}")
    app.processEvents()
    doc = view.document()
    lay = doc.documentLayout()
    first = lay.blockBoundingRect(doc.begin())
    frame = doc.rootFrame().childFrames()[0]
    fmt = frame.frameFormat().toTableFormat()
    top = lay.frameBoundingRect(frame).top() - fmt.cellPadding() - fmt.border()  # where its box is drawn
    assert top - first.bottom() >= 14


# ---- theme and re-rendering

def test_the_theme_switch_repaints_the_page(app, view):
    view.set_markdown("# T\n\ntext\n\n```python\nif x: pass\n```\n")
    app.processEvents()
    light = view.grab().toImage()
    view.set_dark(True)
    app.processEvents()
    dark = view.grab().toImage()
    corner = QPoint(view.width() - 5, view.height() - 5)
    assert QColor(light.pixel(corner)).lightness() > 200
    assert QColor(dark.pixel(corner)).lightness() < 60
    assert codecolour.DARK["keyword"].lower() in view.document().toHtml().lower()
    view.set_dark(False)
    assert codecolour.LIGHT["keyword"].lower() in view.document().toHtml().lower()


def test_an_edit_makes_only_the_changed_block_again(app, view):
    text = "\n\n".join(f"Paragraph {i}." for i in range(50))
    view.set_markdown(text)
    view.blocks_made = 0
    view.set_markdown(text.replace("Paragraph 25.", "Paragraph twenty-five."))
    assert view.blocks_made == 1
    assert "twenty-five" in view.toPlainText()
    view.blocks_made = 0
    view.set_markdown(text.replace("Paragraph 25.", "Paragraph twenty-five."))
    assert view.blocks_made == 0 and view.blocks_replaced == 0


def test_a_long_page_shows_its_first_screen_then_all_of_it(app, view):
    text = "\n\n".join(f"Paragraph {i} " + "word " * 40 for i in range(800))
    view.set_markdown(text)
    assert not view.whole and "Paragraph 0" in view.toPlainText()
    for _ in range(50):
        app.processEvents()
        if view.whole:
            break
    assert view.whole and "Paragraph 799" in view.toPlainText()


EVERY_KIND = """# Title

## Straight under it

Some *words* and `code`.

| a | b |
|---|---|
| 1 | 2 |

| c |
|---|
| 3 |

### Small

```python
def f(): return 1
```

- one
- two
  - deeper

> [!NOTE]
> An alert.

After it.

> A quote

---

1. first

   more
2. second

- [x] done
- [ ] open

![p](dot.png)

<div align="center"><b>raw</b></div>

Last $x^2$ words.
"""


def _shape(view):
    """All there is to a page: its rich text with every format, and where each block stands."""
    doc = view.document()
    lay = doc.documentLayout()
    out = []
    block = doc.begin()
    while block.isValid():
        r = lay.blockBoundingRect(block)
        out.append((block.text(), block.userState(), round(r.top(), 2), round(r.height(), 2)))
        block = block.next()
    return out, doc.size().height(), doc.toHtml()


@pytest.mark.parametrize("piece", [1, 700, 2500])
@pytest.mark.parametrize("apart", [False, True])
def test_a_page_grown_in_pieces_is_the_page_put_in_at_once(app, tmp_path, monkeypatch, piece, apart):
    dot = QImage(1400, 30, QImage.Format_RGB32)  # wider than the column: it is fitted
    dot.fill(QColor("#336699"))
    assert dot.save(str(tmp_path / "dot.png"))
    kinds = EVERY_KIND.split("\n\n")  # in their own order, then in others: every kind under every other
    text = "\n\n".join(EVERY_KIND.replace("Title", f"Title {i}") if i < 3 else
                       "\n\n".join(random.Random(i).sample(kinds, len(kinds))) for i in range(12))
    pages = []
    for grown in (False, True):
        v = mdview.MarkdownView()
        try:
            v.resize(900, 700)
            v.show()
            app.processEvents()
            pieces = []
            if grown:
                monkeypatch.setattr(mdview, "FIRST_SCREEN", 1500)
                monkeypatch.setattr(mdview, "PIECE", piece)
                add = v._add
                monkeypatch.setattr(v, "_add", lambda first, add=add, pieces=pieces: (pieces.append(first), add(first)))
            else:
                monkeypatch.setattr(mdview, "FIRST_SCREEN", 10**9)
            v.set_markdown(text, tmp_path, apart=apart)
            assert v.whole != grown
            for _ in range(2000):
                if v.whole:
                    break
                app.processEvents()
            assert v.whole and len(pieces) >= (0 if not grown else 9 if piece > 700 else 30)
            app.processEvents()
            pages.append((_shape(v), {k: round(y, 2) for k, y in v._block_tops().items()}))
        finally:
            v.close()
    assert pages[0][0][0] == pages[1][0][0]
    assert pages[0] == pages[1]


def test_split_blocks_cuts_at_top_level_blocks_only():
    from bookport.fmt import gfm
    page = gfm.to_html("# A\n\npara\n\n- a\n\n  b\n- c\n\n> q\n>\n> q2\n\n```\nx\n\ny\n```\n", tagfilter=False)
    blocks = mdview.split_blocks(page)
    assert [b.split(">", 1)[0] for b in blocks] == ['<h1 id="a"', "<p", "<ul", "<blockquote", "<pre"]
    assert "".join(blocks).replace("\n", "") == page.replace("\n", "")


def test_take_maths_leaves_code_and_prices_alone():
    text, found = mdview.take_maths("`$a$` and $b$\n\n```\n$c$\n```\n\n$5 and $10\n")
    assert found == [("b", False)]
    assert "`$a$`" in text and "$c$" in text and "$5 and $10" in text


def test_nothing_on_the_page_was_fetched_from_anywhere_but_the_folder(app, view, tmp_path):
    """The control for the fetch checks above: a recorder that sees every resource asked for."""
    (tmp_path / "a.png").write_bytes(PNG_BYTES)
    view.set_markdown("![a](a.png)\n", tmp_path)
    app.processEvents()
    assert any(a.endswith("a.png") for a in view.rec.asked)



SHARES = [r'<img src="/\evil.example/a.png">', '<img src="file:////evil/s/a.png">',
          r'<img src="file:///\\evil\s\a.png">', r'<img src="\\evil\s\a.png">', '![x](file:////evil/s/a.png)',
          '<img src="//?/UNC/evil/s/a.png">', r'<img src="\\?\UNC\evil\s\a.png">', '<img src="//evil/s/a.png">']


@pytest.fixture
def looked_at(monkeypatch):
    """Every path on another computer the view looks at (a stat there sends the Windows sign-in to that host)."""
    seen = []
    real = os.stat

    def stat(p, *a, **k):
        if "evil" in str(p).lower():
            seen.append(str(p))
            raise FileNotFoundError(2, "not looked at in tests")
        return real(p, *a, **k)
    monkeypatch.setattr(os, "stat", stat)
    return seen


@pytest.mark.parametrize("src", SHARES)
def test_a_picture_on_another_computers_share_is_never_looked_at(app, view, tmp_path, looked_at, src):
    view.set_markdown(f"para\n\n{src}\n", tmp_path)
    app.processEvents()
    assert looked_at == []
    assert not [a for a in view.rec.asked if "evil" in a.lower()] and view.rec.fetched == []


def test_the_share_check_sees_a_share_looked_at(looked_at):
    """The control: the recorder sees a share path when something does look at one."""
    Path("//evil/s/a.png").is_file()
    assert looked_at


def test_a_page_opened_from_a_share_shows_pictures_from_that_share_only():
    v = mdview.MarkdownView.__new__(mdview.MarkdownView)
    v.base = Path(r"\\host\docs\notes")
    assert v._on_this_computer(Path(r"\\host\docs\notes\pic.png"))
    assert not v._on_this_computer(Path(r"\\evil\s\a.png"))
    assert not v._on_this_computer(Path(r"\\?\UNC\host\docs\pic.png"))
    v.base = Path("C:/notes")
    assert v._on_this_computer(Path("C:/notes/pic.png")) and not v._on_this_computer(Path(r"\\host\docs\pic.png"))


def test_the_page_follows_the_column_width(app, view):
    view.set_markdown("text\n")
    view.resize(1400, 600)
    app.processEvents()
    fmt = view.document().rootFrame().frameFormat()
    content = view.viewport().width() - fmt.leftMargin() - fmt.rightMargin()
    assert abs(content - 980) <= 1 and abs(fmt.leftMargin() - fmt.rightMargin()) <= 1
    assert Path(mdview.__file__).name == "mdview.py"


@pytest.mark.parametrize("address", [r"\\evil\s\a.png", r"\\\evil\s\a.png", "///evil/s/a.png", "////evil/s/a.png", r"/\\evil\s\a.png"])
def test_a_share_is_known_however_many_slashes_it_is_written_with(address):
    """Path on Python 3.11 shortened three or more to one, and the share counted as a folder of this disk."""
    assert not mdview.on_this_computer(address, None)
