"""The Markdown window (latheport.mdwindow with mdedit and mdfile), driven offscreen on files in tmp folders only:
the three layouts and their key, the coloured source, the page following the typing and the two sides scrolling
together (a part of a long document on the page), the writing tools, pictures pasted and dropped, find and
replace, the outline, counts, task boxes ticked on the page, saving (atomic, encoding and line endings kept),
crash drafts, changes by another program, links between files, and the share guard on every path it touches.
work\\m19\\window\\controls_19c.py takes each piece out in turn and shows its tests failing."""

import math
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QMimeData, QPoint, QSettings, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QTextCharFormat, QTextCursor
from PySide6.QtTest import QTest

from latheport import codecolour, mdedit, mdfile, mdwindow

from .test_mdview import PNG_BYTES, anchors, images


@pytest.fixture(scope="module")
def app():
    """With the house theme on, as main() opens the window (its stylesheet changes the page's sizes: a scroll test
    that passed without it failed after test_gui had put it on)."""
    from latheport import theme
    from latheport.qtdraw import app as qt_app
    a = qt_app()
    theme.apply_theme(a)
    return a


@pytest.fixture(autouse=True)
def drafts_in_tmp(monkeypatch, tmp_path):
    """Drafts go to the test's own folder, never the real %LOCALAPPDATA%."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    return tmp_path / "local" / "Latheport" / "drafts"


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)


def pump(app, ms: int = 0, until=None) -> bool:
    end = time.perf_counter() + ms / 1000
    while True:
        app.processEvents()
        if until is not None and until():
            return True
        if time.perf_counter() >= end:
            return until is None or until()
        time.sleep(0.005)


OPEN: list = []


@pytest.fixture
def make(app, tmp_path, settings):
    def made(text: str = "# Title\n\nSome words.\n", name: str = "notes.md", layout: str = "side",
             data: bytes | None = None, **kw):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if data is not None:
            path.write_bytes(data)
        else:
            path.write_text(text, encoding="utf-8", newline="")
        w = mdwindow.MarkdownWindow(path, settings=settings, layout=layout, **kw)
        w.ask_close = lambda: "discard"
        w.resize(1200, 800)
        w.show()
        pump(app, 30)
        pump(app, 5000, lambda: w.reading.whole)  # a long file is read on another thread
        OPEN.append(w)
        return w
    yield made
    while OPEN:
        w = OPEN.pop()
        try:
            w.editor.document().setModified(False)
            w.close()
        except RuntimeError:
            pass
    pump(app, 10)


def typed(app, w, text: str) -> None:
    """Real keypresses (a line break as Return; a character beyond Latin-1 as a key event carrying it: QTest.keyClicks
    with a newline or such a character ends the process)."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    w.editor.setFocus()
    for ch in text:
        if ch == "\n":
            QTest.keyClick(w.editor, Qt.Key_Return)
        elif ord(ch) > 0xFF:
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                app.sendEvent(w.editor, QKeyEvent(kind, Qt.Key_unknown, Qt.NoModifier, ch))
        else:
            QTest.keyClicks(w.editor, ch)
        app.processEvents()  # each key handled before the next, as a person types


def at_line(w, n: int, column: int = 0) -> None:
    block = w.editor.document().findBlockByNumber(n - 1)
    cur = QTextCursor(block)
    cur.setPosition(block.position() + column)
    w.editor.setTextCursor(cur)


def long_doc(sections: int = 300) -> str:
    """About 120 KB: headings, paragraphs, lists, code; a link to a definition at the very end."""
    out = ["# Long document", "", "See [the end][far] first.", ""]
    for i in range(sections):
        out += [f"## Section {i}", "", f"Paragraph {i} " + "with several words in it " * 12, "",
                f"- item {i} a", f"- item {i} b", "", "```python", f"x = {i}", "```", ""]
    out += ["[far]: https://example.com/far", ""]
    return "\n".join(out)


# ---- 1. the window and its layouts

def test_three_layouts_one_key_and_the_switch(app, make):
    w = make(layout="side")
    assert w.editor.isVisible() and w.page.isVisible()
    QTest.keyClick(w.editor, Qt.Key_L, Qt.ControlModifier)
    assert w.layout_name == "write" and w.editor.isVisible() and not w.page.isVisible()
    QTest.keyClick(w.editor, Qt.Key_L, Qt.ControlModifier)
    assert w.layout_name == "view" and w.page.isVisible() and not w.editor.isVisible()
    assert not w.tools.isVisible()  # the writing bar goes with the source
    QTest.keyClick(w.page, Qt.Key_L, Qt.ControlModifier)
    assert w.layout_name == "side"
    w.switch_buttons["view"].click()
    assert w.layout_name == "view" and w.switch_buttons["view"].isChecked()
    assert not w.switch_buttons["side"].isChecked()


def test_the_layout_is_remembered(app, make, settings):
    w = make(layout="side")
    w.set_layout("write")
    assert settings.value(mdwindow.LAYOUT_KEY) == "write"
    w2 = mdwindow.MarkdownWindow(w.path, settings=settings)
    OPEN.append(w2)
    assert w2.layout_name == "write"


def test_the_window_has_the_house_title_bar(app, make):
    w = make()
    assert w.windowFlags() & Qt.FramelessWindowHint
    assert w.caption.close is not None and w.header.isAncestorOf(w.switch)
    assert w.windowTitle() == "notes.md \u00b7 Latheport"


# ---- 2. the source editor

def fmt_at(w, line: int, column: int):
    block = w.editor.document().findBlockByNumber(line - 1)
    for r in block.layout().formats():
        if r.start <= column < r.start + r.length:
            return QTextCharFormat(r.format)
    return None


def test_the_source_is_coloured(app, make):
    text = ("# Heading\n\nSome **bold** and *em* and `code` and [a link](https://x.example).\n\n- item\n- [ ] task\n\n"
            "> quote\n\n| a | b |\n|---|---|\n\n<div class=\"x\">html</div>\n\n```python\ndef f():\n    return 1\n```\n"
            "after the fence\n")
    w = make(text)
    pump(app, 20)
    c = w.editor.highlighter.colours
    assert fmt_at(w, 1, 2).foreground().color() == QColor(c["heading"])
    assert fmt_at(w, 3, 7).fontWeight() > 500  # **bold**
    assert fmt_at(w, 3, 20).fontItalic()  # *em*
    assert fmt_at(w, 3, 29).foreground().color() == QColor(c["code"])
    assert fmt_at(w, 3, 41).foreground().color() == QColor(c["link"])
    assert fmt_at(w, 5, 0).foreground().color() == QColor(c["marker"])
    assert fmt_at(w, 6, 3).foreground().color() == QColor(c["task"])
    assert fmt_at(w, 8, 0).foreground().color() == QColor(c["quote"])
    assert fmt_at(w, 10, 0).foreground().color() == QColor(c["table"])
    assert fmt_at(w, 13, 1).foreground().color() == QColor(c["html"])
    keyword = QColor(codecolour.LIGHT["keyword"] if not w.dark else codecolour.DARK["keyword"])
    assert fmt_at(w, 16, 0).foreground().color() == keyword  # def, coloured as Python
    assert fmt_at(w, 17, 4).foreground().color() == keyword  # return
    assert fmt_at(w, 19, 0) is None  # the fence closed: plain text again


def test_far_lines_are_coloured_when_they_come_into_view(app, make):
    text = "\n".join(["# top", ""] + [f"line {i} with **bold**" for i in range(3000)] + ["", "# bottom", ""])
    w = make(text)
    pump(app, 20)
    last = w.editor.blockCount() - 1
    assert not w.editor.document().findBlockByNumber(last - 1).layout().formats()  # far away: not yet
    coloured_before = w.editor.highlighter.coloured
    assert coloured_before < 1000  # the lines near the screen only, not 3000
    w.editor.verticalScrollBar().setValue(w.editor.verticalScrollBar().maximum())
    pump(app, 20)
    assert fmt_at(w, last, 2).foreground().color() == QColor(w.editor.highlighter.colours["heading"])


def test_a_fence_typed_far_up_changes_the_lines_after_it(app, make):
    text = "\n".join(["intro", ""] + [f"word {i}" for i in range(400)]) + "\n"
    w = make(text)
    assert mdedit.next_state("```python", mdedit.NORMAL) >= mdedit.FENCE
    at_line(w, 2)
    typed(app, w, "```")
    last = w.editor.document().findBlockByNumber(300)
    assert last.userState() >= mdedit.FENCE  # every line after an open fence is in it
    w.editor.undo()
    assert w.editor.document().findBlockByNumber(300).userState() == mdedit.NORMAL


def test_line_numbers_wrap_and_font(app, make, settings):
    w = make()
    assert w.editor.gutter_width() == 0 or not w.editor.line_numbers
    w.tool_buttons["numbers"].setChecked(True)
    assert w.editor.gutter_width() > 20 and w.editor.viewportMargins().left() == w.editor.gutter_width()
    assert settings.value(mdwindow.NUMBERS_KEY) == "true"
    assert w.editor.lineWrapMode() == w.editor.LineWrapMode.WidgetWidth
    assert w.editor.font().family() in mdedit.SOURCE_FONTS or w.editor.font().styleHint() == w.editor.font().Monospace


# ---- 3. the page follows

def test_the_page_follows_typing_not_every_keypress(app, make):
    w = make("# Title\n\ntext\n")
    at_line(w, 3, 4)
    w.follow_times.clear()
    typed(app, w, " and more words")
    assert pump(app, 2000, lambda: "and more words" in w.page.toPlainText())
    assert 1 <= len(w.follow_times) < len(" and more words")  # one update for a burst of keys, not one each


def test_the_two_sides_scroll_together_both_ways(app, make):
    w = make(long_doc(60))
    pump(app, 50)
    head = next(h for h in w.reading.headings if h.text == "Section 30")
    w.editor.scroll_to_line(head.line)
    pump(app, 300, lambda: abs(w.page.line_at_y(w.page.verticalScrollBar().value() + 13) - head.line) < 1)
    assert abs(w.page.line_at_y(w.page.verticalScrollBar().value() + 13) - head.line) < 1
    top = w.page.cursorForPosition(QPoint(w.page.viewport().width() // 2, 24))
    assert "Section 30" in top.block().text()  # the heading is what the page shows at its top
    # and the page scrolled: the source follows
    other = next(h for h in w.reading.headings if h.text == "Section 10")
    y = w.page.y_for_line(other.line)
    if y is None:  # outside the part: the part moves first
        w._update_page(force=True, line=other.line)
        y = w.page.y_for_line(other.line)
    w.page.verticalScrollBar().setValue(math.ceil(y - 13))  # the heading at the top, not a pixel above it
    pump(app, 50)
    assert abs(w.editor.top_line() - other.line) < 1.5


def test_the_source_scrolls_to_the_line_asked_for_in_long_wrapped_text(app, make):
    """Every paragraph wraps over several rows and the rows above aren't laid out yet: the line asked for is still
    the one at the top, first time."""
    text = "\n".join(f"{i} " + "words that wrap over a few rows " * 12 + "\n" for i in range(400))
    w = make(text, layout="write")
    pump(app, 30)
    for line in (301, 551, 121, 701):
        w.editor.scroll_to_line(line)
        assert w.editor.firstVisibleBlock().blockNumber() + 1 == line
        assert abs(w.editor.top_line() - line) < 0.01


def test_a_new_part_on_the_page_leaves_the_source_where_it_is(app, make):
    """The page's scroll bar jumps when a new part replaces its text: that is not the reader scrolling the page,
    so the source stays put and the page is put at the source's top line."""
    w = make(long_doc(300))
    pump(app, 50)
    head = next(h for h in w.reading.headings if h.text == "Section 30")
    w.editor.scroll_to_line(head.line)
    pump(app, 100)
    top = w.editor.top_line()
    assert w.part[0] <= top <= w.part[1]
    w._update_page(force=True, line=top + 120)  # a part around a later place: the page's text is all new
    pump(app, 100)
    assert abs(w.editor.top_line() - top) < 0.5
    v = w.page.verticalScrollBar().value()
    assert abs(w.page.line_at_y(v + 13) - top) < 1


def test_a_long_document_puts_a_part_on_the_page(app, make):
    w = make(long_doc(300))
    pump(app, 50)
    assert len(w.text()) > 100_000
    first, last = w.part
    assert first == 1 and last < w._lines
    assert len(w.page.text) < len(w.text()) / 3  # what was read for the page: a part
    # the link to a definition at the very end of the file is a link in the part
    assert any(h == "https://example.com/far" for _, h in anchors(w.page))
    # scrolling the source far away moves the part
    far = next(h for h in w.reading.headings if h.text == "Section 250")
    w.editor.scroll_to_line(far.line)
    assert pump(app, 1000, lambda: w.part[0] <= far.line <= w.part[1])
    assert "Section 250" in w.page.toPlainText()


def test_typing_in_a_part_keeps_the_part_and_its_size(app, make):
    w = make(long_doc(300))
    far = next(h for h in w.reading.headings if h.text == "Section 150")
    w.editor.scroll_to_line(far.line)
    pump(app, 300, lambda: w.part[0] <= far.line <= w.part[1])
    at_line(w, far.line + 2, 3)
    w.editor.ensureCursorVisible()
    pump(app, 200)
    before = w.part
    typed(app, w, "\nnew line one\nnew line two")
    assert pump(app, 2000, lambda: "new line two" in w.page.toPlainText())
    assert w.part == (before[0], before[1] + 2)
    assert before[0] > 1 and len(w.page.text) < len(w.text()) / 3  # a part, not the whole document


def test_the_reading_keeps_up_with_lines_added_above(app, make):
    """Lines added at the top move every heading below, the ones outside the part on the page too (they are not
    read again until the part goes there)."""
    w = make(long_doc(300))
    pump(app, 50)
    far = next(h for h in w.reading.headings if h.text == "Section 250")
    assert not w.part[0] <= far.line <= w.part[1]
    at_line(w, 2)
    typed(app, w, "\n\n\n")
    pump(app, 300)
    moved = next(x for x in w.reading.headings if x.text == "Section 250")
    assert moved.line == far.line + 3
    assert w.editor.document().findBlockByNumber(moved.line - 1).text() == "## Section 250"


# ---- 4. writing tools

@pytest.mark.parametrize("tool,selected,expect", [
    ("bold", "word", "**word**"), ("italic", "word", "*word*"), ("code", "word", "`word`"),
    ("link", "word", "[word](https://)"), ("list", "", "- word"), ("task", "", "- [ ] word"),
])
def test_writing_tools(app, make, tool, selected, expect):
    w = make("word\n")
    cur = w.editor.textCursor()
    cur.setPosition(0)
    if selected:
        cur.setPosition(len(selected), QTextCursor.KeepAnchor)
    w.editor.setTextCursor(cur)
    w.tool_buttons[tool].click()
    assert w.text().split("\n")[0] == expect
    w.editor.undo()
    assert w.text() == "word\n"  # one undo step


def test_writing_tools_take_their_marks_off_again(app, make):
    w = make("word\n")
    cur = w.editor.textCursor()
    cur.setPosition(0)
    cur.setPosition(4, QTextCursor.KeepAnchor)
    w.editor.setTextCursor(cur)
    w.editor.bold()
    assert w.text() == "**word**\n"
    w.editor.bold()
    assert w.text() == "word\n"
    at_line(w, 1)
    w.editor.bullet_list()
    assert w.text() == "- word\n"
    w.editor.bullet_list()
    assert w.text() == "word\n"


def test_table_and_code_block_and_shortcuts(app, make):
    w = make("\n")
    at_line(w, 1)
    w.tool_buttons["table"].click()
    assert "| Column | Column |\n| --- | --- |\n|  |  |" in w.text()
    w2 = make("\n", name="two.md")
    at_line(w2, 1)
    w2.editor.code()
    assert w2.text().startswith("```\n\n```")
    w3 = make("word\n", name="three.md")
    cur = w3.editor.textCursor()
    cur.setPosition(0)
    cur.setPosition(4, QTextCursor.KeepAnchor)
    w3.editor.setTextCursor(cur)
    w3.editor.setFocus()
    QTest.keyClick(w3.editor, Qt.Key_B, Qt.ControlModifier)
    assert w3.text() == "**word**\n"


def mime_image() -> QMimeData:
    m = QMimeData()
    img = QImage(8, 6, QImage.Format_RGB32)
    img.fill(QColor("#336699"))
    m.setImageData(img)
    return m


def test_a_pasted_picture_is_saved_next_to_the_file_and_linked(app, make, tmp_path):
    w = make("text\n")
    (tmp_path / "picture-1.png").write_bytes(b"not mine to touch")
    at_line(w, 1, 4)
    w.editor.insertFromMimeData(mime_image())
    assert (tmp_path / "picture-1.png").read_bytes() == b"not mine to touch"  # never over a file
    saved = tmp_path / "picture-2.png"
    assert saved.is_file() and QImage(str(saved)).width() == 8
    assert "![picture-2](picture-2.png)" in w.text()
    w.editor.insertFromMimeData(mime_image())
    assert (tmp_path / "picture-3.png").is_file()


def test_a_dropped_picture_file_is_copied_or_linked(app, make, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "My photo.png").write_bytes(PNG_BYTES)
    doc = tmp_path / "doc"
    doc.mkdir()
    (doc / "My-photo.png").write_bytes(b"taken")
    inside = doc / "img"
    inside.mkdir()
    (inside / "here.png").write_bytes(PNG_BYTES)
    w = make("text\n", name="doc/notes.md")
    at_line(w, 1, 4)
    m = QMimeData()
    m.setUrls([QUrl.fromLocalFile(str(other / "My photo.png")), QUrl.fromLocalFile(str(inside / "here.png"))])
    assert w.editor.canInsertFromMimeData(m)
    w.editor.insertFromMimeData(m)
    assert (doc / "My-photo-2.png").read_bytes() == PNG_BYTES and (doc / "My-photo.png").read_bytes() == b"taken"
    assert "![My-photo-2](My-photo-2.png)" in w.text() and "![here](img/here.png)" in w.text()
    assert not (doc / "here.png").exists()  # already in the file's folder: linked, not copied
    assert (other / "My photo.png").read_bytes() == PNG_BYTES  # the original stays where it was


@pytest.fixture
def looked_at(monkeypatch):
    """Every path on another computer looked at (a stat or an open there sends the Windows sign-in)."""
    seen = []
    real_stat = os.stat

    def stat(p, *a, **k):
        if "evil" in str(p).lower():
            seen.append(str(p))
            raise FileNotFoundError(2, "not looked at in tests")
        return real_stat(p, *a, **k)
    monkeypatch.setattr(os, "stat", stat)
    real_open = open

    def opened(p, *a, **k):
        if "evil" in str(p).lower():
            seen.append(str(p))
            raise FileNotFoundError(2, "not opened in tests")
        return real_open(p, *a, **k)
    monkeypatch.setattr("builtins.open", opened)
    return seen


def test_pictures_and_links_on_another_computer_are_never_touched(app, make, looked_at):
    w = make("text\n\n[far](file:////evil/s/notes.md)\n")
    m = QMimeData()
    m.setUrls([QUrl.fromLocalFile(r"\\evil\s\a.png")])
    w.editor.insertFromMimeData(m)
    assert "on another computer" in w.message.text()
    w.follow_link(r"\\evil\s\notes.md", "")
    w.follow_link("//evil/s/notes.md", "")
    for pos, href in anchors(w.page):
        if "evil" in href:
            w.page.anchorClicked.emit(QUrl(href))
    assert looked_at == [] and w.path.name == "notes.md"
    assert not w.watcher.files() or all("evil" not in f for f in w.watcher.files())


def test_the_share_recorder_sees_a_look(looked_at):
    """The control: the recorder does catch a look at a share."""
    Path(r"\\evil\s\a.png").exists()
    assert looked_at


# ---- find and replace

def test_find_counts_case_and_whole_words(app, make):
    w = make("Cat cat category cat.\ncat\n")
    w.show_find(False)
    w.findbar.find.setText("cat")
    w._find_changed()
    assert w.findbar.count.text() == "5 found"
    w.findbar.case.setChecked(True)
    w._find_changed()
    assert w.findbar.count.text() == "4 found"
    w.findbar.word.setChecked(True)
    w._find_changed()
    assert w.findbar.count.text() == "3 found"
    at_line(w, 1)
    w.find_next(1)
    assert w.findbar.count.text() == "1 of 3" and w.editor.textCursor().selectionStart() == 4
    w.find_next(1)
    w.find_next(1)
    w.find_next(1)  # round to the first again
    assert w.findbar.count.text() == "1 of 3"
    w.find_next(-1)
    assert w.findbar.count.text() == "3 of 3"


def test_replace_one_and_all_as_one_undo(app, make):
    w = make("a cat, a cat, a cat\n")
    w.show_find(True)
    assert w.findbar.replace.isVisible() and w.findbar.all.isVisible()
    w.findbar.find.setText("cat")
    w.findbar.replace.setText("dog")
    w._find_changed()
    at_line(w, 1)
    w.find_next(1)
    w.replace_one()
    assert w.text() == "a dog, a cat, a cat\n"
    assert w.replace_all() == 2
    assert w.text() == "a dog, a dog, a dog\n" and "Replaced 2" in w.message.text()
    w.editor.undo()
    assert w.text() == "a dog, a cat, a cat\n"


def test_find_in_view_searches_the_page(app, make):
    w = make("# Title\n\nThe **word** here and [word](https://x.example).\n", layout="view")
    w.show_find(True)
    assert not w.findbar.replace.isVisible()
    w.findbar.find.setText("word")
    w._find_changed()
    assert w.findbar.count.text() == "2 found"  # the page's text, not the source's markup
    w.find_next(1)
    assert w.page.textCursor().selectedText() == "word"


# ---- the outline

def test_the_outline_lists_headings_jumps_and_follows(app, make):
    w = make(long_doc(40))
    w.tool_buttons["outline"].setChecked(True)
    pump(app, 30)
    top = w.outline.topLevelItem(0)
    assert top.text(0) == "Long document" and top.childCount() == 40
    item = top.child(25)
    assert item.text(0) == "Section 25"
    w._outline_clicked(item)
    pump(app, 50)
    line = int(item.data(0, Qt.UserRole))
    assert abs(w.editor.top_line() - line) < 1 and w.editor.textCursor().blockNumber() + 1 == line
    w.editor.scroll_to_line(next(h.line for h in w.reading.headings if h.text == "Section 31") + 2)
    pump(app, 50)
    assert w.outline.currentItem().text(0) == "Section 31"


def test_an_outline_left_open_is_filled_when_the_window_opens(app, make, settings):
    """The outline was open when the window last closed: it opens with the headings in it (it was empty: the
    window wasn't shown yet when the page was first read)."""
    settings.setValue(mdwindow.OUTLINE_KEY, "true")
    w = make(long_doc(5))
    pump(app, 30)
    assert not w.outline.isHidden()
    top = w.outline.topLevelItem(0)
    assert top is not None and top.text(0) == "Long document" and top.childCount() == 5


# ---- counts

def test_word_and_character_counts(app, make):
    w = make("# Two words\n\nA [link text](https://example.com/a-b-c) and <b>bold</b>.\n")
    pump(app, 400)
    assert w.word_count == mdedit.count_words(w.text())
    words, chars = w.word_count
    assert words == 7  # Two, words, A, link, text, and, bold: the address and the tags are not words
    assert chars == len(w.text()) - w.text().count("\n")
    assert f"{words} words" in w.counts.text()


# ---- 5. task boxes ticked on the page

def test_a_task_ticked_on_the_page_edits_its_source_line(app, make):
    w = make("# Tasks\n\n- [ ] first\n- [x] second\n")
    pump(app, 50)
    w.page.task_clicked.emit(3, True)
    assert w.text().split("\n")[2] == "- [x] first" and w.modified
    w.page.task_clicked.emit(4, False)
    assert w.text().split("\n")[3] == "- [ ] second"
    w.editor.undo()
    assert w.text().split("\n")[3] == "- [x] second"
    w.editor.undo()
    assert w.text() == "# Tasks\n\n- [ ] first\n- [x] second\n"


def test_a_task_ticked_in_view_shows_at_once(app, make):
    w = make("- [ ] first\n", layout="view")
    pump(app, 30)
    assert [n for n in images(w.page) if n.startswith("latheport-box:")] == ["latheport-box:0"]
    w.page.task_clicked.emit(1, True)
    assert [n for n in images(w.page) if n.startswith("latheport-box:")] == ["latheport-box:1"]
    assert w.text() == "- [x] first\n"
    w.page.task_clicked.emit(1, False)  # clicked again: the page knows it's ticked now
    assert w.text() == "- [ ] first\n"


# ---- 6. saving

@pytest.mark.parametrize("data,encoding,newline", [
    (b"# A\r\n\r\ncaf\xc3\xa9\r\n", "utf-8", "\r\n"),
    (b"\xef\xbb\xbf# A\n\ncaf\xc3\xa9\n", "utf-8-sig", "\n"),
    ("# A\r\n\r\ncaf\u00e9\r\n".encode("utf-16-le"), "utf-16-le", "\r\n"),
    (b"\xff\xfe" + "# A\n\ncaf\u00e9\n".encode("utf-16-le"), "utf-16-le", "\n"),
    (b"# A\n\ncaf\xe9\n", "cp1252", "\n"),
])
def test_saving_keeps_the_encoding_and_line_endings(app, make, data, encoding, newline):
    w = make(data=data)
    assert w.loaded.encoding == encoding and w.loaded.newline == newline
    assert w.text() == "# A\n\ncaf\u00e9\n"
    at_line(w, 3, 4)
    typed(app, w, "!")
    assert w.modified and w.windowTitle().startswith("\u25cf ")
    assert w.save()
    assert w.path.read_bytes() == data.replace(b"caf\xc3\xa9", b"caf\xc3\xa9!").replace(
        b"caf\xe9\n", b"caf\xe9!\n").replace("caf\u00e9".encode("utf-16-le"), "caf\u00e9!".encode("utf-16-le"))
    assert not w.modified and not w.windowTitle().startswith("\u25cf")
    assert [p.name for p in w.path.parent.iterdir() if ".tmp" in p.name] == []


def test_a_character_the_encoding_lacks_saves_as_utf8_and_says_so(app, make):
    w = make(data=b"caf\xe9\n")
    at_line(w, 1, 4)
    typed(app, w, " \u2603")
    assert w.save()
    assert w.path.read_bytes() == "caf\u00e9 \u2603\n".encode()
    assert "UTF-8" in w.message.text() and "Windows-1252" in w.message.text()


def test_a_save_that_fails_halfway_leaves_the_old_file_whole(app, make, monkeypatch):
    w = make("old text that must survive\n")
    at_line(w, 1)
    typed(app, w, "new ")

    def half(f, data):
        f.write(data[:len(data) // 2])
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(mdfile, "_write_all", half)
    assert not w.save()
    assert w.path.read_text(encoding="utf-8") == "old text that must survive\n"
    assert [p.name for p in w.path.parent.iterdir() if p.name.startswith(".notes.md")] == []
    assert w.modified and "can't be written" in w.message.text()


def test_the_replace_step_failing_leaves_the_old_file_whole(app, make, monkeypatch):
    w = make("old\n")
    typed(app, w, "x")

    def refuse(tmp, path):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(mdfile, "_put_in_place", refuse)
    assert not w.save()
    assert w.path.read_text(encoding="utf-8") == "old\n"
    assert [p for p in w.path.parent.iterdir() if p.suffix == ".tmp"] == []
    assert "open in another program" in w.message.text()


def test_closing_with_unsaved_changes_asks(app, make):
    w = make("text\n")
    typed(app, w, "more ")
    asked = []
    w.ask_close = lambda: (asked.append(1), "cancel")[1]
    assert not w.close() and w.isVisible() and asked
    w.ask_close = lambda: "save"
    assert w.close()
    assert w.path.read_text(encoding="utf-8") == "more text\n"


# ---- crash drafts

def test_a_draft_is_kept_and_offered_after_a_crash(app, make, drafts_in_tmp, settings):
    w = make("saved text\n")
    typed(app, w, "unsaved ")
    assert w._draft.isActive()  # kept a few seconds after the change
    w.keep_draft()
    draft = mdfile.draft_path(w.path)
    assert draft.parent == drafts_in_tmp and draft.is_file()
    # the crash: the window goes without closing (no question, no save)
    w.hide()
    w.editor.document().setModified(False)
    OPEN.remove(w)
    w.deleteLater()
    pump(app, 10)
    again = mdwindow.MarkdownWindow(w.path, settings=settings, layout="side")
    again.ask_close = lambda: "discard"
    OPEN.append(again)
    assert again.banner.kind == "draft" and again.text() == "saved text\n"
    again.banner.buttons["Restore them"].click()
    assert again.text() == "unsaved saved text\n" and again.modified
    again.editor.undo()
    assert again.text() == "saved text\n"
    again.editor.redo()
    assert again.save() and not draft.exists()


def test_a_draft_thrown_away_is_gone_and_discarding_on_close_removes_it(app, make, settings):
    w = make("saved\n")
    typed(app, w, "x")
    w.keep_draft()
    w2 = mdwindow.MarkdownWindow(w.path, settings=settings, layout="side")
    w2.ask_close = lambda: "discard"
    OPEN.append(w2)
    w2.banner.buttons["Throw them away"].click()
    assert not mdfile.draft_path(w.path).exists()
    w.keep_draft()
    assert mdfile.draft_path(w.path).exists()
    w.ask_close = lambda: "discard"
    assert w.close()
    assert not mdfile.draft_path(w.path).exists()


def left_draft(app, make, text="lost words\n"):
    """A file whose unsaved text was kept when its window went without closing, open again with the offer unanswered."""
    w = make("saved\n")
    mdfile.write_draft(w.path, text, w.loaded.digest)
    w.editor.document().setModified(False)
    return w.path


def open_again(app, path, settings):
    w = mdwindow.MarkdownWindow(path, settings=settings, layout="side")
    w.ask_close = lambda: "discard"
    w.show()
    pump(app, 10)
    OPEN.append(w)
    return w


def test_an_offered_draft_stays_until_it_is_answered(app, make, settings):
    path = left_draft(app, make)
    w = open_again(app, path, settings)
    assert w.banner.kind == "draft" and w.close()  # closed without an answer
    w = open_again(app, path, settings)
    assert w.banner.kind == "draft"
    typed(app, w, "new ")  # typing on without one: both are kept
    w.keep_draft()
    assert w.close()  # and what was typed is thrown away
    w = open_again(app, path, settings)
    typed(app, w, "saved over ")
    assert w.save() and w.close()  # or saved
    w = open_again(app, path, settings)
    assert w.banner.kind == "draft" and w.text() == "saved over saved\n"
    w.banner.buttons["Restore them"].click()
    assert w.text() == "lost words\n" and w.modified
    assert w.save() and mdfile.read_draft(path) is None


def test_a_crash_with_an_offer_unanswered_keeps_both_texts(app, make, settings):
    path = left_draft(app, make)
    w = open_again(app, path, settings)
    typed(app, w, "new ")
    w.keep_draft()
    w.keep_draft()
    w.hide()  # the crash
    w.editor.document().setModified(False)
    OPEN.remove(w)
    w.deleteLater()
    pump(app, 10)
    w = open_again(app, path, settings)
    w.banner.buttons["Restore them"].click()
    assert w.text() == "new saved\n" and "the changes kept before them" in w.message.text()
    w.editor.undo()
    assert w.text() == "lost words\n"
    w.editor.undo()
    assert w.text() == "saved\n"


def test_restoring_after_typing_brings_the_offered_text_and_not_what_was_typed(app, make, settings):
    w = open_again(app, left_draft(app, make), settings)
    typed(app, w, "new ")
    w.keep_draft()
    w.banner.buttons["Restore them"].click()
    assert w.text() == "lost words\n"
    w.editor.undo()
    assert w.text() == "new saved\n"


def test_the_draft_folder_is_on_the_uninstallers_list(tmp_path):
    from latheport import footprint
    roots = footprint.Roots(appdata=tmp_path / "roaming", local=tmp_path / "local", temp=tmp_path / "temp",
                            programs=tmp_path / "programs")
    d = tmp_path / "local" / "Latheport" / "drafts"
    d.mkdir(parents=True)
    (d / "abc.json").write_text("{}", encoding="utf-8")
    found = [t for t in footprint.found(roots) if t.entry == "markdown-drafts"]
    assert found and Path(found[0].where) == d


# ---- 7. changes by another program

def test_an_outside_change_with_nothing_unsaved_reloads(app, make):
    w = make("one\n")
    w.path.write_text("two\n", encoding="utf-8")
    w.check_outside()
    assert w.text() == "two\n" and not w.modified
    assert "Reloaded" in w.message.text()


def test_an_outside_change_with_unsaved_changes_asks(app, make):
    w = make("line one\nline two\n")
    typed(app, w, "mine ")
    w.path.write_text("theirs\nline two\n", encoding="utf-8")
    w.check_outside()
    assert w.banner.kind == "outside" and w.text() == "mine line one\nline two\n"
    assert set(w.banner.buttons) == {"Keep mine", "Load theirs", "Compare side by side"}
    w.banner.buttons["Compare side by side"].click()
    assert w.compare.isVisible() and w.compare.toPlainText() == "theirs\nline two\n"
    assert w.diff == ([0], [0])
    w.banner.buttons["Keep mine"].click()
    assert w.text() == "mine line one\nline two\n" and not w.compare.isVisible()
    assert w.path.read_text(encoding="utf-8") == "theirs\nline two\n"  # nothing written over by itself
    w.check_outside()
    assert w.banner.kind == ""  # theirs was seen: not asked again
    assert w.save() and w.path.read_text(encoding="utf-8") == "mine line one\nline two\n"


def test_load_theirs_and_undo_back_to_mine(app, make):
    w = make("line\n")
    typed(app, w, "mine ")
    w.path.write_text("theirs\n", encoding="utf-8")
    w.check_outside()
    w.banner.buttons["Load theirs"].click()
    assert w.text() == "theirs\n" and not w.modified
    w.editor.undo()
    assert w.text() == "mine line\n"


def test_a_deleted_or_renamed_file_is_noticed(app, make):
    w = make("text\n")
    w.path.rename(w.path.with_name("moved.md"))
    w.check_outside()
    assert w.banner.kind == "gone" and w.text() == "text\n"
    w.banner.buttons["Save"].click()
    assert w.path.read_text(encoding="utf-8") == "text\n" and w.banner.kind == ""


def test_the_file_watcher_notices_a_change(app, make):
    w = make("one\n")
    assert str(w.path) in w.watcher.files()
    time.sleep(0.05)
    w.path.write_text("two\n", encoding="utf-8")
    assert pump(app, 4000, lambda: w.text() == "two\n")


def test_our_own_save_is_not_an_outside_change(app, make):
    w = make("one\n")
    typed(app, w, "x")
    assert w.save()
    pump(app, 400)
    w.check_outside()
    assert w.banner.kind == "" and "Reloaded" not in w.message.text()


# ---- 8. links

def test_a_link_to_another_file_opens_here_and_back_returns(app, make, tmp_path):
    (tmp_path / "other.md").write_text("# Other\n\n" + "filler\n\n" * 80 + "## Part\n\nend\n", encoding="utf-8")
    w = make("# Start\n\n[other](other.md#part)\n")
    links = [h for _, h in anchors(w.page) if h.startswith("other.md")]
    assert links == ["other.md#part"]
    w.page.anchorClicked.emit(QUrl("other.md#part"))
    pump(app, 50)
    assert w.path.name == "other.md" and w.back.isVisible() and w.text().startswith("# Other")
    w.go_back()
    pump(app, 30)
    assert w.path.name == "notes.md" and not w.back.isVisible()


def test_leaving_by_a_link_asks_about_unsaved_changes(app, make, tmp_path):
    (tmp_path / "other.md").write_text("# Other\n", encoding="utf-8")
    w = make("[other](other.md)\n")
    typed(app, w, "x")
    w.ask_close = lambda: "cancel"
    w.follow_link(str(tmp_path / "other.md"), "")
    assert w.path.name == "notes.md" and w.modified
    w.ask_close = lambda: "save"
    w.follow_link(str(tmp_path / "other.md"), "")
    assert w.path.name == "other.md"
    assert (tmp_path / "notes.md").read_text(encoding="utf-8").startswith("x")


def test_web_links_open_only_on_click_and_web_pictures_wait(app, make):
    opened, fetched = [], []
    w = make("[site](https://example.com/a) ![pic](https://example.com/p.png) [bad](javascript:alert(1))\n",
             open_web=opened.append)
    w.page.fetch = lambda url: fetched.append(url) or PNG_BYTES
    pump(app, 50)
    assert opened == [] and fetched == []
    assert w.page.held_pictures() == ["https://example.com/p.png"]
    w.page.anchorClicked.emit(QUrl("https://example.com/a"))
    assert opened == ["https://example.com/a"]
    w._web("javascript:alert(1)")
    assert opened == ["https://example.com/a"]


# ---- 9. a way to open it

def test_it_opens_from_the_command_line(app, tmp_path, monkeypatch):
    assert mdwindow.main([]) == 2
    assert mdwindow.main([str(tmp_path / "missing.md")]) == 2
    f = tmp_path / "x.md"
    f.write_text("# X\n", encoding="utf-8")
    shown = []
    monkeypatch.setattr(type(app), "exec", lambda self: shown.extend(mdwindow._OPEN) or 0)
    monkeypatch.setattr(mdwindow, "QSettings", lambda *a: QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat))
    assert mdwindow.main([str(f)]) == 0
    assert shown and shown[-1].path == f.resolve() and shown[-1].isVisible()
    for win in shown:
        win.close()


# ---- mdfile on its own

def test_decode_tells_the_encodings_and_line_endings_apart():
    cases = [(b"a\r\nb\r\n", "utf-8", "\r\n"), (b"a\rb\r", "utf-8", "\r"), (b"a\nb\r\nc\n", "utf-8", "\n"),
             (b"\xef\xbb\xbfa\n", "utf-8-sig", "\n"), ("ab\n".encode("utf-16-be"), "utf-16-be", "\n"),
             (b"\xe9t\xe9\n", "cp1252", "\n")]
    for data, enc, nl in cases:
        got = mdfile.decode(data)
        assert (got.encoding, got.newline) == (enc, nl), data
        assert "\r" not in got.text
        again, _used = mdfile.encode(got.text, got)
        assert again == data or nl == "\n" and b"\r" in data, data


def test_picture_names_are_never_taken():
    import tempfile
    with tempfile.TemporaryDirectory(prefix="latheport-test-") as d:
        folder = Path(d)
        assert mdfile.picture_name(folder, "", "png").name == "picture-1.png"
        (folder / "picture-1.png").write_bytes(b"")
        assert mdfile.picture_name(folder, "", "png").name == "picture-2.png"
        assert mdfile.picture_name(folder, "a b?.JPG", ".JPG").name == "a-b.jpg"
        (folder / "x.png").write_bytes(b"")
        assert mdfile.picture_name(folder, "x.png", "png").name == "x-2.png"
        assert mdfile.relative_link(folder, folder / "sub dir" / "p.png") == "sub%20dir/p.png"
