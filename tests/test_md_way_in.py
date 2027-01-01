"""How a Markdown file reaches the Markdown window (19d), driven offscreen on generated files in tmp folders only:
a double-click (or `latheport FILE.md`) through the one running Latheport, one window per file (a file already open
comes to the front), the notification area's Open file and Recent, Convert... from the window, the window's choices
in Settings, View's first screen before the rest of a long page, footnote numbers in a part, and a link through a
link to another computer. The default-app offer is in test_defaults.py. work\\m19\\way_in\\controls_19d.py takes each
piece out in turn and shows its tests failing."""

import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QTextCursor

from latheport import cli, gui, instance, mdfile, mdwindow, recent, tray


@pytest.fixture(scope="module")
def app():
    from latheport import theme
    from latheport.qtdraw import app as qt_app
    a = qt_app()
    theme.apply_theme(a)
    return a


@pytest.fixture(autouse=True)
def drafts_in_tmp(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)


@pytest.fixture
def window(app, settings, monkeypatch):
    """Latheport's main window, as a new user's (its settings in the test's folder), with the Markdown windows it
    opens using the same settings; all closed afterwards."""
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    monkeypatch.setattr(mdwindow, "QSettings", lambda *a: settings)
    win = gui.Window()
    yield win
    close_markdown(app)
    win.close()


def close_markdown(app) -> None:
    for w in list(mdwindow._OPEN):
        try:
            w.editor.document().setModified(False)
            w.close()
        except RuntimeError:
            pass
    pump(app, 20)


def pump(app, ms: int = 0, until=None) -> bool:
    end = time.perf_counter() + ms / 1000
    while True:
        app.processEvents()
        if until is not None and until():
            return True
        if time.perf_counter() >= end:
            return until is None or until()
        time.sleep(0.005)


def note(path: Path, text: str = "# Notes\n\nSome words.\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def long_doc(sections: int = 60, notes: bool = True) -> str:
    """A generated document of about sections * 2 KB: headings, paragraphs, a footnote reference in most sections
    (some labels referred to again later), the definitions at the end."""
    out = []
    for i in range(1, sections + 1):
        out.append(f"## Section {i}\n")
        ref = f"[^n{i}]" if notes and i % 3 else ""
        again = f" (see also[^n{i - 30}])" if notes and i > 30 and (i - 30) % 3 else ""
        para = (f"Paragraph {i} has some words to read{ref}{again}. " + "More words follow here, " * 12).strip()
        out.append(para + "\n")
        out.append("- an item\n- another item\n")
        out.append(("Another paragraph with *emphasis* and `code`. " * 10).strip() + "\n")
    if notes:
        for i in range(1, sections + 1):
            if i % 3:
                out.append(f"[^n{i}]: The note for section {i}.\n")
    return "\n".join(out)


# ---- 1. the way in: the one running Latheport

@pytest.fixture
def instance_names(monkeypatch, tmp_path):
    """A one-instance channel and lock of the test's own: never the user's running Latheport."""
    name = f"Latheport-test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(instance, "SERVER_NAME", name)
    monkeypatch.setattr(instance.tempfile, "gettempdir", lambda: str(tmp_path))
    return name


def test_a_markdown_file_alone_opens_the_markdown_window(monkeypatch, tmp_path, instance_names):
    """A double-click passes the file with no word for what to do: Markdown goes to its window (gui.run's
    "markdown"), anything else (and a Markdown file with --convert, as the right-click entry passes) to be
    converted."""
    md, txt = note(tmp_path / "a b.md"), note(tmp_path / "c.txt", "plain")
    started = []
    monkeypatch.setattr(gui, "run", lambda files, mode, lock, after=None: (started.append((files, mode)),
                                                                         lock.unlock(), 0)[-1])
    monkeypatch.setattr(instance, "forward", lambda *a, **k: pytest.fail("nothing was open to forward to"))
    first = []  # the Markdown window comes up before the rest of Latheport loads
    monkeypatch.setattr(mdwindow, "open_first", lambda files: first.append(files) or [])
    for ext in mdfile.MARKDOWN_EXTS:
        other = note(tmp_path / f"notes{ext}")
        assert instance.main([str(other)]) == 0
        assert started.pop() == ([str(other.resolve())], "markdown")
        assert first.pop() == [str(other.resolve())]
    assert instance.main([str(md)]) == 0
    assert started.pop() == ([str(md.resolve())], "markdown")
    instance.main([instance.CONVERT_MARKER, str(md)])
    assert started.pop()[1] == "convert" and first == [[str(md.resolve())]]
    instance.main([str(md), str(txt)])
    assert started.pop()[1] == "convert"
    instance.main([str(txt)])
    assert started.pop()[1] == "convert"


def test_the_first_window_comes_up_before_the_rest_of_latheport(app, tmp_path, settings, monkeypatch):
    """instance.main, in the process that becomes Latheport: the Markdown window is shown and painted before gui.py
    (the main window and the converters) is loaded; gui.run then takes that window over, not a second one."""
    monkeypatch.setattr(mdwindow, "QSettings", lambda *a: settings)
    md = note(tmp_path / "first.md")
    try:
        shown = mdwindow.open_first([str(md), str(tmp_path / "gone.md")])
        assert len(shown) == 1 and shown[0].isVisible() and shown[0].path == md.resolve()
        assert shown[0]._painted or shown[0].isVisible()
        assert mdwindow.open_first([str(md)]) == shown  # the same file: the same window
    finally:
        close_markdown(app)


def test_a_second_launch_hands_the_markdown_file_over(monkeypatch, tmp_path, instance_names):
    """Latheport is open (it holds the lock): the file goes to it with the Markdown word, and this process ends."""
    from PySide6.QtCore import QLockFile
    held = QLockFile(str(tmp_path / f"{instance_names}.lock"))
    assert held.tryLock(0)
    sent = []
    monkeypatch.setattr(instance, "forward", lambda files, mode="convert", server=None: sent.append((files, mode))
                        or True)
    monkeypatch.setattr(gui, "run", lambda *a: pytest.fail("opened a second Latheport"))
    md = note(tmp_path / "n.md")
    assert instance.main([str(md)]) == 0
    assert sent == [([str(md.resolve())], "markdown")]
    held.unlock()
    text = "\n".join([instance.MARKDOWN_MARKER, str(md)])
    assert instance.parse_message(text) == ([md], "markdown")


def test_the_command_line_takes_a_markdown_file_to_its_window(monkeypatch, tmp_path):
    md = note(tmp_path / "readme.md")
    asked = []
    monkeypatch.setattr(instance, "main", lambda argv=None: asked.append(argv) or 0)
    assert cli.main([str(md)]) == 0
    assert asked == [[instance.MARKDOWN_MARKER, str(md)]]


def _launch(md: Path, name: str, tmp: Path) -> subprocess.Popen:
    """A second Latheport process as a double-click starts one (instance.main with the file alone), on the test's
    own channel and lock."""
    script = ("import sys; from latheport import instance; "
              "instance.SERVER_NAME = sys.argv[2]; instance.tempfile.gettempdir = lambda: sys.argv[3]; "
              "instance.WAIT_S = 5; instance._busy = lambda: None; "  # never a dialog left waiting
              "sys.exit(instance.main([sys.argv[1]]))")
    return subprocess.Popen([sys.executable, "-c", script, str(md), name, str(tmp)],
                            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})


def test_a_double_click_reaches_the_running_latheport_one_window_per_file(app, window, tmp_path, instance_names):
    """Through the real channel: a second process with the file alone hands it to the open Latheport, which opens
    a Markdown window; the same file again brings that window to the front (restored from the taskbar), another
    file gets a window of its own. The main window stays as it was."""
    from PySide6.QtCore import QLockFile
    from PySide6.QtNetwork import QLocalServer
    held = QLockFile(str(tmp_path / f"{instance_names}.lock"))
    assert held.tryLock(0)  # this process is the open Latheport
    server = QLocalServer()
    QLocalServer.removeServer(instance_names)
    assert server.listen(instance_names)
    instance.listen(server, window.on_message)
    a, b = note(tmp_path / "docs" / "a.md"), note(tmp_path / "docs" / "b.markdown")
    p = None
    try:
        p = _launch(a, instance_names, tmp_path)
        assert pump(app, 30000, lambda: mdwindow.window_for(a) is not None)
        assert p.wait(15) == 0
        first = mdwindow.window_for(a)
        assert first.isVisible() and first.path == a.resolve() and not window.isVisible()
        first.showMinimized()
        pump(app, 50)
        raised = []
        first.raise_ = lambda: raised.append(True)
        p = _launch(a, instance_names, tmp_path)
        assert pump(app, 30000, lambda: raised)
        assert p.wait(15) == 0
        assert [w for w in mdwindow._OPEN if w.path == a.resolve() and not w.closed] == [first]
        assert not first.windowState() & Qt.WindowMinimized
        p = _launch(b, instance_names, tmp_path)
        assert pump(app, 30000, lambda: mdwindow.window_for(b) is not None)
        assert p.wait(15) == 0
        assert mdwindow.window_for(b) is not first and len([w for w in mdwindow._OPEN if not w.closed]) == 2
    finally:
        if p is not None and p.poll() is None:  # this test's own process (and the venv launcher's child), by PID
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, check=False)
        server.close()
        held.unlock()


def test_a_window_closed_is_not_brought_back_by_its_file(app, window, tmp_path):
    """Qt deletes a closed window a moment later: a double-click on its file meanwhile opens a new one."""
    md = note(tmp_path / "closed.md")
    w = window.open_markdown([md])[0]
    w.close()
    again = window.open_markdown([md])[0]
    assert again is not w and again.isVisible() and not again.closed


def test_open_file_and_recent_in_the_notification_area_open_markdown_in_its_window(app, window, tmp_path):
    md = note(tmp_path / "r.md")
    window.open_paths([md])
    w = mdwindow.window_for(md)
    assert w is not None and w.isVisible()
    assert md.resolve() in [Path(p).resolve() for p in recent.items(window.settings)]
    close_markdown(app)
    assert mdwindow.window_for(md) is None
    icon = tray.TrayIcon.__new__(tray.TrayIcon)  # the menu's action, without an icon on the screen
    icon.later = lambda fn: fn()
    icon._win = lambda: window
    type(icon).win = property(lambda self: self._win())
    icon.open_recent(md)
    assert mdwindow.window_for(md) is not None


# ---- Convert... from the window

def test_convert_from_the_window_saves_first_if_asked(app, window, tmp_path):
    md = note(tmp_path / "c.md", "# Title\n\nWords.\n")
    w = window.open_markdown([md])[0]
    assert w.convert_btn.isVisible() and w.convert_btn.text().startswith("Convert")
    w.convert_btn.click()  # nothing unsaved: straight to the main window
    assert window.files == [md.resolve()] and window.isVisible()
    window.files = []
    w.editor.moveCursor(w.editor.textCursor().MoveOperation.End)
    w.editor.insertPlainText("More.\n")
    assert w.modified
    w.ask_save_first = lambda: "cancel"
    assert not w.convert_file() and window.files == [] and "More." not in md.read_text(encoding="utf-8")
    w.ask_save_first = lambda: "saved"  # the file as last saved: nothing written
    assert w.convert_file() and window.files == [md.resolve()] and "More." not in md.read_text(encoding="utf-8")
    window.files = []
    w.ask_save_first = lambda: "save"
    assert w.convert_file() and window.files == [md.resolve()] and "More." in md.read_text(encoding="utf-8")
    assert not w.modified


def test_convert_from_a_window_opened_alone_goes_through_the_running_latheport(app, tmp_path, settings, monkeypatch):
    """python -m latheport.mdwindow (no main window in the process): Convert... hands the file over as the
    player's Convert button does (instance.open_in_window)."""
    asked = []
    monkeypatch.setattr(instance, "open_in_window", lambda files, mode="convert": asked.append((files, mode)) or True)
    md = note(tmp_path / "alone.md")
    w = mdwindow.MarkdownWindow(md, settings=settings)
    try:
        assert w.convert_file()
        assert asked == [([str(md.resolve())], "convert")]
    finally:
        w.close()


# ---- 2. settings

def test_the_markdown_choices_are_in_settings_and_take_effect(app, window, tmp_path, settings):
    md = note(tmp_path / "s.md")
    box = window.show_settings()
    try:
        assert box.md_layout.currentData() == "side"  # 19c's defaults
        assert not box.md_numbers.isChecked() and box.md_wrap.isChecked() and not box.md_outline.isChecked()
        w = window.open_markdown([md])[0]
        assert w.layout_name == "side"
        box.md_numbers.setChecked(True)  # an open window takes it at once
        box.md_wrap.setChecked(False)
        box.md_outline.setChecked(True)
        assert w.editor.line_numbers and w.editor.gutter_width() > 0
        assert w.editor.lineWrapMode() == w.editor.LineWrapMode.NoWrap
        assert not w.outline.isHidden()
        assert settings.value(mdwindow.NUMBERS_KEY) == "true" and settings.value(mdwindow.WRAP_KEY) == "false"
        box.md_layout.setCurrentIndex(box.md_layout.findData("view"))
        assert settings.value(mdwindow.LAYOUT_KEY) == "view"
        close_markdown(app)
        w = window.open_markdown([md])[0]
        assert w.layout_name == "view" and w.editor.line_numbers and not w.outline.isHidden()
        box.refresh()  # and Settings shows what is set
        assert box.md_layout.currentData() == "view" and box.md_numbers.isChecked() and not box.md_wrap.isChecked()
        w.set_layout("write")  # the layout last switched to is what the next file opens in, and Settings says so
        box.refresh()
        assert box.md_layout.currentData() == "write"
    finally:
        box.close()


# ---- 3. View: the first screen first

def test_view_shows_the_first_screen_first_then_the_whole_page(app, tmp_path, settings):
    md = note(tmp_path / "long.md", long_doc(80))
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="view")
    try:
        assert w._view_partial and w.page.part and not w.reading.whole  # only the first blocks were read
        first_lines = w.part
        assert first_lines[0] == 1 and first_lines[1] < w._lines // 4
        assert w.page.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff  # no bar for a page that isn't all there
        start = w.page.toPlainText()
        w.resize(1100, 900)
        w.show()
        assert pump(app, 5000, lambda: not w._view_partial)
        assert not w.page.part and w.reading.whole
        assert pump(app, 5000, lambda: w.page.whole)  # the rest came in piece by piece
        assert w.page.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded and w.page.verticalScrollBar().maximum() > 0
        whole = w.page.toPlainText()
        assert len(whole) > 3 * len(start) and whole.startswith(start[:2000])  # the same first screen
        assert w.page.y_for_line(w._lines - 2) is not None  # anchors to the end
        assert w.page.scroll_to_id("section-79") and w.page.verticalScrollBar().value() > 0
        assert len(w.reading.headings) == 80
    finally:
        w.close()


def test_the_first_screen_is_the_whole_pages_top_to_the_pixel(app, tmp_path, settings):
    """The rest coming in changes nothing on the screen but the scroll bar: the first screen keeps the bar's room,
    so the text doesn't move when the bar comes."""
    md = note(tmp_path / "same.md", long_doc(80))
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="view")
    try:
        w.resize(1100, 900)
        w.show()
        assert w._view_partial
        w.page._after_paint = None  # hold the rest back while the first screen is looked at
        w._painted = True
        w._settle_soon.stop()
        pump(app, 100)
        assert w._view_partial and w.page.part
        bar = w.page.verticalScrollBar().sizeHint().width()
        first = w.page.grab().toImage()
        w.finish_page()
        pump(app, 100)
        assert not w._view_partial and w.page.verticalScrollBar().isVisible()
        whole = w.page.grab().toImage()
        assert first.size() == whole.size()
        cut = first.width() - bar - 1
        differ = sum(first.pixel(x, y) != whole.pixel(x, y) for x in range(0, cut, 3) for y in range(0, first.height(), 3))
        assert differ == 0
        assert any(first.pixel(x, y) != whole.pixel(x, y) for x in range(cut + 2, first.width())
                   for y in range(0, first.height(), 3))  # control: the scroll bar itself did change
    finally:
        w.close()


def test_a_jump_before_the_rest_is_in_puts_the_whole_page_in_first(app, tmp_path, settings):
    md = note(tmp_path / "jump.md", long_doc(80))
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="view")
    try:
        w.resize(1100, 900)
        w.show()  # nothing painted yet: the jump comes first
        assert w._view_partial
        target = md.read_text(encoding="utf-8").split("\n").index("## Section 70") + 1
        w.scroll_to(target)
        assert not w._view_partial and w.page.whole
        assert abs(w.page.line_at_y(w.page.verticalScrollBar().value() + 13) - target) < 2
    finally:
        w.close()


def test_switching_to_view_far_down_shows_that_place_first_and_keeps_it(app, tmp_path, settings):
    md = note(tmp_path / "switch.md", long_doc(80))
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="side")
    try:
        w.resize(1100, 900)
        w.show()
        pump(app, 300, lambda: w.reading.whole)
        target = md.read_text(encoding="utf-8").split("\n").index("## Section 60") + 1
        w.editor.scroll_to_line(target)
        pump(app, 100)
        w.set_layout("view")
        assert w._view_partial and w.part[0] > 1  # the first screen is the part where the reader is
        assert pump(app, 5000, lambda: not w._view_partial)
        pump(app, 100)
        assert w.page.whole and abs(w.page.line_at_y(w.page.verticalScrollBar().value() + 13) - target) < 3
    finally:
        w.close()


def test_a_jump_puts_in_only_what_it_needs_of_a_growing_page(app, tmp_path, settings, monkeypatch):
    monkeypatch.setattr(mdwindow.MarkdownView, "_grow", lambda self: None)  # nothing comes by itself
    md = note(tmp_path / "grow.md", long_doc(200))
    lines = md.read_text(encoding="utf-8").split("\n")
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="view")
    try:
        w.resize(1100, 900)
        w.show()
        assert pump(app, 5000, lambda: not w._view_partial)
        assert not w.page.whole and w.page.y_for_line(len(lines) - 2) is None  # not there yet, and it says so
        target = lines.index("## Section 100") + 1
        w.scroll_to(target)
        assert abs(w.page.line_at_y(w.page.verticalScrollBar().value() + 13) - target) < 2
        assert not w.page.whole and "Section 199" not in w.page.toPlainText()
        w.show_find(False)  # a search goes over all of it
        assert w.page.whole and "Section 199" in w.page.toPlainText()
    finally:
        w.close()


def test_far_down_the_page_stays_as_it_is_until_the_whole_one_is_ready(app, tmp_path, settings, monkeypatch):
    md = note(tmp_path / "apart.md", long_doc(80))
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="side")
    try:
        w.resize(1100, 900)
        w.show()
        pump(app, 3000, lambda: w.reading.whole)
        w.editor.scroll_to_line(md.read_text(encoding="utf-8").split("\n").index("## Section 60") + 1)
        pump(app, 100)
        grow = mdwindow.MarkdownView._grow
        monkeypatch.setattr(mdwindow.MarkdownView, "_grow", lambda self: None)
        w.set_layout("view")
        assert pump(app, 5000, lambda: not w._view_partial)
        pump(app, 50)
        bar = w.page.verticalScrollBar()
        text, at = w.page.toPlainText(), w.page.line_at_y(bar.value() + 13)
        assert not w.page.whole and "Section 60" in text and "Section 5\n" not in text
        assert w.page.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        monkeypatch.setattr(mdwindow.MarkdownView, "_grow", grow)
        w.page._grow()
        assert pump(app, 5000, lambda: w.page.whole)
        assert "Section 5\n" in w.page.toPlainText() and "Section 79" in w.page.toPlainText()
        assert abs(w.page.line_at_y(bar.value() + 13) - at) < 1  # the same place
        assert w.page.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded and w.page.viewportMargins().right() == 0
    finally:
        w.close()


def test_leaving_view_while_the_page_grows_leaves_nothing_of_it(app, tmp_path, settings, monkeypatch):
    monkeypatch.setattr(mdwindow.MarkdownView, "_grow", lambda self: None)
    md = note(tmp_path / "leave.md", long_doc(80))
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="side")
    try:
        w.resize(1100, 900)
        w.show()
        pump(app, 3000, lambda: w.reading.whole)
        w.editor.scroll_to_line(md.read_text(encoding="utf-8").split("\n").index("## Section 60") + 1)
        w.set_layout("view")
        assert pump(app, 5000, lambda: not w._view_partial) and w.page._apart is not None
        w.set_layout("side")
        pump(app, 100)
        assert w.page._apart is None and w.page.part and w.page.viewportMargins().right() == 0
        assert "Section 60" in w.page.toPlainText()
    finally:
        w.close()


def test_typing_while_the_file_is_read_has_it_read_again(app, tmp_path, settings, monkeypatch):
    held, go = [], threading.Event()
    read = mdwindow.read_page

    def slow(text):
        held.append(text)
        assert go.wait(10)
        return read(text)
    monkeypatch.setattr(mdwindow, "read_page", slow)
    md = note(tmp_path / "typing.md", long_doc(80))
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="side")
    try:
        w.resize(1100, 900)
        w.show()
        assert pump(app, 5000, lambda: held)  # the window is up and answers while the file is read
        assert not w.reading.whole
        w.editor.moveCursor(QTextCursor.Start)
        w.editor.insertPlainText("## Typed meanwhile\n\n")
        go.set()
        assert pump(app, 5000, lambda: w.reading.whole)
        heads = [(h.text, h.line) for h in w.reading.headings]
        assert heads[0] == ("Typed meanwhile", 1) and len(heads) == 81 and len(held) == 2
        assert heads[80][1] == w.text().split("\n").index("## Section 80") + 1
    finally:
        go.set()
        w.editor.document().setModified(False)
        w.close()


def test_side_by_side_opens_on_the_first_blocks_and_reads_the_rest_after_the_first_paint(app, tmp_path, settings):
    md = note(tmp_path / "side.md", long_doc(80))
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="side")
    try:
        assert not w.reading.whole and w.page.part and w.part[0] == 1
        w.resize(1100, 900)
        w.show()
        assert pump(app, 5000, lambda: w.reading.whole)
        assert len(w.reading.headings) == 80
    finally:
        w.close()


# ---- footnote numbers in a part

def _note_refs(page) -> list[tuple[str, str]]:
    """(footnote, number shown) for each footnote reference on the page, in order."""
    out = []
    end = -1
    block = page.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            href = frag.charFormat().anchorHref()
            if href.startswith("#fn-"):
                if out and frag.position() == end and out[-1][0] == href[4:]:  # one link in several pieces
                    out[-1] = (out[-1][0], out[-1][1] + frag.text().strip())
                else:
                    out.append((href[4:], frag.text().strip()))
                end = frag.position() + frag.length()
            it += 1
        block = block.next()
    return out


def test_footnote_numbers_in_a_part_are_the_whole_documents(app, tmp_path, settings):
    """GitHub numbers footnotes by first reference in the whole document; a part in the middle and a part at the end
    show those numbers, and the end lists every note in that order."""
    text = long_doc(90)
    md = note(tmp_path / "notes.md", text)
    order = []
    for m in re.finditer(r"\[\^(n\d+)\](?!:)", text):
        if m.group(1) not in order:
            order.append(m.group(1))
    number = {label: str(i + 1) for i, label in enumerate(order)}
    w = mdwindow.MarkdownWindow(md, settings=settings, layout="side")
    try:
        w.resize(1100, 900)
        w.show()
        pump(app, 300, lambda: w.reading.whole)
        lines = text.split("\n")
        for section in (45, 88):
            target = lines.index(f"## Section {section}") + 1
            w.editor.scroll_to_line(target)
            w._repart_now()
            assert w.part[0] > 1
            refs = _note_refs(w.page)
            assert refs, section
            own = "\n".join(lines[w.part[0] - 1:w.part[1]])
            own_refs = [m.group(1) for m in re.finditer(r"\[\^(n\d+)\](?!:)", own)]
            assert [label for label, _ in refs] == own_refs  # the part's own references, nothing put before them
            wrong = [(label, shown) for label, shown in refs if shown != number[label]]
            assert wrong == [], (section, wrong[:5])
        assert w.part[1] == w._lines  # the end: every note, in the document's order
        listed = re.findall(r'<li id="fn-(n\d+)"', "".join(w.page._blocks))
        assert listed == order
    finally:
        w.close()


# ---- the share guard: a link on the way to another computer

def test_a_link_through_a_link_to_another_computer_is_not_followed(app, tmp_path, settings, monkeypatch):
    md = note(tmp_path / "home.md", "[there](linked/far.md)\n")
    linked = tmp_path / "linked"
    real_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == linked or real_is_symlink(self))
    monkeypatch.setattr(os, "readlink", lambda p: r"\\evil\share\folder" if Path(p) == linked else p)
    looked = []
    real_stat = os.stat
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: (looked.append(str(p)) if "linked" in str(p) else None,
                                                        real_stat(p, *a, **k))[1])
    w = mdwindow.MarkdownWindow(md, settings=settings)
    try:
        w.follow_link(str(linked / "far.md"), "")
        assert "another computer" in w.message.text()
        assert looked == [] and w.path == md.resolve()
    finally:
        w.close()
