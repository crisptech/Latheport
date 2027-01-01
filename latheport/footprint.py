"""Everything Latheport writes on a computer, in one list: ENTRIES. The uninstaller (uninstall.py), its tests and the
docs/uninstalling.md all read it, and tests/test_footprint.py fails when code writes a registry key or a file
that no entry names (every new feature adds its own entry).

Each entry says where it is, which code writes it and when, whether it is the user's own (the Keep choices:
settings, engines, colours), and how it is taken out safely:
- a value inside a key Windows owns (Run, RegisteredApplications, an extension's OpenWithProgids): the value only;
- a key Latheport made: its whole tree; a key it may have made (a parent): only when it is empty;
- a file or folder: only what Latheport names, found by listing what is there (never a fixed list of extensions or
  versions), and never a folder it didn't create: the update's old copies only with the marker the launcher writes
  into them (selfupdate.ASIDE), Latheport's own folders only once what it made in them is gone and they are empty.

Things left alone on purpose are on the list too, marked `left`: what you made with Latheport (conversions,
screenshots, recordings, saved frames and playlists), ChromaClick's file, the programs winget
installed (offered with a tick box, off by default) and what Windows itself records about any program.

Every place comes from Roots, so the tests point the whole list at a scratch folder (and the registry at a scratch
key: tests/test_footprint.py)."""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import paths
from .safety import is_junction

APP = "Latheport"
APP_ID = "Latheport.Latheport"  # the AppUserModelID (tray.APP_ID)
ASIDE = ".latheport-moved-aside"  # selfupdate.ASIDE: written by the launcher into <app>.old and <app>.failed
# what the release zip's folder holds, and the marks an update leaves in it (selfupdate.READY, ASIDE)
RELEASE = ("Latheport.exe", "latheport-cli.exe", "_internal", "licenses", "LICENSE.txt", ".ready", ASIDE)

SETTINGS, ENGINES, COLOURS = "settings", "engines", "colours"  # the Keep choices
KEEPS = (SETTINGS, ENGINES, COLOURS)

# registry paths, relative to HKEY_CURRENT_USER
SOFTWARE = r"Software\Latheport"
QSETTINGS = rf"{SOFTWARE}\Latheport"
CLASSES = r"Software\Classes"
SFA = rf"{CLASSES}\SystemFileAssociations"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
REGAPPS = r"Software\RegisteredApplications"
UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
NOTIFICATIONS = r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings"
AUMID = rf"{CLASSES}\AppUserModelId"

# %TEMP% folders made with tempfile (a prefix, then eight of its letters): latheport-<8>, latheport-view-<8>...
TEMP_WORK = re.compile(r"^latheport-(?:(view|frame|update|uninstall|sound|video)-)?[a-z0-9_]{8}$")


@dataclass(frozen=True)
class Roots:
    """Where Latheport's files are: the real ones (here()), or a test's scratch folders."""
    appdata: Path
    local: Path
    temp: Path
    programs: Path  # the Start menu's Programs folder
    app: Path | None = None  # the installed app's folder (None when running from source)
    user: str = ""  # names the one-window lock file

    @classmethod
    def here(cls) -> Roots:
        from . import selfupdate
        home = Path.home()
        appdata = Path(os.environ.get("APPDATA") or home / ".config") if sys.platform == "win32" \
            else Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")  # options.py's folder
        return cls(appdata=appdata, local=Path(os.environ.get("LOCALAPPDATA") or home) if sys.platform == "win32"
                   else Path(paths.data_base()),
                   temp=Path(tempfile.gettempdir()),
                   programs=appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                   app=selfupdate.app_dir(), user=getpass.getuser())


@dataclass(frozen=True)
class Trace:
    """One thing of an entry's found on this computer. kind: key, value, file, folder. how: tree (a key or folder
    and all it holds), value, empty (Latheport's own, only when empty: something else in it is said), shared (a key
    other programs use too, only when empty, and quietly kept otherwise), file, app (the program's folder, after
    Latheport closes)."""
    entry: str
    kind: str
    where: str  # a file system path, or a registry key under HKEY_CURRENT_USER
    how: str
    name: str = ""  # a value's name
    size: int = 0

    @property
    def label(self) -> str:
        if self.kind == "value":
            return rf"HKCU\{self.where} ({self.name or '(Default)'})"
        return rf"HKCU\{self.where}" if self.kind == "key" else self.where


@dataclass(frozen=True)
class Entry:
    key: str
    kind: str  # registry, registry value, file, folder, temp, updater, program
    where: str  # for people (the uninstall window)
    writers: tuple[str, ...]  # "module:function" in latheport/ that write it (tests/test_footprint.py checks)
    when: str
    removal: str  # how it is taken out, in words
    group: str = "app"  # settings, engines, colours (the Keep choices), app, windows, temp, left
    left: bool = False  # left alone on purpose
    find: Callable[[Roots], list[Trace]] | None = field(default=None, repr=False)
    late: bool = False  # removed after the others (a parent that must be empty first)

    @property
    def keep(self) -> str | None:
        return self.group if self.group in KEEPS else None

    @property
    def here(self) -> bool:
        """Exists on this system: the registry and the Start menu are Windows'; the rest are folders and files."""
        return sys.platform == "win32" or not (self.kind.startswith("registry") or self.key == "start-menu")


# ---------------------------------------------------------------- the registry, read and removed

def _open(key: str):
    import winreg
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, key)


def key_exists(key: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        _open(key).Close()
        return True
    except OSError:
        return False


def subkeys(key: str) -> list[str]:
    if sys.platform != "win32":
        return []
    import winreg
    try:
        with _open(key) as k:
            return [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except OSError:
        return []


def values(key: str) -> dict[str, object]:
    if sys.platform != "win32":
        return {}
    import winreg
    try:
        with _open(key) as k:
            out = {}
            for i in range(winreg.QueryInfoKey(k)[1]):
                name, data, _ = winreg.EnumValue(k, i)
                out[name] = data
            return out
    except OSError:
        return {}


def _data_size(data) -> int:
    if isinstance(data, (bytes, bytearray)):
        return len(data)
    if isinstance(data, list):
        return sum(len(str(d)) * 2 + 2 for d in data)
    return len(str(data)) * 2 if data is not None else 0


def key_size(key: str) -> int:
    """About how much the key and what's under it hold (names and data), in bytes."""
    return (sum(len(n) * 2 + _data_size(d) for n, d in values(key).items())
            + sum(len(s) * 2 + key_size(rf"{key}\{s}") for s in subkeys(key)))


def delete_tree(key: str) -> None:
    import winreg
    for sub in subkeys(key):
        delete_tree(rf"{key}\{sub}")
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        pass


def delete_value(key: str, name: str) -> None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass


def delete_if_empty(key: str) -> None:
    import winreg
    if key_exists(key) and not subkeys(key) and not values(key):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------- files, read

def size_of(p: Path) -> int:
    try:
        if p.is_symlink() or p.is_file():
            return p.lstat().st_size
        total = 0
        for dirpath, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if not is_junction(os.path.join(dirpath, d))]  # Python 3.11 walks into them
            for f in files:
                try:
                    total += os.lstat(os.path.join(dirpath, f)).st_size
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def _children(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _file(entry: str, p: Path) -> list[Trace]:
    return [Trace(entry, "file", str(p), "file", size=size_of(p))] if p.is_file() else []


def _folder(entry: str, p: Path, how: str = "tree") -> list[Trace]:
    return [Trace(entry, "folder", str(p), how, size=size_of(p))] if p.is_dir() else []


def _key(entry: str, key: str, how: str = "tree") -> list[Trace]:
    return [Trace(entry, "key", key, how, size=key_size(key))] if key_exists(key) else []


def _value(entry: str, key: str, name: str) -> list[Trace]:
    have = values(key)
    return [Trace(entry, "value", key, "value", name, len(name) * 2 + _data_size(have[name]))] if name in have else []


# ---------------------------------------------------------------- what each entry finds

def _qsettings(r: Roots) -> list[Trace]:
    return _key("settings", QSETTINGS)


def _default_apps(r: Roots) -> list[Trace]:
    """defaults.py's registration: its ProgIDs, Applications\\Latheport.exe, the Capabilities and its own state, the
    RegisteredApplications value, each extension's OpenWithProgids value (every .ext key is looked in: kinds an older
    version covered too), and the shared keys it made, which go only when empty (its Made list)."""
    out: list[Trace] = []
    ours = (f"{APP}.Video.", f"{APP}.Sound.", f"{APP}.Markdown.")
    progids = [n for n in subkeys(CLASSES) if n.startswith(ours)]
    for n in progids:
        out += _key("default-apps", rf"{CLASSES}\{n}")
    for n in subkeys(CLASSES):
        if n.startswith("."):
            owp = rf"{CLASSES}\{n}\OpenWithProgids"
            for name in values(owp):
                if name.startswith(ours):
                    out += _value("default-apps", owp, name)
    out += _key("default-apps", rf"{CLASSES}\Applications\{APP}.exe")
    out += _key("default-apps", rf"{SOFTWARE}\Capabilities")
    made = values(rf"{SOFTWARE}\DefaultApps").get("Made") or []
    out += _key("default-apps", rf"{SOFTWARE}\DefaultApps")
    out += _value("default-apps", REGAPPS, APP)
    for m in sorted((m for m in made if m), key=lambda m: m.count("\\"), reverse=True):  # deepest first
        if key_exists(m):
            out.append(Trace("default-apps", "key", m, "shared"))
    return out


def _verbs(entry: str, names: tuple[str, ...], star: str) -> list[Trace]:
    """The right-click entries: on every file (*), on folders, and per extension under SystemFileAssociations (each
    .ext key there is looked in, so extensions an older version added are found too)."""
    out = []
    for key in (rf"{CLASSES}\*\shell\{star}", rf"{CLASSES}\Directory\shell\{star}"):
        out += _key(entry, key)
    for ext in subkeys(SFA):
        shell = rf"{SFA}\{ext}\shell"
        mine = [v for v in subkeys(shell) if v in names]
        for v in mine:
            out += _key(entry, rf"{shell}\{v}")
        if mine:  # the parents go too, but only when nothing else is in them
            out += [Trace(entry, "key", shell, "shared"), Trace(entry, "key", rf"{SFA}\{ext}", "shared")]
    return out


def _context_menu(r: Roots) -> list[Trace]:
    return _verbs("context-menu", (APP, f"{APP}View"), APP)


def _run(r: Roots) -> list[Trace]:
    return _value("start-with-windows", RUN, APP)


def _installed_apps(r: Roots) -> list[Trace]:
    return _key("installed-apps", rf"{UNINSTALL}\{APP}")


def _notifications(r: Roots) -> list[Trace]:
    return _key("notifications", rf"{NOTIFICATIONS}\{APP_ID}") + _key("notifications", rf"{AUMID}\{APP_ID}")


def _software(r: Roots) -> list[Trace]:
    return _key("software", SOFTWARE, "empty")


def _presets(r: Roots) -> list[Trace]:
    base = r.appdata / APP
    return [t for n in ("presets.json", "presets.tmp", "presets.unreadable.json") for t in _file("presets", base / n)]


def _colours(r: Roots) -> list[Trace]:
    base = r.appdata / APP
    return [t for n in ("colours.sqlite", "colours.sqlite-journal", "colours.sqlite-wal", "colours.sqlite-shm")
            for t in _file("colours", base / n)]


def _appdata_folder(r: Roots) -> list[Trace]:
    return _folder("appdata-folder", r.appdata / APP, "empty")


def _start_menu(r: Roots) -> list[Trace]:
    return _file("start-menu", r.programs / f"{APP}.lnk")


def _engines(r: Roots) -> list[Trace]:
    """ONNX Runtime (engines\\onnxruntime-<version>-<build>, any version), gmsh (engines\\gmsh, before 2.0) and a
    download's leftovers beside them."""
    base = r.local / APP / "engines"
    out = []
    for p in _children(base):
        if p.is_dir() and (p.name == "gmsh" or p.name.startswith(("onnxruntime-", "latheport-ort-", "latheport-gmsh-"))):
            out += _folder("engines", p)
    return out + _folder("engines", base, "empty")


def _models(r: Roots) -> list[Trace]:
    """The smart tools' models (models\\<tool>, any tool this or an older version had) and download leftovers."""
    from . import smart
    base = r.local / APP / "models"
    out = []
    for p in _children(base):
        if p.is_dir() and (p.name in smart.TOOLS or p.name.startswith("latheport-")):
            out += _folder("models", p)
    return out + _folder("models", base, "empty")


def _winget_record(r: Roots) -> list[Trace]:
    return _file("winget-record", r.local / APP / "winget.json")


def _office_profile(r: Roots) -> list[Trace]:
    base = r.local / APP
    return _folder("office-profile", base / "libreoffice-profile") + _file("office-profile",
                                                                        base / "libreoffice-profile.lock")


def _qt_cache(r: Roots) -> list[Trace]:
    return _folder("qt-cache", r.local / APP / "cache")


def _drafts(r: Roots) -> list[Trace]:
    return _folder("markdown-drafts", r.local / APP / "drafts")


def _video_drafts(r: Roots) -> list[Trace]:
    return _folder("video-drafts", r.local / APP / "video-drafts")


def _video_proxies(r: Roots) -> list[Trace]:
    return _folder("video-proxies", r.local / APP / "video-proxies")


def _local_folder(r: Roots) -> list[Trace]:
    return _folder("local-folder", r.local / APP, "empty")


def _lock(r: Roots) -> list[Trace]:
    return _file("lock", r.temp / f"{APP}-{r.user}.lock")


def _icons(r: Roots) -> list[Trace]:
    return _folder("theme-icons", r.temp / f"{APP}-icons")


def _temp_work(r: Roots) -> list[Trace]:
    """Work folders (conversions, the 3D viewer, the editor's frames, the update and uninstall helpers) a crash
    left: named latheport-<8 letters> by tempfile, so a folder of another name is never taken."""
    return [t for p in _children(r.temp) if p.is_dir() and TEMP_WORK.match(p.name) for t in _folder("temp-work", p)]


def _updates(r: Roots) -> list[Trace]:
    """What an update leaves beside the app: <app>.update-<version>[.zip][.part], and <app>.old or <app>.failed only
    when the launcher's marker is in them."""
    if r.app is None:
        return []
    out = []
    for p in _children(r.app.parent):
        if p.name.startswith(f"{r.app.name}.update-"):
            out += _folder("update-leftovers", p) if p.is_dir() else _file("update-leftovers", p)
        elif p.name in (f"{r.app.name}.old", f"{r.app.name}.failed") and (p / ASIDE).is_file():
            out += _folder("update-leftovers", p)
    return out


def _write_probes(r: Roots) -> list[Trace]:
    if r.app is None:
        return []
    return [t for folder in (r.app, r.app.parent) for p in _children(folder) if p.name.startswith(".latheport-write-")
            for t in _file("write-probe", p)]


def _app(r: Roots) -> list[Trace]:
    if r.app is None or not (r.app / RELEASE[0]).is_file():
        return []
    return [Trace("program", "folder", str(r.app), "app", size=size_of(r.app))]


# Programs Latheport installed through winget before 2.0 and no longer uses: still offered for removal when
# winget.json names them, so nobody is left with one they didn't choose (LibreOffice went in 2.0, M16 16n)
FORMER_WINGET = {"TheDocumentFoundation.LibreOffice": "LibreOffice"}


def winget_programs(r: Roots) -> list[tuple[str, str]]:
    """(winget id, name) of the programs Latheport installed through winget (engines.remember_winget), and FFmpeg
    when winget's own folder has it: offered in the uninstall window with a tick box, off by default."""
    from . import engines
    names = {**FORMER_WINGET, **{e.winget_id: e.name for e in engines.ENGINES.values() if e.winget_id}}
    try:
        ids = [i for i in json.loads((r.local / APP / "winget.json").read_text(encoding="utf-8")) if i in names]
    except (OSError, ValueError, TypeError):
        ids = []
    packages = r.local / "Microsoft" / "WinGet" / "Packages"
    if "Gyan.FFmpeg" not in ids and any(p.name.startswith("Gyan.FFmpeg") for p in _children(packages)):
        ids.append("Gyan.FFmpeg")
    return [(i, names[i]) for i in dict.fromkeys(ids)]


# ---------------------------------------------------------------- the list

ENTRIES: list[Entry] = [
    # the registry
    Entry("settings", "registry", r"HKCU\Software\Latheport\Latheport (the settings store, QSettings)",
          ("gui:Window.__init__", "player:Player.__init__", "capture:CameraWindow.__init__",
           "mdwindow:MarkdownWindow.__init__", "sound/presets:store", "quickplay:_qt_settings"),
          "the first window or player; every setting, resume positions, recent files, watch folders",
          "the key and all it holds", SETTINGS, find=_qsettings),
    Entry("default-apps", "registry",
          r"HKCU\Software\Classes\Latheport.<Video|Sound|Markdown>.<ext>, Applications\Latheport.exe, .<ext>\OpenWithProgids "
          r"(value), Software\Latheport\Capabilities and DefaultApps, RegisteredApplications (value)",
          ("defaults:_create", "defaults:_set"), "Make Latheport a default app (Settings, latheport defaults)",
          "defaults.remove(): our keys, our values in shared keys, and the shared keys only it made (its Made list) "
          "when they are empty", "windows", find=_default_apps),
    Entry("context-menu", "registry",
          r"HKCU\Software\Classes\*\shell\Latheport, Directory\shell\Latheport, "
          r"SystemFileAssociations\.<ext>\shell\Latheport and LatheportView",
          ("gui:_set_verb", "gui:install_context_menu"), "the right-click menu (Settings), refreshed by a moved copy",
          "our verb keys; an extension's shell key and the extension key only when nothing else is in them",
          "windows", find=_context_menu),
    Entry("start-with-windows", "registry value", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run (Latheport)",
          ("startup:enable",), "Start with Windows (Settings)", "the value only, never the Run key", "windows",
          find=_run),
    Entry("installed-apps", "registry", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\Latheport",
          ("uninstall:write_entry",), "each start of the built app from its own folder, when its version or folder "
          "changed", "the key", "windows", find=_installed_apps),
    Entry("notifications", "registry",
          r"HKCU\Software\Microsoft\Windows\CurrentVersion\Notifications\Settings\Latheport.Latheport, "
          r"Software\Classes\AppUserModelId\Latheport.Latheport",
          (), "written by Windows (not Latheport's code) once Latheport shows a notification",
          "the keys named for Latheport's app id only", "windows", find=_notifications),
    Entry("software", "registry", r"HKCU\Software\Latheport (the parent of the settings and Default apps keys)",
          (), "with the keys above", "only once it is empty", "windows", find=_software, late=True),
    # files
    Entry("presets", "file", r"%APPDATA%\Latheport\presets.json (and presets.tmp, presets.unreadable.json)",
          ("options:_write",), "saving or deleting a preset", "the files", SETTINGS, find=_presets),
    Entry("colours", "file", r"%APPDATA%\Latheport\colours.sqlite (and its -journal, -wal, -shm)",
          ("picker/history:History._connect",), "the first colour picked", "the files", COLOURS, find=_colours),
    Entry("appdata-folder", "folder", r"%APPDATA%\Latheport", ("options:_write", "picker/history:History._connect"),
          "with presets or colours", "only once it is empty", "app", find=_appdata_folder, late=True),
    Entry("start-menu", "file", r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Latheport.lnk",
          ("gui:install_start_menu",), "A shortcut in the Start menu (Settings, Make Latheport a default app)", "the file", "windows", find=_start_menu),
    Entry("engines", "folder", r"%LOCALAPPDATA%\Latheport\engines\onnxruntime-<version> (ONNX Runtime)",
          ("smart/__init__:download_runtime",), "the first smart tool installed", "each onnxruntime-* and "
          "latheport-ort-* folder; engines only once it is empty", ENGINES, find=_engines),
    Entry("models", "folder", r"%LOCALAPPDATA%\Latheport\models\<tool> (the smart tools' models)",
          ("smart/__init__:download", "smart/__init__:fetch"), "each smart tool installed",
          "each tool's folder and latheport-* download leftovers; models only once it is empty", ENGINES,
          find=_models),
    Entry("winget-record", "file", r"%LOCALAPPDATA%\Latheport\winget.json (programs installed through winget)",
          ("engines:remember_winget",), "FFmpeg installed from Latheport (or LibreOffice, before 2.0)", "the file",
          ENGINES, find=_winget_record),
    Entry("office-profile", "folder", r"%LOCALAPPDATA%\Latheport\libreoffice-profile (and its .lock)",
          (), "the first Office document converted by Latheport before 2.0 (2.0 no longer uses LibreOffice)",
          "the folder and the lock file", "app", find=_office_profile),
    Entry("qt-cache", "folder", r"%LOCALAPPDATA%\Latheport\cache (Qt's cache for an app named Latheport, if made)",
          (), "written by Qt, if at all", "the folder", "app", find=_qt_cache),
    Entry("markdown-drafts", "folder", r"%LOCALAPPDATA%\Latheport\drafts (unsaved text kept by the Markdown window)",
          ("mdfile:put_draft",), "a few seconds after a change in the Markdown window that isn't saved yet; each "
          "draft goes when its file is saved or the change is thrown away", "the folder", "app", find=_drafts),
    Entry("video-drafts", "folder", r"%LOCALAPPDATA%\Latheport\video-drafts (unsaved projects kept by the video editor)",
          ("video/window:VideoWindow.autosave",), "20 seconds after a change in the video editor that isn't saved yet; each copy goes when "
          "its project is saved or the window closes", "the folder", "app", find=_video_drafts),
    Entry("video-proxies", "folder", r"%LOCALAPPDATA%\Latheport\video-proxies (smaller copies of heavy videos, for playing in the video editor)",
          ("video/proxies:Proxies._make",), "a video is added that the graphics card can't decode, is larger than 4K, or played too slowly; at most "
          "20 GB together, the ones used longest ago go first", "the folder", "app", find=_video_proxies),
    Entry("local-folder", "folder", r"%LOCALAPPDATA%\Latheport", ("smart/__init__:download_runtime",
                                                                  "mdfile:put_draft", "video/window:VideoWindow.autosave", "video/proxies:Proxies._make"),
          "with the above", "only once it is empty", "app", find=_local_folder, late=True),
    # %TEMP%
    Entry("lock", "temp", r"%TEMP%\Latheport-<user>.lock (one window at a time)", ("instance:main", "uninstall:close_others"),
          "each start of the window", "the file", "temp", find=_lock),
    Entry("theme-icons", "temp", r"%TEMP%\Latheport-icons", ("theme:_theme_icons",), "each start of a window",
          "the folder", "temp", find=_icons),
    Entry("temp-work", "temp", r"%TEMP%\latheport-<8>, latheport-view-<8>, latheport-frame-<8>, "
          r"latheport-update-<8>, latheport-uninstall-<8>, latheport-sound-<8>, latheport-video-<8>",
          ("pipeline:convert", "converters/media:racked", "pipeline:_join_pdfs", "pipeline:join", "viewer:load_scene",
           "editor/playback:save_frame", "selfupdate:restart", "selfupdate:started", "uninstall:start_helper",
           "sound/window:SoundWindow.__init__", "sound/model:_decode", "sound/model:record", "sound/model:through",
           "sound/mixwindow:MixWindow.__init__", "sound/recorder:Recorder.__init__", "video/window:VideoWindow.__init__", "video/export:_mix"),
          "each conversion, 3D view, saved frame, update and uninstall, and each sound editor, multitrack and video editor window (a "
          "decoded copy of the sound opened, and sound its effects made); removed when done or the window closes (left by a crash)",
          "folders with exactly that name only", "temp", find=_temp_work),
    # the updater and the program
    Entry("update-leftovers", "updater", r"<app>.update-<version>[.zip][.part], <app>.old, <app>.failed",
          ("selfupdate:download", "selfupdate:unpack"), "Update now; the launcher's swap",
          "update-<version> by name; .old and .failed only with the launcher's .latheport-moved-aside marker",
          "app", find=_updates),
    Entry("write-probe", "updater", r"<app>\.latheport-write-* and beside it", ("selfupdate:why_not",),
          "checking an update can be written (deleted at once)", "the file", "app", find=_write_probes),
    Entry("program", "program", r"the app's folder: Latheport.exe, latheport-cli.exe, _internal, licenses",
          (), "unzipping the release", "after Latheport closes, by latheport-cli.exe --finish-uninstall: those four, "
          "then the folder once it is empty", "app", find=_app),
    # left alone on purpose
    Entry("outputs", "left", "what you converted, extracted, joined or compressed, in the folders you chose; a "
          "Converted folder in each watched folder", ("pipeline:place", "pipeline:extract", "subwrite:save",
                                                      "editor/pages:SaveJob.run", "safety:copy_capped"),
          "each conversion", "left: yours", "left", left=True),
    Entry("extract-leftovers", "left", r"<output folder>\.latheport-<8> (an extraction a crash stopped)",
          ("pipeline:extract",), "extracting", "left: inside your own folders, never searched", "left", left=True),
    Entry("screenshots", "left", r"the player's screenshots (Pictures, or the folder chosen)",
          ("player:Player.screenshot.write",), "the player's Screenshot", "left: yours", "left", left=True),
    Entry("recordings", "left", r"Videos\Latheport (the camera window's recordings and snapshots)",
          ("capture:CameraWindow.snapshot", "capture:CameraWindow.start_recording",
           "capture:CameraWindow.open_folder"), "recording or a snapshot", "left: yours", "left", left=True),
    Entry("markdown-files", "left", "Markdown files saved in the Markdown window, and pictures pasted or dropped "
          "into one (saved next to it)", ("mdfile:save", "mdfile:_put_in_place", "mdfile:save_picture",
                                          "mdwindow:MarkdownWindow.save", "mdwindow:MarkdownWindow.add_pictures"),
          "Save (Ctrl+S), a picture pasted or dropped", "left: yours", "left", left=True),
    Entry("sound-files", "left", "WAV, FLAC, MP3, M4A, Opus and Ogg files saved in the sound editor (Save as..., never over the file opened), "
          "mixes written by the multitrack window (Mix down...) and its sessions (.lpmix, with the sounds made in "
          "it in a folder \"<name> sounds\" beside it)",
          ("sound/model:save_wav", "sound/flac:save_flac", "sound/saving:write", "sound/saving:_convert", "sound/window:SoundWindow.choose_save",
           "sound/session:save", "sound/session:save.sound", "sound/session:_beside", "sound/mixwindow:MixWindow.save_to"), "Save as..., Mix down..., Save", "left: yours",
          "left", left=True),
    Entry("photo-files", "left", "pictures saved in the photo editor (Save, Save as...: .lpphoto, PSD, PSB, PNG, TIFF and the other "
          "picture kinds; Run on files: new files in the folder chosen, or 'Edited' beside the first), written as .saving-<8> beside the file and then put in its place",
          ("photo/document:_whole", "photo/document:_with_pixport", "photo/document:save_own.write", "photo/psd:write", "photo/window:PhotoWindow.choose_save",
           "photo/steps:Files.start", "photo/steps:Files.next", "photo/window:PhotoWindow.save", "photo/window:PhotoWindow.save_again", "photo/window:PhotoWindow.copy"),
          "Save, Save as...", "left: yours", "left", left=True),
    Entry("video-files", "left", "projects saved in the video editor (.lpvideo, as <name>.<number>.part beside the file and then put in its "
          "place), timelines for other editors (.edl, .otio, .xml), exported videos and pictures (as <name>.part until they are whole), saved pictures "
          "and captions, and sounds that came back from the sound editor (in a folder \"<name> sounds\" beside the project)",
          ("video/sending:new_file", "video/files:write_atomic", "video/export:_put_in_place", "video/export:_export", "video/export:still", "video/captions:write",
           "video/window:VideoWindow.choose_save", "video/window:VideoWindow.save", "video/window:VideoWindow.save_again"),
          "Save, Export, Save the timeline, the picture or the captions, Use in the video", "left: yours", "left", left=True),
    Entry("saved-lists", "left", "playlists the player saved (.m3u8), frames the editor saved", (
        "playlist:write_m3u",), "Save playlist, Save frame", "left: yours", "left", left=True),
    Entry("chromaclick", "left", r"Documents\ChromaClick\picks.sqlite (read once, to import)",
          ("picker/history:History.import_chromaclick",), "Import from ChromaClick", "left: ChromaClick's",
          "left", left=True),
    Entry("env-places", "left", "a presets, colours or models place named by LATHEPORT_PRESETS, LATHEPORT_COLOURS "
          "or LATHEPORT_MODELS", (), "when you set those", "left: a place you chose", "left", left=True),
    Entry("winget", "left", "FFmpeg (Gyan.FFmpeg), and LibreOffice before 2.0: programs winget installed when a "
          "conversion needed them", (), "the first conversion that needs them", "left unless ticked in the uninstall window (off by "
          "default: other programs may use them); then winget uninstall", "left", left=True),
    Entry("windows-records", "left", "what Windows notes about any program it ran (jump lists, recent files, the "
          "MuiCache name)", (), "Windows", "left: Windows' own", "left", left=True),
]

BY_KEY = {e.key: e for e in ENTRIES}


def found(roots: Roots, entries: list[Entry] | None = None) -> list[Trace]:
    """Every trace of the entries (all of them when None) on this computer, each once, in the list's order."""
    seen, out = set(), []
    for e in entries if entries is not None else ENTRIES:
        if e.find is None or e.left or not e.here:
            continue
        for t in e.find(roots):
            ident = (t.kind, os.path.normcase(t.where) if t.kind in ("file", "folder") else t.where.lower(), t.name)
            if ident not in seen:
                seen.add(ident)
                out.append(replace(t, entry=e.key))
    return out


def remove(t: Trace) -> None:
    """Takes one trace out (raises OSError when it can't). A folder is only ever removed whole when an entry found
    it by its own name; "empty" ones only when nothing is left in them."""
    if t.kind == "value":
        delete_value(t.where, t.name)
    elif t.kind == "key":
        delete_if_empty(t.where) if t.how in ("empty", "shared") else delete_tree(t.where)
    elif t.kind == "file":
        Path(t.where).unlink(missing_ok=True)
    elif t.kind == "folder":
        p = Path(t.where)
        if t.how == "empty":
            if p.is_dir() and not any(p.iterdir()):
                p.rmdir()
        elif t.how == "app":
            remove_program(p)
        elif p.exists():
            shutil.rmtree(p)


def remove_program(app: Path) -> list[str]:
    """The program's folder, as latheport-cli.exe --finish-uninstall does it: what the release put there, then the
    folder once it is empty. Returns what is left in it (a file of the user's, say)."""
    for name in RELEASE:
        p = app / name
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    left = [p.name for p in _children(app)]
    if not left and app.is_dir():
        app.rmdir()
    return left


def still_there(t: Trace) -> bool:
    if t.kind == "value":
        return t.name in values(t.where)
    if t.kind == "key":
        return key_exists(t.where)
    return Path(t.where).exists()


def contents(t: Trace) -> list[str]:
    """What is in a key or folder (for saying why an "empty" one stayed)."""
    if t.kind == "key":
        return [*subkeys(t.where), *(n or "(Default)" for n in values(t.where))]
    return [p.name for p in _children(Path(t.where))]


def text_size(n: int) -> str:
    if n < 1000:
        return f"{n} bytes"
    for unit, d in (("KB", 1e3), ("MB", 1e6), ("GB", 1e9)):
        if n < d * 1000 or unit == "GB":
            return f"{n / d:.0f} {unit}" if n / d >= 10 else f"{n / d:.1f} {unit}"
    return f"{n} bytes"
