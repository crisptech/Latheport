"""Latheport as a default app for video, sound and Markdown: listed in Settings > Apps > Default apps and in "Open
with", with the player as the open verb for video and sound and the Markdown window for Markdown (command(kind)).

Registered per user, under HKEY_CURRENT_USER only, as Windows documents it for desktop programs:
- a ProgID per kind of file (Software\\Classes\\Latheport.Video.mp4, Latheport.Sound.flac,
  Latheport.Markdown.md...): its type name, icon and an open command that plays the file (or shows a Markdown file in
  the Markdown window);
- Software\\Classes\\.mp4\\OpenWithProgids names that ProgID, so "Open with" lists Latheport for .mp4;
- Software\\Classes\\Applications\\Latheport.exe, with the same open command and the kinds it takes (SupportedTypes);
- Software\\Latheport\\Capabilities (ApplicationName, ApplicationDescription, ApplicationIcon, FileAssociations),
  named under Software\\RegisteredApplications, so Default apps lists Latheport and its kinds of files.

It never writes UserChoice, or an extension's own default: which app opens a kind of file stays the user's
choice, made in Windows' own page (open_settings). After a change the shell is told (SHChangeNotify with
SHCNE_ASSOCCHANGED), which only refreshes what Explorer shows.

Keys other programs share (an extension's key, its OpenWithProgids) are taken out on removal only when this
registration made them, so an empty OpenWithProgids another program left stays. The keys made are kept under
Software\\Latheport\\DefaultApps with the command and the version, which also tell when the app has moved
(outdated).

The right-click verbs (gui.py) are separate and stay as they are: "Open with Latheport" passes --convert.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import __version__
from .mdfile import MARKDOWN_EXTS
from .quickplay import SOUND, VIDEO

ROOT = "Software"  # under HKEY_CURRENT_USER; the tests point it at a scratch key
APP = "Latheport"
EXE = "Latheport.exe"
DESCRIPTION = "Plays videos and music, shows and edits Markdown, and converts, compresses, edits or extracts any file."
SETTINGS_URI = f"ms-settings:defaultapps?registeredAppUser={APP}"

NAMES = {"mp4": "MP4", "m4v": "M4V", "mov": "QuickTime", "mkv": "Matroska", "webm": "WebM", "avi": "AVI",
         "ts": "MPEG-TS", "mts": "AVCHD", "m2ts": "Blu-ray (M2TS)", "mpg": "MPEG", "mpeg": "MPEG", "vob": "DVD (VOB)",
         "flv": "Flash", "f4v": "Flash (F4V)", "mp3": "MP3", "mp2": "MPEG audio (MP2)", "mpa": "MPEG audio", "m4a": "M4A", "m4b": "Audiobook (M4B)", "aac": "AAC",
         "flac": "FLAC", "wav": "WAV", "ogg": "Ogg", "oga": "Ogg", "opus": "Opus", "mka": "Matroska", "ac3": "AC-3",
         "eac3": "E-AC-3", "ec3": "E-AC-3", "dts": "DTS", "ogv": "Ogg", "wmv": "Windows Media", "asf": "Windows Media",
         "dv": "DV", "3gp": "3GP", "3g2": "3GP", "divx": "DivX", "mxf": "MXF", "wma": "Windows Media", "aiff": "AIFF",
         "aif": "AIFF", "wv": "WavPack"}


def extensions() -> dict[str, str]:
    """Each extension Latheport is offered for, with its kind: "Video" or "Sound" (the player's, reelport's list in
    quickplay.py) or "Markdown" (the Markdown window's, mdfile.MARKDOWN_EXTS)."""
    return {**{e: "Video" for e in sorted(VIDEO)}, **{e: "Sound" for e in sorted(SOUND)},
            **{e.lstrip("."): "Markdown" for e in MARKDOWN_EXTS}}


def progid(ext: str, kind: str) -> str:
    return f"{APP}.{kind}.{ext}"


def _ours(name: str) -> bool:
    """Whether a key under Classes is one of this app's ProgIDs (also of a kind an older build covered)."""
    return name.startswith((f"{APP}.Video.", f"{APP}.Sound.", f"{APP}.Markdown."))


def type_name(ext: str, kind: str) -> str:
    """What Explorer's Type column says for a file Latheport opens: "Matroska video", "FLAC audio", "Markdown
    document"."""
    if kind == "Markdown":
        return "Markdown document"
    return f"{NAMES.get(ext, ext.upper())} {'video' if kind == 'Video' else 'audio'}"


def command(kind: str = "Video") -> str:
    """The open verb. For video and sound, the player: the built app plays a lone video or song from its first line
    (gui_entry.py); from source, `latheport play`. For Markdown, the Markdown window: the built app hands a lone
    Markdown file to the one running Latheport (instance.py), which opens it there; from source, `latheport FILE`
    does the same (cli.py)."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" "%1"'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    verb = "" if kind == "Markdown" else " play"
    return f'"{pythonw if pythonw.exists() else sys.executable}" -m latheport{verb} "%1"'


def icon() -> str:
    path = sys.executable if getattr(sys, "frozen", False) else str(Path(__file__).parent / "assets" / "icon.ico")
    return f"{path},0"  # the documented form, unquoted, as Firefox writes its ApplicationIcon


def _keys() -> dict[str, str]:
    classes = rf"{ROOT}\Classes"
    return {"classes": classes, "apps": rf"{classes}\Applications\{EXE}", "regapps": rf"{ROOT}\RegisteredApplications",
            "caps": rf"{ROOT}\{APP}\Capabilities", "state": rf"{ROOT}\{APP}\DefaultApps", "home": rf"{ROOT}\{APP}"}


def capabilities_path() -> str:
    """The key RegisteredApplications names (relative to HKEY_CURRENT_USER)."""
    return _keys()["caps"]


# ---------------------------------------------------------------- the registry, a little at a time

def _exists(key: str) -> bool:
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, key))
        return True
    except OSError:
        return False


def _value(key: str, name: str = ""):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _names(key: str, values: bool = False) -> list[str]:
    """The subkeys (or the value names) of a key; [] when it isn't there."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            subkeys, count, _ = winreg.QueryInfoKey(k)
            if values:
                return [winreg.EnumValue(k, i)[0] for i in range(count)]
            return [winreg.EnumKey(k, i) for i in range(subkeys)]
    except OSError:
        return []


def _create(key: str, made: set[str], owned: tuple[str, ...]) -> None:
    """Make `key`, noting in `made` each shared key on the way that wasn't there (keys inside one of `owned`, our
    own trees, go with their tree)."""
    import winreg
    parts = key.split("\\")
    for i in range(len(ROOT.split("\\")) + 1, len(parts) + 1):
        sub = "\\".join(parts[:i])
        if not any(sub == o or sub.startswith(o + "\\") for o in owned) and not _exists(sub):
            made.add(sub)
    winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, key))


def _set(key: str, name: str, value, kind: int | None = None) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
        if isinstance(value, list):
            winreg.SetValueEx(k, name, 0, winreg.REG_MULTI_SZ, value)
        else:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ if kind is None else kind, value)


def _delete_value(key: str, name: str) -> None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except OSError:
        pass


def _delete_tree(key: str) -> None:
    import winreg
    for sub in _names(key):
        _delete_tree(rf"{key}\{sub}")
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except OSError:
        pass


def _delete_if_empty(key: str) -> None:
    import winreg
    if _exists(key) and not _names(key) and not _names(key, values=True):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except OSError:
            pass


def notify() -> None:
    """Tells Explorer the associations changed (SHChangeNotify, SHCNE_ASSOCCHANGED): it refreshes icons and
    "Open with". It changes no setting. Only for the real keys, not a test root."""
    if sys.platform == "win32" and ROOT == "Software":
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)


# ---------------------------------------------------------------- register, check, remove

def installed() -> bool:
    if sys.platform != "win32":
        return False
    k = _keys()
    return _exists(k["caps"]) or _value(k["regapps"], APP) is not None


def registered_extensions() -> list[str]:
    """The extensions the registration in the registry covers (from Capabilities\\FileAssociations)."""
    return sorted(n.lstrip(".") for n in _names(rf"{_keys()['caps']}\FileAssociations", values=True))


def _version_tuple(v: str | None) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in (v or "0").split("."))
    except ValueError:
        return (0,)


def outdated() -> bool:
    """True when Latheport is registered from another folder (the app was moved) or for another list of kinds of
    files, and this copy is as new or newer: install() brings it up to date. An older copy never takes it back,
    as with the right-click menu (gui.context_menu_outdated)."""
    if not installed():
        return False
    mine, theirs = _version_tuple(__version__), _version_tuple(_value(_keys()["state"], "Version"))
    if mine != theirs:
        return mine > theirs
    return (_value(_keys()["state"], "Command") != command()
            or registered_extensions() != sorted(extensions()))


def install() -> list[str]:
    """Registers Latheport as an app Windows can offer for every extension in extensions() (the player, or the
    Markdown window); returns them. Run again it brings a registration up to date (a moved app, more kinds of files)
    and drops kinds no longer taken.
    Nothing here makes Latheport the default: that's the user's pick (open_settings)."""
    import winreg
    k = _keys()
    exts = extensions()
    made = {m for m in (_value(k["state"], "Made") or []) if m}
    for old in registered_extensions():  # kinds an earlier registration covered and this one doesn't
        if old not in exts:
            _delete_value(rf"{k['classes']}\.{old}\OpenWithProgids", _value(rf"{k['caps']}\FileAssociations", f".{old}"))
    for name in _names(k["classes"]):  # this app's ProgIDs, also those of kinds dropped since
        if _ours(name):
            _delete_tree(rf"{k['classes']}\{name}")
    for tree in (k["apps"], k["caps"]):
        _delete_tree(tree)
    cmd, ico = command(), icon()
    owned = (k["apps"], k["caps"], k["state"],
             *(rf"{k['classes']}\{progid(e, kind)}" for e, kind in exts.items()))
    for ext, kind in exts.items():
        pid = progid(ext, kind)
        base = rf"{k['classes']}\{pid}"
        _create(rf"{base}\DefaultIcon", made, owned)
        _create(rf"{base}\shell\open\command", made, owned)
        _set(base, "", type_name(ext, kind))
        _set(base, "FriendlyTypeName", type_name(ext, kind))
        _set(rf"{base}\DefaultIcon", "", ico)
        _set(rf"{base}\shell", "", "open")
        _set(rf"{base}\shell\open\command", "", command(kind) if kind == "Markdown" else cmd)
        owp = rf"{k['classes']}\.{ext}\OpenWithProgids"
        _create(owp, made, owned)
        _set(owp, pid, b"", winreg.REG_NONE)  # the documented form: a name, no data
    _create(rf"{k['apps']}\shell\open\command", made, owned)
    _create(rf"{k['apps']}\SupportedTypes", made, owned)
    _set(k["apps"], "FriendlyAppName", APP)
    _set(rf"{k['apps']}\shell\open\command", "", cmd)
    for ext in exts:
        _set(rf"{k['apps']}\SupportedTypes", f".{ext}", "")
    _create(rf"{k['caps']}\FileAssociations", made, owned)
    _set(k["caps"], "ApplicationName", APP)
    _set(k["caps"], "ApplicationDescription", DESCRIPTION)
    _set(k["caps"], "ApplicationIcon", ico)
    for ext, kind in exts.items():
        _set(rf"{k['caps']}\FileAssociations", f".{ext}", progid(ext, kind))
    _create(k["regapps"], made, owned)
    _set(k["regapps"], APP, k["caps"])
    _create(k["state"], made, owned)
    _set(k["state"], "Command", cmd)
    _set(k["state"], "Version", __version__)
    _set(k["state"], "Made", sorted(made) or [""])
    notify()
    return list(exts)


def remove() -> None:
    """Takes every trace of the registration out: the ProgIDs, the OpenWithProgids names, Applications\\Latheport.exe,
    the Capabilities, the RegisteredApplications name, and the shared keys only this registration had made. Other
    programs' entries, and every choice of default, stay as they were."""
    k = _keys()
    made = [m for m in (_value(k["state"], "Made") or []) if m]
    for name in _names(rf"{k['caps']}\FileAssociations", values=True):
        _delete_value(rf"{k['classes']}\{name}\OpenWithProgids", _value(rf"{k['caps']}\FileAssociations", name))
    for ext, kind in extensions().items():  # also when the Capabilities are gone already
        _delete_value(rf"{k['classes']}\.{ext}\OpenWithProgids", progid(ext, kind))
    for name in _names(k["classes"]):
        if _ours(name):
            _delete_tree(rf"{k['classes']}\{name}")
    _delete_value(k["regapps"], APP)
    for tree in (k["apps"], k["caps"], k["state"]):
        _delete_tree(tree)
    for key in sorted(made, key=lambda m: m.count("\\"), reverse=True):  # deepest first
        _delete_if_empty(key)
    notify()


def problems() -> list[str]:
    """What is missing or wrong in the registration, read back from the registry; [] when it's complete."""
    k = _keys()
    out = []
    cmd = command()
    caps = k["caps"]
    if _value(k["regapps"], APP) != caps:
        out.append(f"RegisteredApplications\\{APP} doesn't name {caps}")
    if not _exists(caps):
        out.append("no Capabilities key")
    else:
        for name in ("ApplicationName", "ApplicationDescription", "ApplicationIcon"):
            if not _value(caps, name):
                out.append(f"Capabilities has no {name}")
    if _value(rf"{k['apps']}\shell\open\command") != cmd:
        out.append(f"Applications\\{EXE} has no open command for this copy")
    if _value(k["apps"], "FriendlyAppName") != APP:
        out.append(f"Applications\\{EXE} has no FriendlyAppName")
    for ext, kind in extensions().items():
        pid = progid(ext, kind)
        base = rf"{k['classes']}\{pid}"
        if not _exists(base):
            out.append(f"no ProgID {pid}")
            continue
        if _value(rf"{base}\shell\open\command") != (command(kind) if kind == "Markdown" else cmd):
            out.append(f"{pid} doesn't open with the {'Markdown window' if kind == 'Markdown' else 'player'}")
        if not _value(rf"{base}\DefaultIcon") or not _value(base):
            out.append(f"{pid} has no icon or type name")
        if pid not in _names(rf"{k['classes']}\.{ext}\OpenWithProgids", values=True):
            out.append(f".{ext} OpenWithProgids doesn't name {pid}")
        if _value(rf"{caps}\FileAssociations", f".{ext}") != pid:
            out.append(f"Capabilities\\FileAssociations doesn't map .{ext} to {pid}")
        if _value(rf"{k['apps']}\SupportedTypes", f".{ext}") is None:
            out.append(f"Applications\\{EXE}\\SupportedTypes lacks .{ext}")
    return out


def leftovers() -> list[str]:
    """What of a registration is still there; [] after a complete remove()."""
    k = _keys()
    out = [rf"{k['classes']}\{n}" for n in _names(k["classes"])
           if _ours(n)]
    out += [t for t in (k["apps"], k["caps"], k["state"]) if _exists(t)]
    if _value(k["regapps"], APP) is not None:
        out.append(rf"{k['regapps']}\{APP} (value)")
    for ext, kind in extensions().items():
        if progid(ext, kind) in _names(rf"{k['classes']}\.{ext}\OpenWithProgids", values=True):
            out.append(rf"{k['classes']}\.{ext}\OpenWithProgids\{progid(ext, kind)} (value)")
    return out


def open_settings() -> None:
    """Windows' Default apps page for Latheport, where the user picks it for the kinds of files they want."""
    os.startfile(SETTINGS_URI)  # a settings page, opened by Windows
