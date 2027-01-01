"""Start with Windows: one value, "Latheport", under HKCU\\...\\CurrentVersion\\Run, starting this copy of Latheport in
the notification area (`--tray`: no window). Per user, no administrator rights; removing it takes out that value
and nothing else. When the copy the value starts is gone (moved or deleted), the built app that starts points the
value at itself (follow()); a copy that is still there is never taken over."""

from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = "Latheport"
TRAY_FLAG = "--tray"


def command() -> str:
    """What the Run value starts: the built app with --tray, or from source pythonw -m latheport --gui --tray."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {TRAY_FLAG}'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else Path(sys.executable)
    return f'"{exe}" -m latheport --gui {TRAY_FLAG}'


def _root():
    import winreg
    return winreg.HKEY_CURRENT_USER


def current(key: str = RUN_KEY) -> str | None:
    """The command Windows runs for Latheport at sign-in, or None when there is none."""
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(_root(), key) as k:
            value, kind = winreg.QueryValueEx(k, VALUE)
    except OSError:
        return None
    return str(value) if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else None


def enabled(key: str = RUN_KEY) -> bool:
    return current(key) is not None


def enable(key: str = RUN_KEY) -> None:
    """Start this copy with Windows. Raises OSError when the registry can't be written."""
    import winreg
    with winreg.CreateKeyEx(_root(), key, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, VALUE, 0, winreg.REG_SZ, command())


def disable(key: str = RUN_KEY) -> None:
    """No more starting with Windows: the value goes, the Run key (Windows' own) stays."""
    import winreg
    try:
        with winreg.OpenKey(_root(), key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE)
    except FileNotFoundError:
        pass


def set_enabled(on: bool, key: str = RUN_KEY) -> None:
    enable(key) if on else disable(key)


def program(cmd: str) -> str:
    """The program a Run command starts (its first word, quoted or not)."""
    cmd = cmd.strip()
    if cmd.startswith('"'):
        return cmd[1:].split('"', 1)[0]
    return (cmd.split() or [""])[0]


def follow(key: str = RUN_KEY) -> bool:
    """The built app, after the copy the value starts was moved or deleted: point the value here. True when it
    was changed."""
    if not getattr(sys, "frozen", False):
        return False
    have = current(key)
    if have is None or have == command() or Path(program(have)).exists():
        return False
    enable(key)
    return True
