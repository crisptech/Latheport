"""Shows a file in its folder, in Explorer (or Finder, or the desktop's file manager)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def reveal(path: Path) -> None:
    if sys.platform == "win32":
        explorer = Path(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
        # one string, quoted by hand: Explorer splits its arguments at commas, so a name with one must be in quotes
        subprocess.Popen(f'"{explorer}" /select,"{path}"')
        return
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path.parent)])
    except OSError:  # FileNotFoundError too: no open or xdg-open here
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
