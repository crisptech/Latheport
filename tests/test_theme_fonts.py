"""The interface's font: named once on Windows, so Qt doesn't have Windows copy the details of every installed font
into the program (about 17 MB) before a letter needs another font; and each script still gets the font it had."""

import os
import subprocess
import sys

import pytest

pytest.importorskip("PySide6")

from latheport import theme
from latheport.editor import look

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' fonts")

COMMON = """
import sys, psutil
from PySide6 import QtGui, QtWidgets
from latheport import theme
app = QtWidgets.QApplication(["x"])
if sys.argv[1] == "list":
    theme.fonts = lambda: theme.FONTS
theme.apply_theme(app)
"""
MEMORY = COMMON + """
me = psutil.Process()
one = QtGui.QFont("Tahoma", 9)
QtGui.QFontMetricsF(one).horizontalAdvance("0:00 / 0:00")
before = me.memory_full_info().uss
w = QtWidgets.QLabel("0:00 / 0:00 Convert\\u2026")
w.grab()
print((me.memory_full_info().uss - before) / 2**20)
"""
SCRIPTS = {"Latin": "caf\u00e9", "Greek": "\u039a\u03b1", "Cyrillic": "\u041f\u0440", "Arabic": "\u0645\u0631", "Hebrew": "\u05e9\u05dc",
           "Armenian": "\u0532\u0561", "Georgian": "\u10d2\u10d0", "Hindi": "\u0928\u092e", "Tamil": "\u0bb5\u0ba3", "Thai": "\u0e2a\u0e27",
           "Chinese": "\u4f60\u597d", "Japanese": "\u3053\u3093", "Korean": "\uc548\ub155", "arrow": "\u25b8"}
FAMILIES = COMMON + f"""
w = QtWidgets.QLabel("x")
w.ensurePolished()
for name, text in {SCRIPTS!r}.items():
    lay = QtGui.QTextLayout(text, w.font())
    lay.beginLayout(); lay.createLine(); lay.endLayout()
    print(name, sorted({{r.rawFont().familyName() for r in lay.glyphRuns()}}))
"""


def run(code: str, *how: str) -> str:
    r = subprocess.run([sys.executable, "-c", code, *how], capture_output=True, text=True, timeout=60, check=False,
                       env={**os.environ, "QT_QPA_PLATFORM": "windows"})  # nothing is shown; the fonts are the real ones
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    before = app.styleSheet()
    yield app
    app.setStyleSheet(before)


@windows
def test_plain_text_does_not_bring_every_font_in():
    before = float(run(MEMORY, "list"))
    if before < 8:
        pytest.skip(f"few fonts here: a list of names costs {before:.1f} MB")
    assert float(run(MEMORY, "one")) < before / 3


@windows
def test_each_script_keeps_the_font_it_had():
    assert run(FAMILIES, "one") == run(FAMILIES, "list")


@windows
def test_one_name_in_both_stylesheets(qapp):
    theme.fonts.cache_clear()
    assert theme.fonts() in ('"Segoe UI Variable Text"', '"Segoe UI"')
    assert f"font-family: {theme.fonts()};" in look.stylesheet() and "sans-serif" not in look.stylesheet()
    theme.apply_theme(qapp)
    assert f"font-family: {theme.fonts()};" in qapp.styleSheet() and "sans-serif" not in qapp.styleSheet()


@windows
def test_windows_10_and_a_qt_without_the_function(monkeypatch, qapp):
    try:
        monkeypatch.setattr(theme.QFontDatabase, "hasFamily", lambda name: False)
        theme.fonts.cache_clear()
        assert theme.fonts() == '"Segoe UI"'
        monkeypatch.setattr(theme.QFontDatabase, "hasFamily", lambda name: True)
        monkeypatch.setattr(theme, "_segoe_for_scripts", lambda: False)
        theme.fonts.cache_clear()
        assert theme.fonts() == theme.FONTS
    finally:
        monkeypatch.undo()
        theme.fonts.cache_clear()


MARKDOWN = """
import os, sys, tempfile
os.environ["LOCALAPPDATA"] = tmp = tempfile.mkdtemp()
import psutil
from PySide6 import QtCore, QtWidgets
from latheport import theme
from latheport.mdwindow import MarkdownWindow
app = QtWidgets.QApplication(["x"])
theme.apply_theme(app)
QtWidgets.QLabel("Convert").grab()
path = os.path.join(tmp, "a.md")
open(path, "w").write("# Notes\\n\\nPlain **bold** *italic* `code`\\n\\n    more code\\n\\n- one\\n- [x] two\\n")
w = MarkdownWindow(path, settings=QtCore.QSettings(tmp + "/s.ini", QtCore.QSettings.IniFormat), layout=sys.argv[1])
if len(sys.argv) > 2:  # a letter no interface font has: the font list comes in
    w.findbar.close_btn.setText("\\u2715")
w.setAttribute(QtCore.Qt.WA_DontShowOnScreen)
w.show(); w.grab(); app.processEvents(); w.grab()
print(psutil.Process().memory_full_info().uss / 2**20, flush=True)
os._exit(0)
"""


@windows
@pytest.mark.parametrize("layout", ["view", "write"])
def test_a_markdown_window_does_not_bring_every_font_in(layout):
    dear = float(run(MARKDOWN, layout, "cross"))
    cheap = float(run(MARKDOWN, layout))
    if float(run(MEMORY, "list")) < 8:
        pytest.skip("few fonts here: the list costs little")
    assert cheap < dear - 6


@windows
def test_code_has_one_font_until_a_letter_needs_another(qapp):
    from latheport.mdview import MarkdownView
    page = MarkdownView()

    def code():
        return page.document().defaultStyleSheet().split("code { font-family: ")[1].split(";")[0]
    page.set_markdown("`caf\u00e9 \u041f\u0440`\u00a0\u2500\u2502")  # Consolas has these
    assert code() == '"Consolas"'
    page.set_markdown("`\u0645\u0631`")  # Arabic: Cascadia Mono's
    assert code() == '"Consolas", "Cascadia Mono", monospace'
    page.set_dark(not page.dark)
    assert code() == '"Consolas", "Cascadia Mono", monospace'
    page.set_markdown("plain")
    assert code() == '"Consolas"'


@windows
def test_the_first_installed_font_alone(monkeypatch, qapp):
    monkeypatch.setattr(theme.QFontDatabase, "hasFamily", lambda name: name in ("B", "C"))
    assert theme.installed("A", "B", "C") == ["B"]
    assert theme.installed("A", "D") == ["D"]  # none: Windows picks what stands in for the last
    assert theme.css(["B"], "monospace") == '"B"' and theme.css(["A", "B"], "monospace") == '"A", "B", monospace'


def test_elsewhere_the_list_stays(monkeypatch):
    theme.fonts.cache_clear()
    monkeypatch.setattr(theme.sys, "platform", "linux")
    try:
        assert theme.fonts() == theme.FONTS
        assert theme.installed("A", "B") == ["A", "B"]
    finally:
        monkeypatch.undo()
        theme.fonts.cache_clear()
