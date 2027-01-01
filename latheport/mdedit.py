"""The Markdown window's source editor: Markdown coloured as it is typed (headings, emphasis, code, links, lists,
tables, quotes, HTML; fenced code by its language through codecolour), line numbers when asked for, soft wrap,
and the writing tools (bold, italic, link, list, task, table, picture, code), find and replace, and counts.

Colouring is lazy: every line works out whether it is inside a code fence or an HTML comment (so the lines after
it know), but only lines near the screen are coloured; the rest are coloured when they scroll into view. Typing a
new fence on a 1 MB file so costs a pass of that cheap work, not a colouring of the whole file."""

from __future__ import annotations

import re

from PySide6.QtCore import QMimeData, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
)
from PySide6.QtWidgets import QPlainTextEdit, QTextEdit, QWidget

from . import codecolour, theme

SOURCE_FONTS = ["Cascadia Mono", "Consolas", "Courier New"]


def source_css() -> str:
    """The source's font for a stylesheet."""
    return theme.css(theme.installed(*SOURCE_FONTS), "monospace")


NEAR = 80  # lines above and below the screen that are coloured straight away

# ---- the colours of the source

def source_colours(dark: bool) -> dict[str, str]:
    code = codecolour.DARK if dark else codecolour.LIGHT
    t = theme.palette(dark)
    return {"heading": code["keyword"], "emphasis": t["text"], "code": code["string"], "link": code["function"],
            "url": t["muted"], "marker": code["variable"], "quote": code["comment"], "html": code["tag"],
            "attr": code["attr"], "table": t["muted"], "fence": t["muted"], "comment": code["comment"],
            "task": code["constant"], "code_bg": "#2b2b2f" if dark else "#f3f4f6", **{f"lang_{k}": v
                                                                                       for k, v in code.items()},
            "page": t["surface"], "text": t["text"], "muted": t["muted"], "current": "#2a2a2e" if dark else "#f6f6f7",
            "find": "#6b4a1f" if dark else "#ffe3b3", "border": t["border"]}


NORMAL, COMMENT = 0, 1  # a line's state (after it): outside, or in an HTML comment; FENCE + n: in a code fence
FENCE = 16
_OPEN_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:\s|$)")
_SETEXT = re.compile(r"^ {0,3}(?:=+|-+)\s*$")
_RULE = re.compile(r"^ {0,3}(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$")
_LIST = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])(\s+)(\[[ xX]\](?=\s))?")
_QUOTE = re.compile(r"^(\s{0,3}>\s?)+")
_INLINE = re.compile(
    r"(?P<code>(?P<ticks>`+)(?:(?!(?P=ticks)).)+?(?P=ticks))"
    r"|(?P<image>!\[[^\]\n]*\]\([^)\n]*\))"
    r"|(?P<link>\[[^\]\n]*\](?:\([^)\n]*\)|\[[^\]\n]*\]))"
    r"|(?P<auto><https?://[^>\s]+>|https?://[^\s<>()]+)"
    r"|(?P<strong>\*\*(?=\S)[^*\n]+?(?<=\S)\*\*|__(?=\S)[^_\n]+?(?<=\S)__)"
    r"|(?P<em>(?<![*\w])\*(?=[^\s*])[^*\n]+?(?<=[^\s*])\*(?!\*)|(?<![_\w])_(?=[^\s_])[^_\n]+?(?<=[^\s_])_(?![_\w]))"
    r"|(?P<strike>~~(?=\S)[^~\n]+?(?<=\S)~~)"
    r"|(?P<tag></?[A-Za-z][\w-]*(?:\s[^<>]*)?/?>)"
    r"|(?P<entity>&#?\w+;)")


def _fence_state(marker: str) -> int:
    """A code fence's state: its character and length (the language is read from its first line when coloured, so
    typing the language name doesn't change the lines after it)."""
    return FENCE + min(len(marker) - 3, 60) * 2 + (marker[0] == "~")


def _fence_closes(line: str, state: int) -> bool:
    m = re.match(r"^ {0,3}(`{3,}|~{3,})\s*$", line)
    if not m:
        return False
    n = (state - FENCE) // 2 + 3
    tilde = (state - FENCE) % 2 == 1
    return (m.group(1)[0] == "~") == tilde and len(m.group(1)) >= n


def next_state(line: str, prev: int) -> int:
    """The state after `line` given the state before it: the only work every line does when typed or opened."""
    if prev >= FENCE:
        return NORMAL if _fence_closes(line, prev) else prev
    if prev == COMMENT:
        return NORMAL if "-->" in line else COMMENT
    m = _OPEN_FENCE.match(line)
    if m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
        return _fence_state(m.group(2))
    if "<!--" in line and "-->" not in line[line.index("<!--") + 4:]:
        return COMMENT
    return NORMAL


class MarkdownHighlighter(QSyntaxHighlighter):
    """Colours the source. `editor` tells it which lines are near the screen; the rest only get their state."""

    def __init__(self, doc: QTextDocument, editor: SourceEditor, dark: bool = False):
        super().__init__(doc)
        self.editor = editor
        self.lazy = True
        self.coloured = 0  # lines coloured (for tests and timing)
        self._langs: dict[int, str] = {}
        doc.contentsChange.connect(lambda *_: self._langs.clear())
        self.set_dark(dark, rehighlight=False)

    def set_dark(self, dark: bool, rehighlight: bool = True) -> None:
        self.colours = c = source_colours(dark)

        def fmt(colour: str, bold: bool = False, italic: bool = False, bg: str | None = None) -> QTextCharFormat:
            f = QTextCharFormat()
            f.setForeground(QColor(colour))
            if bold:
                f.setFontWeight(QFont.DemiBold)
            if italic:
                f.setFontItalic(True)
            if bg:
                f.setBackground(QColor(bg))
            return f
        self.f = {"heading": fmt(c["heading"], bold=True), "strong": fmt(c["emphasis"], bold=True),
                  "em": fmt(c["emphasis"], italic=True), "code": fmt(c["code"], bg=c["code_bg"]),
                  "link": fmt(c["link"]), "url": fmt(c["url"]), "marker": fmt(c["marker"], bold=True),
                  "quote": fmt(c["quote"]), "tag": fmt(c["html"]), "table": fmt(c["table"]), "fence": fmt(c["fence"]),
                  "comment": fmt(c["comment"], italic=True), "task": fmt(c["task"], bold=True),
                  "strike": fmt(c["muted"]), "entity": fmt(c["lang_constant"]), "rule": fmt(c["muted"])}
        strike = self.f["strike"]
        strike.setFontStrikeOut(True)
        self.code_fmt = {k[5:]: fmt(v) for k, v in c.items() if k.startswith("lang_")}
        if rehighlight:
            self.rehighlight()

    # -- the work

    def highlightBlock(self, text: str) -> None:
        prev = self.previousBlockState()
        prev = NORMAL if prev < 0 else prev
        state = next_state(text, prev)
        self.setCurrentBlockState(state)
        if self.lazy and not self.editor.near(self.currentBlock().blockNumber()):
            return
        self.coloured += 1
        if prev >= FENCE:
            if state == NORMAL:
                self.setFormat(0, len(text), self.f["fence"])
            else:
                self._code(text, self._lang(self.currentBlock()))
            return
        if state >= FENCE:
            self.setFormat(0, len(text), self.f["fence"])
            return
        if prev == COMMENT:
            end = text.find("-->")
            self.setFormat(0, len(text) if end < 0 else end + 3, self.f["comment"])
            if end < 0:
                return
        self._line(text)

    def _code(self, text: str, lang: str) -> None:
        pos = 0
        for kind, piece in codecolour.tokens(text, lang):
            if kind and kind in self.code_fmt:
                self.setFormat(pos, len(piece), self.code_fmt[kind])
            pos += len(piece)

    def _lang(self, block) -> str:
        """The language word of the fence this code line is in (walked back to its first line, remembered)."""
        n = block.blockNumber()
        got = self._langs.get(n - 1)
        if got is not None:
            self._langs[n] = got
            return got
        b = block.previous()
        while b.isValid() and b.previous().isValid() and b.previous().userState() >= FENCE:
            got = self._langs.get(b.blockNumber() - 1)
            if got is not None:
                break
            b = b.previous()
        if got is None:
            m = _OPEN_FENCE.match(b.text()) if b.isValid() else None
            got = m.group(3).strip().split(" ")[0].strip("{}.") if m else ""
        self._langs[n] = got
        return got

    def _line(self, text: str) -> None:
        f = self.f
        if _HEADING.match(text):
            self.setFormat(0, len(text), f["heading"])
            return
        if _RULE.match(text):
            self.setFormat(0, len(text), f["rule"])
            return
        if _SETEXT.match(text) and self.currentBlock().previous().text().strip():
            self.setFormat(0, len(text), f["heading"])
            return
        start = 0
        q = _QUOTE.match(text)
        if q:
            self.setFormat(0, q.end(), f["quote"])
            start = q.end()
        m = _LIST.match(text, start)
        if m:
            self.setFormat(m.start(2), len(m.group(2)), f["marker"])
            if m.group(4):
                self.setFormat(m.start(4), 3, f["task"])
            start = m.end()
        if "|" in text and text.lstrip().startswith("|") or re.match(r"^\s*\|?\s*:?-+:?\s*\|", text):
            for k, ch in enumerate(text):
                if ch == "|":
                    self.setFormat(k, 1, f["table"])
            if re.match(r"^[\s|:\-]+$", text):
                self.setFormat(0, len(text), f["table"])
                return
        for m in _INLINE.finditer(text, start):
            kind = m.lastgroup
            if kind == "ticks":
                kind = "code"
            if kind in ("link", "image"):
                close = m.group().find("](")
                if close < 0:
                    close = m.group().find("][")
                self.setFormat(m.start(), close + 1, f["link"])
                self.setFormat(m.start() + close + 1, len(m.group()) - close - 1, f["url"])
            elif kind == "auto":
                self.setFormat(m.start(), len(m.group()), f["url"])
            elif kind in f:
                self.setFormat(m.start(), len(m.group()), f[kind])


class _Gutter(QWidget):
    """The line numbers beside the source."""

    def __init__(self, editor: SourceEditor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self) -> QSize:
        return QSize(self.editor.gutter_width(), 0)

    def paintEvent(self, e) -> None:
        self.editor.paint_gutter(e)


class SourceEditor(QPlainTextEdit):
    """The Markdown source. Signals: picture_wanted(mime data) when a picture is pasted or dropped (the window saves
    it next to the file and calls insert_picture_link), scrolled() when the lines on screen change."""

    picture_wanted = Signal(QMimeData)
    scrolled = Signal()

    def __init__(self, parent=None, dark: bool = False):
        super().__init__(parent)
        self.dark = dark
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.setFrameShape(QPlainTextEdit.NoFrame)
        font = QFont(theme.installed(*SOURCE_FONTS))
        font.setPixelSize(14)
        font.setStyleHint(QFont.Monospace)
        self.setFont(font)
        self.document().setDocumentMargin(14)
        self.setTabStopDistance(QFontMetricsF(font).horizontalAdvance(" ") * 4)
        self.gutter = _Gutter(self)
        self.line_numbers = False
        self.highlighter = MarkdownHighlighter(self.document(), self, dark)
        self._first = 0
        self._last = 60
        self._find_selections: list = []
        self.blockCountChanged.connect(lambda _n: self._gutter_space())
        self.updateRequest.connect(self._update_gutter)
        self.verticalScrollBar().valueChanged.connect(self._moved)
        self.cursorPositionChanged.connect(self._current_line)
        self.set_dark(dark)
        self._gutter_space()

    # -- look

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        c = source_colours(dark)
        self.colours = c
        # the app's stylesheet sets every widget's font: the source's own goes in its stylesheet too
        self.setStyleSheet(f"QPlainTextEdit {{ background: {c['page']}; color: {c['text']}; border: none;"
                           f" font-family: {source_css()}; font-size: 14px;"
                           f" selection-background-color: {theme.DARK['accent'] if dark else theme.LIGHT['accent']};"
                           f" selection-color: {theme.DARK['accent_text'] if dark else theme.LIGHT['accent_text']}; }}")
        self.highlighter.set_dark(dark, rehighlight=self.document().characterCount() > 1)
        self._current_line()
        self.gutter.update()

    def set_line_numbers(self, on: bool) -> None:
        self.line_numbers = on
        self.gutter.setVisible(on)
        self._gutter_space()

    def set_wrap(self, on: bool) -> None:
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth if on else QPlainTextEdit.NoWrap)

    def gutter_width(self) -> int:
        if not self.line_numbers:
            return 0
        digits = max(3, len(str(self.blockCount())))
        return 16 + self.fontMetrics().horizontalAdvance("9") * digits

    def _gutter_space(self) -> None:
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)

    def _update_gutter(self, rect: QRect, dy: int) -> None:
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        r = self.contentsRect()
        self.gutter.setGeometry(QRect(r.left(), r.top(), self.gutter_width(), r.height()))
        self._moved()

    def paint_gutter(self, e) -> None:
        p = QPainter(self.gutter)
        p.fillRect(e.rect(), QColor(self.colours["page"]))
        p.setPen(QColor(self.colours["muted"]))
        p.setFont(self.font())
        block = self.firstVisibleBlock()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        current = self.textCursor().blockNumber()
        w = self.gutter.width() - 8
        h = self.fontMetrics().height()
        while block.isValid() and top <= e.rect().bottom():
            bottom = top + round(self.blockBoundingRect(block).height())
            if block.isVisible() and bottom >= e.rect().top():
                n = block.blockNumber()
                p.setPen(QColor(self.colours["text"] if n == current else self.colours["muted"]))
                p.drawText(0, top, w, h, Qt.AlignRight, str(n + 1))
            block = block.next()
            top = bottom
        p.end()

    def _current_line(self) -> None:
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(QColor(self.colours["current"]))
        sel.format.setProperty(QTextFormat.FullWidthSelection, True)
        sel.cursor = self.textCursor()
        sel.cursor.clearSelection()
        self.setExtraSelections([sel, *self._find_selections])
        if self.line_numbers:
            self.gutter.update()

    # -- lazy colouring

    def near(self, number: int) -> bool:
        return self._first - NEAR <= number <= self._last + NEAR

    def visible_lines(self) -> tuple[int, int]:
        """The first and last block numbers on screen."""
        block = self.firstVisibleBlock()
        first = block.blockNumber()
        offset = self.contentOffset()
        height = self.viewport().height()
        last = first
        while block.isValid():
            geo = self.blockBoundingGeometry(block).translated(offset)
            if geo.top() > height:
                break
            last = block.blockNumber()
            block = block.next()
        return first, last

    def _moved(self, *_a) -> None:
        first, last = self.visible_lines()
        changed = (first, last) != (self._first, self._last)
        self._first, self._last = first, last
        if self.highlighter.lazy:
            self._colour_on_screen()
        if changed:
            self.scrolled.emit()

    def _colour_on_screen(self) -> None:
        """Lines on screen that were passed over while far away get their colours now."""
        doc = self.document()
        block = doc.findBlockByNumber(max(0, self._first - 5))
        end = self._last + 5
        while block.isValid() and block.blockNumber() <= end:
            if block.text() and not block.layout().formats():
                self.highlighter.rehighlightBlock(block)
            block = block.next()

    # -- the place being read: a source line with its fraction

    def top_line(self) -> float:
        """The source line at the top of the screen (1-based; a fraction for a line wrapped over several rows and
        scrolled part way). QPlainTextEdit scrolls by rows: its scroll bar counts every wrapped row."""
        block = self.firstVisibleBlock()
        rows = max(1, block.lineCount())
        into = self.verticalScrollBar().value() - block.firstLineNumber()
        return block.blockNumber() + 1 + min(1.0, max(0.0, into / rows))

    def scroll_to_line(self, line: float) -> None:
        """Scroll so source line `line` (1-based, fractions allowed) is at the top."""
        bar = self.verticalScrollBar()
        n = max(0, min(self.blockCount() - 1, int(line) - 1))
        block = self.document().findBlockByNumber(n)
        for _ in range(4):  # rows above that weren't laid out counted as one each: scrolling lays them out
            rows = block.firstLineNumber() + int((line - int(line)) * max(1, block.lineCount()))
            bar.setValue(min(bar.maximum(), rows))
            if self.firstVisibleBlock().blockNumber() == n or bar.value() == bar.maximum():
                break

    # -- pictures pasted or dropped

    def canInsertFromMimeData(self, source: QMimeData) -> bool:
        return _is_picture(source) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source: QMimeData) -> None:
        if _is_picture(source):
            self.picture_wanted.emit(source)
            return
        super().insertFromMimeData(source)

    # -- writing tools: each one is a single undo step

    def wrap(self, mark: str, end: str | None = None) -> None:
        """Bold, italic, strikethrough or code: the selection between marks (taken off again if it already is), or
        the marks with the cursor between them."""
        end = mark if end is None else end
        cur = self.textCursor()
        cur.beginEditBlock()
        text = cur.selectedText()
        if text:
            a, b = cur.selectionStart(), cur.selectionEnd()
            doc = self.document()
            before = _text_range(doc, a - len(mark), a)
            after = _text_range(doc, b, b + len(end))
            if before == mark and after == end and a >= len(mark):
                cur.setPosition(b)
                cur.setPosition(b + len(end), QTextCursor.KeepAnchor)
                cur.removeSelectedText()
                cur.setPosition(a - len(mark))
                cur.setPosition(a, QTextCursor.KeepAnchor)
                cur.removeSelectedText()
                cur.setPosition(a - len(mark))
                cur.setPosition(b - len(mark), QTextCursor.KeepAnchor)
            elif text.startswith(mark) and text.endswith(end) and len(text) >= len(mark) + len(end):
                inner = text[len(mark):len(text) - len(end)]
                cur.insertText(inner)
                cur.setPosition(a)
                cur.setPosition(a + len(inner), QTextCursor.KeepAnchor)
            else:
                cur.insertText(mark + text + end)
                cur.setPosition(a + len(mark))
                cur.setPosition(a + len(mark) + len(text), QTextCursor.KeepAnchor)
        else:
            cur.insertText(mark + end)
            cur.setPosition(cur.position() - len(end))
        cur.endEditBlock()
        self.setTextCursor(cur)

    def bold(self) -> None:
        self.wrap("**")

    def italic(self) -> None:
        self.wrap("*")

    def code(self) -> None:
        """Inline code for a selection within a line; a fenced block for lines (or an empty line)."""
        cur = self.textCursor()
        text = cur.selectedText()
        if "\u2029" in text or (not text and not cur.block().text().strip()):
            cur.beginEditBlock()
            body = text.replace("\u2029", "\n")
            if text:
                start = self.document().findBlock(cur.selectionStart()).position()
                end_block = self.document().findBlock(cur.selectionEnd())
                cur.setPosition(start)
                cur.setPosition(end_block.position() + end_block.length() - 1, QTextCursor.KeepAnchor)
                body = cur.selectedText().replace("\u2029", "\n")
            cur.insertText(f"```\n{body}\n```" if body else "```\n\n```")
            if not body:
                cur.movePosition(QTextCursor.Up)
            cur.endEditBlock()
            self.setTextCursor(cur)
        else:
            self.wrap("`")

    def link(self, url: str = "") -> None:
        """[selection](url), with the address selected to type over (a selection that is an address goes in the
        brackets' place)."""
        cur = self.textCursor()
        text = cur.selectedText()
        cur.beginEditBlock()
        if re.match(r"^https?://\S+$", text):
            cur.insertText(f"[]({text})")
            pos = cur.position() - len(text) - 3
            cur.setPosition(pos)
        else:
            target = url or "https://"
            cur.insertText(f"[{text}]({target})")
            end = cur.position() - 1
            if text:
                cur.setPosition(end - len(target))
                cur.setPosition(end, QTextCursor.KeepAnchor)
            else:
                cur.setPosition(end - len(target) - 3)
        cur.endEditBlock()
        self.setTextCursor(cur)

    def prefix_lines(self, prefix: str) -> None:
        """Each selected line (or the line with the cursor) starts with prefix ("- ", "- [ ] ", "1. "), or loses
        it when every one already has it."""
        cur = self.textCursor()
        doc = self.document()
        first = doc.findBlock(cur.selectionStart())
        last = doc.findBlock(cur.selectionEnd())
        if cur.hasSelection() and cur.selectionEnd() == last.position() and last != first:
            last = last.previous()
        blocks = []
        b = first
        while b.isValid():
            blocks.append(b)
            if b == last:
                break
            b = b.next()
        pattern = re.compile(r"^(\s*)(?:[-*+] \[[ xX]\] |[-*+] |\d+[.)] )")
        all_have = all(b.text().lstrip().startswith(prefix.strip()) for b in blocks if b.text().strip())
        edit = QTextCursor(doc)
        edit.beginEditBlock()
        for n, b in enumerate(blocks):
            text = b.text()
            m = pattern.match(text)
            edit.setPosition(b.position() + (len(m.group(1)) if m else len(text) - len(text.lstrip())))
            if m:
                edit.setPosition(b.position() + m.end(), QTextCursor.KeepAnchor)
            want = "" if all_have and m else (f"{n + 1}. " if prefix == "1. " else prefix)
            edit.insertText(want)
        edit.endEditBlock()

    def bullet_list(self) -> None:
        self.prefix_lines("- ")

    def task_list(self) -> None:
        self.prefix_lines("- [ ] ")

    def table(self) -> None:
        """A two-column table to fill in, on lines of its own."""
        cur = self.textCursor()
        cur.beginEditBlock()
        cur.clearSelection()
        lead = "\n\n" if cur.block().text().strip() else ""
        if lead:
            cur.movePosition(QTextCursor.EndOfBlock)
        cur.insertText(f"{lead}| Column | Column |\n| --- | --- |\n|  |  |\n")
        cur.movePosition(QTextCursor.Up)
        cur.movePosition(QTextCursor.StartOfBlock)
        cur.movePosition(QTextCursor.Right, QTextCursor.MoveAnchor, 2)
        cur.endEditBlock()
        self.setTextCursor(cur)

    def insert_picture_link(self, link: str, alt: str) -> None:
        cur = self.textCursor()
        cur.insertText(f"![{alt}]({link})")
        self.setTextCursor(cur)

    # -- task boxes ticked on the page

    def set_task(self, line: int, ticked: bool) -> bool:
        """Tick or clear the task box on source line `line` (1-based): one undo step. False when that line holds
        no task box (the source moved on since the page was made)."""
        block = self.document().findBlockByNumber(line - 1)
        if not block.isValid():
            return False
        m = re.match(r"^((?:\s{0,3}>\s?)*\s*(?:[-*+]|\d{1,9}[.)])\s+\[)([ xX])(\])", block.text())
        if m is None:
            return False
        cur = QTextCursor(block)
        cur.setPosition(block.position() + m.start(2))
        cur.setPosition(block.position() + m.end(2), QTextCursor.KeepAnchor)
        cur.insertText("x" if ticked else " ")
        return True

    # -- find and replace

    def set_find_marks(self, spans: list[tuple[int, int]]) -> None:
        sels = []
        for a, b in spans[:2000]:  # marks on screen are enough; counting covers the rest
            sel = QTextEdit.ExtraSelection()
            sel.format.setBackground(QColor(self.colours["find"]))
            cur = QTextCursor(self.document())
            cur.setPosition(a)
            cur.setPosition(b, QTextCursor.KeepAnchor)
            sel.cursor = cur
            sels.append(sel)
        self._find_selections = sels
        self._current_line()


def _text_range(doc: QTextDocument, a: int, b: int) -> str:
    if a < 0 or b > doc.characterCount() - 1:
        return ""
    cur = QTextCursor(doc)
    cur.setPosition(a)
    cur.setPosition(b, QTextCursor.KeepAnchor)
    return cur.selectedText()


PICTURE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")


def _is_picture(source: QMimeData) -> bool:
    if source.hasImage():
        return True
    if source.hasUrls():
        urls = source.urls()
        return bool(urls) and all(u.isLocalFile() and u.toLocalFile().lower().endswith(PICTURE_EXTS) for u in urls)
    return False


def find_pattern(text: str, case: bool, word: bool) -> re.Pattern | None:
    if not text:
        return None
    body = re.escape(text)
    if word:
        body = rf"(?<!\w){body}(?!\w)"
    return re.compile(body, 0 if case else re.IGNORECASE)


_WORD = re.compile(r"[^\W_]+(?:['\u2019-][^\W_]+)*")
_NOT_WORDS = re.compile(r"\]\([^)\n]*\)|<[^>\n]*>|^ {0,3}(?:```|~~~).*$", re.MULTILINE)


def count_words(text: str) -> tuple[int, int]:
    """(words, characters) of Markdown source: link addresses and HTML tags are not words; characters leave out
    line breaks."""
    words = len(_WORD.findall(_NOT_WORDS.sub(" ", text))) if text else 0
    return words, len(text) - text.count("\n")
