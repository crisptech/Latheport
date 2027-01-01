"""The app's questions, each in a box of its own look (chrome.Dialog): a yes or no, a line of text, one of a list, and what to do with
changes that weren't saved."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .chrome import Dialog
from .theme import THEME


class Message(Dialog):
    """A question or a note in the app's own window (its title bar and all), as QMessageBox would ask it:
    the main line, a muted explanation, maybe a field to fill in, and the answers. exec() gives
    QMessageBox.Yes for the main answer, QMessageBox.Cancel for the other or for closing it."""

    def __init__(self, parent, title: str, text: str, info: str = "", answer: str = "OK", cancel: str = "",
                 icon: QPixmap | None = None, rich: bool = False, field: QWidget | None = None):
        super().__init__(parent, title, THEME)
        self.setObjectName("message")
        self.code = QMessageBox.Cancel
        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(20, 6, 20, 16)
        lay.setSpacing(16)
        row = QHBoxLayout()
        row.setSpacing(16)
        if icon is not None:
            pic = QLabel()
            pic.setPixmap(icon)
            row.addWidget(pic, 0, Qt.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(6)
        self.main = QLabel(text)
        self.main.setWordWrap(True)
        self.main.setTextFormat(Qt.RichText if rich else Qt.PlainText)
        self.main.setOpenExternalLinks(True)
        if not rich:
            self.main.setObjectName("answer")
        words.addWidget(self.main)
        if info:
            note = QLabel(info)
            note.setObjectName("muted")
            note.setWordWrap(True)
            words.addWidget(note)
        if field is not None:
            words.addSpacing(4)
            words.addWidget(field)
        words.addStretch(1)  # spare height goes below the words, not between them
        row.addLayout(words, 1)
        lay.addLayout(row)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self._buttons = {}
        if cancel:
            no = QPushButton(cancel)
            no.clicked.connect(self.reject)
            buttons.addWidget(no)
            self._buttons[QMessageBox.Cancel] = no
        yes = QPushButton(answer)
        yes.setObjectName("primary")
        yes.setDefault(True)
        yes.clicked.connect(self._yes)
        buttons.addWidget(yes)
        self._buttons[QMessageBox.Yes] = yes
        lay.addLayout(buttons)
        self.setMinimumWidth(460)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        tall = self.layout().totalHeightForWidth(self.width())  # its height for the width it has
        if tall > 0:
            self.setFixedHeight(tall)

    def _yes(self) -> None:
        self.code = QMessageBox.Yes
        self.accept()

    def button(self, which) -> QPushButton | None:
        return self._buttons.get(which)

    def buttons(self) -> list[QPushButton]:
        return list(self._buttons.values())

    def text(self) -> str:
        return self.main.text()

    def exec(self):
        self.code = QMessageBox.Cancel
        super().exec()
        return self.code


def ask_text(parent, title: str, prompt: str, text: str = "", answer: str = "OK") -> tuple[str, bool]:
    """A line of text from the user, in the app's own window: (what they typed, whether they said yes)."""
    field = QLineEdit(text)
    box = Message(parent, title, prompt, answer=answer, cancel="Cancel", field=field)
    field.returnPressed.connect(box._yes)
    ok = box.exec() == QMessageBox.Yes
    return field.text(), ok


def ask_item(parent, title: str, prompt: str, items: list[str], current: int = 0, answer: str = "OK") -> tuple[str, bool]:
    """One of items, chosen in the app's own window: (the one chosen, whether they said yes)."""
    field = QComboBox()
    field.addItems(items)
    field.setCurrentIndex(current)
    box = Message(parent, title, prompt, answer=answer, cancel="Cancel", field=field)
    ok = box.exec() == QMessageBox.Yes
    return field.currentText(), ok


def choose(parent, title: str, words: str, answers) -> str:
    """The value of the answer pressed, "cancel" when the box is closed. answers: (its words, its value); the last is the main one."""
    box = Dialog(parent, title, THEME)
    lay = QVBoxLayout(box.body)
    lay.setContentsMargins(20, 6, 20, 16)
    lay.setSpacing(14)
    q = QLabel(words)
    q.setObjectName("answer")
    q.setTextFormat(Qt.PlainText)
    q.setWordWrap(True)
    lay.addWidget(q)
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addStretch(1)
    answer = ["cancel"]
    for i, (label, value) in enumerate(answers):
        b = QPushButton(label)
        if i == len(answers) - 1:
            b.setObjectName("primary")
            b.setDefault(True)
        b.clicked.connect(lambda _c=False, v=value: (answer.__setitem__(0, v), box.accept()))
        row.addWidget(b)
    lay.addLayout(row)
    box.setMinimumWidth(420)
    box.exec()
    return answer[0]


def save_first(parent, words: str, save: str = "Save") -> str:
    """Asks what to do with changes before they are gone: "save", "discard" or "cancel"."""
    return choose(parent, "Unsaved changes", words, (("Cancel", "cancel"), ("Don't save", "discard"), (save, "save")))
