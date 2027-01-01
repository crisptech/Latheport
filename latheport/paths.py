"""Where Latheport keeps its own files (engines, models, drafts, the footprint's data folder)."""

from __future__ import annotations

import os
import sys


def data_base() -> str:
    """The per-user data folder that holds the "Latheport" folder: LOCALAPPDATA on Windows,
    ~/Library/Application Support on macOS, XDG_DATA_HOME (else ~/.local/share) on Linux."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        return os.environ.get("LOCALAPPDATA", home)
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support")
    return os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")


def data_dir() -> str:
    return os.path.join(data_base(), "Latheport")
