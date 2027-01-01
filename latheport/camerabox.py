"""The box that asks for a camera's user name and password."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from .chrome import Dialog
from .theme import THEME


class PasswordBox(Dialog):
    """Asks for a camera's user name and password. A camera that takes only Basic gets a tick that says, in one
    sentence, that the password then goes readable on the network; Sign in needs it ticked. What is typed is kept in
    memory for this window only (Player.credentials), never saved."""

    def __init__(self, name: str, user: str = "", refused: bool = False, basic: bool = False):
        super().__init__(None, "Camera password", THEME)
        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(20, 6, 20, 16)
        lay.setSpacing(12)
        self.why = QLabel("The camera refused the user name or password. Try again." if refused else f"{name} asks for a user name and password.")
        self.why.setWordWrap(True)
        lay.addWidget(self.why)
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        self.user = QLineEdit(user)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        form.addRow("User name", self.user)
        form.addRow("Password", self.password)
        lay.addLayout(form)
        self.basic = QCheckBox("Send the password readable on the network")
        self.basic_why = QLabel("This camera only takes Basic sign-in, which anyone on the network can read.")
        self.basic_why.setObjectName("muted")
        self.basic_why.setWordWrap(True)
        for w in (self.basic, self.basic_why):
            w.setVisible(basic)
            lay.addWidget(w)
        row = QHBoxLayout()
        row.setSpacing(8)
        cancel, self.ok = QPushButton("Cancel"), QPushButton("Sign in")
        self.ok.setObjectName("primary")
        self.ok.setDefault(True)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(self.ok)
        lay.addLayout(row)
        self.needs_basic = basic
        self.user.textChanged.connect(self.check)
        self.basic.toggled.connect(self.check)
        self.check()
        self.setMinimumWidth(420)
        (self.password if user else self.user).setFocus()

    def check(self) -> None:
        self.ok.setEnabled(bool(self.user.text().strip()) and (not self.needs_basic or self.basic.isChecked()))

    def answer(self) -> tuple[str, str, bool]:
        return self.user.text().strip(), self.password.text(), self.needs_basic and self.basic.isChecked()
