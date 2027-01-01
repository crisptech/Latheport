"""Space: move what the person ticked to the Recycle Bin. Never a permanent delete.

plan(paths) says, for each path, whether it can go (ok) or why not, and what the move would take: files, folders and
bytes. It changes nothing. move(plan) then moves the ok items, one at a time, and reports what moved and what failed.

The real mover is SHFileOperationW (shell32) with FO_DELETE and
    FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
(Microsoft Learn, SHFILEOPSTRUCTW): FOF_ALLOWUNDO sends to the bin but is ignored unless the path is fully qualified;
FOF_WANTNUKEWARNING "partially overrides FOF_NOCONFIRMATION" so a delete that would be permanent is not simply
carried out; the doc also says an operation with FOF_NOERRORUI or FOF_NOCONFIRMATION may be aborted silently, which
is reported here as a failure (fAnyOperationsAborted). pFrom must end in two NUL characters, wildcards are allowed in
the file-name position (so a path with * or ? is refused) and a path prefixed with "\\\\?\\" fails.

Windows deletes permanently when the bin cannot take an item. That is found out BEFORE the move and the item is
refused ("cannot go to the Recycle Bin"): a drive that is not a fixed local disk (network, USB stick), a bin turned
off for the drive (NukeOnDelete, or the NoRecycleFiles policy), an item bigger than the drive's bin (MaxCapacity, or
5 % of the drive when no size was ever set), and a path of MAX_PATH characters or more.

Refused whatever the person ticked, from the environment and SHGetKnownFolderPath (never a hard-coded C:\\):
a drive root; the Windows folder and everything in it; Program Files, Program Files (x86), ProgramData and
everything in them; the Users folder and each profile folder itself (what is inside is fine); $Recycle.Bin and
System Volume Information; pagefile.sys, hiberfil.sys, swapfile.sys at a drive root; Latheport's own program folder,
data folder and settings folder with everything in them; and any folder that holds one of the protected folders.
A junction or symbolic link is moved as the link itself and never followed. A path that is gone is refused."""

from __future__ import annotations

import ctypes
import os
import stat
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from ..safety import is_junction

FO_DELETE = 0x0003
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000
FLAGS = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING

MAX_PATH = 260
DRIVE_FIXED = 3
NO_BIN = "cannot go to the Recycle Bin"

# SHGetKnownFolderPath ids
_FOLDERID = {
    "windows": "F38BF404-1D43-42F2-9305-67DE0B28FC23",
    "programfiles": "905E63B6-C1BF-494E-B29C-65B732D3D21A",
    "programfilesx86": "7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E",
    "programdata": "62AB5D82-FDC1-4DC3-A9DD-070D1D495D97",
    "users": "0762D272-C50A-4BB0-A382-697DCD729B80",
    "profile": "5E6C858F-0E22-4760-9AFE-EA3317B67173",
}
_HIDDEN_FOLDERS = ("$recycle.bin", "system volume information")
_HIDDEN_FILES = ("pagefile.sys", "hiberfil.sys", "swapfile.sys")


@dataclass
class Item:
    path: str
    ok: bool
    reason: str = ""  # why it is refused
    note: str = ""  # something to say about an ok item (a link)
    files: int = 0
    folders: int = 0
    bytes: int = 0
    link: bool = False


@dataclass
class Plan:
    items: list[Item] = field(default_factory=list)

    @property
    def ok_items(self) -> list[Item]:
        return [i for i in self.items if i.ok]

    @property
    def refused(self) -> list[Item]:
        return [i for i in self.items if not i.ok]

    @property
    def files(self) -> int:
        return sum(i.files for i in self.ok_items)

    @property
    def folders(self) -> int:
        return sum(i.folders for i in self.ok_items)

    @property
    def bytes(self) -> int:
        return sum(i.bytes for i in self.ok_items)

    def summary(self) -> str:
        """What would go, in a sentence, before anything is moved."""
        parts = [f"{self.files:,} file{'' if self.files == 1 else 's'}"]
        if self.folders:
            parts.append(f"{self.folders:,} folder{'' if self.folders == 1 else 's'}")
        text = f"{' and '.join(parts)}, {size_text(self.bytes)}, to the Recycle Bin"
        if self.refused:
            text += f"; {len(self.refused)} left alone"
        return text


@dataclass
class Outcome:
    moved: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    bytes: int = 0


def size_text(n: int) -> str:
    value = float(n)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} bytes" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} bytes"


# ----------------------------------------------------------------------------------------------- where things are

def _key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path)).casefold()


def _link_key(path: str) -> str:
    """The key of the path itself: its folder resolved, the last name not followed."""
    full = os.path.abspath(path)
    head, tail = os.path.split(full)
    return os.path.normcase(os.path.join(os.path.realpath(head), tail)).casefold()


def _known_folder(name: str) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes
        guid = uuid.UUID(_FOLDERID[name])
        data = (ctypes.c_ubyte * 16).from_buffer_copy(
            guid.bytes_le)  # GUID: Data1-3 little endian, as bytes_le gives them
        out = ctypes.c_wchar_p()
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        shell.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                                               ctypes.POINTER(ctypes.c_wchar_p)]
        if shell.SHGetKnownFolderPath(ctypes.byref(data), 0, None, ctypes.byref(out)) != 0:
            return None
        value = out.value
        ctypes.WinDLL("ole32").CoTaskMemFree(out)
        return value
    except (OSError, AttributeError, ValueError):
        return None


def _own_folders() -> list[str]:
    """Latheport's program folder, data folder and settings folder."""
    from .. import footprint, paths, selfupdate
    found = [paths.data_dir()]
    try:
        roots = footprint.Roots.here()
        found += [str(roots.appdata / footprint.APP), str(roots.local / footprint.APP)]
        if roots.app:
            found.append(str(roots.app))
    except (OSError, RuntimeError):
        pass
    app = selfupdate.app_dir()
    if app:
        found.append(str(app))
    return found


def _rules() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(folders refused with everything in them, folders refused only themselves), each as (key, what it is)."""
    env = os.environ
    tree: list[tuple[str, str]] = []

    def add(label: str, *candidates: str | None) -> None:
        for c in candidates:
            if c:
                tree.append((_key(c), label))

    add("the Windows folder", env.get("SystemRoot"), env.get("windir"), _known_folder("windows"))
    add("a Program Files folder", env.get("ProgramFiles"), env.get("ProgramFiles(x86)"), env.get("ProgramW6432"),
        _known_folder("programfiles"), _known_folder("programfilesx86"))
    add("the ProgramData folder", env.get("ProgramData"), _known_folder("programdata"))
    for own in _own_folders():
        add("Latheport's own folder", own)

    exact: list[tuple[str, str]] = []
    users = {c for c in (_known_folder("users"),
                         os.path.join(env["SystemDrive"] + os.sep, "Users") if env.get("SystemDrive") else None)
             if c}
    profiles = {c for c in (env.get("USERPROFILE"), _known_folder("profile")) if c}
    for folder in users:
        exact.append((_key(folder), "the Users folder"))
        try:
            with os.scandir(folder) as it:
                profiles.update(e.path for e in it if e.is_dir(follow_symlinks=False))
        except OSError:
            pass
    for folder in profiles:
        exact.append((_key(folder), "a user's profile folder"))
    return tree, exact


def _inside(key: str, root: str) -> bool:
    return key == root or key.startswith(root.rstrip("\\/") + os.sep)


def _refusal(path: str) -> str | None:
    """Why this path must not go, or None."""
    if not path or not os.path.isabs(path):
        return "not a full path"
    if any(c in path for c in "*?") or path.startswith("\\\\?\\"):
        return "not a plain path"
    link = _is_link(path)
    key = _link_key(path) if link else _key(path)
    if os.path.dirname(key) == key or os.path.splitdrive(key)[1] in ("", os.sep):
        return "a whole drive is never moved to the Recycle Bin"
    parts = [p for p in key.replace("/", os.sep).split(os.sep) if p]
    if any(p in _HIDDEN_FOLDERS for p in parts):
        return "this is Windows' own bookkeeping folder"
    if os.path.basename(key) in _HIDDEN_FILES and os.path.dirname(os.path.dirname(key)) == os.path.dirname(key):
        return "Windows needs this file"
    tree, exact = _rules()
    for root, label in tree:
        if _inside(key, root):
            return f"this is {label} or inside it; moving it could stop Windows or the program working"
    for root, label in exact:
        if key == root:
            return f"this is {label}; what is inside it can go, not the folder itself"
    for root, label in tree + exact:
        if _inside(root, key):
            return f"this folder holds {label}"
    return None


def _is_link(path: str) -> bool:
    return os.path.islink(path) or is_junction(path)


def _measure(path: str) -> tuple[int, int, int]:
    """(files, folders, bytes) under path, links counted as the files they are and never followed."""
    if _is_link(path):
        return 1, 0, 0
    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0, 0
    if not stat.S_ISDIR(st.st_mode):
        return 1, 0, st.st_size
    files = folders = total = 0
    stack = [path]
    while stack:
        folders += 1
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_symlink() or is_junction(entry):
                            files += 1
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            files += 1
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        files += 1
        except OSError:
            pass
    return files, folders, total


# ------------------------------------------------------------------------------------- can the bin take this

def _registry_dword(root, subkey: str, name: str) -> int | None:
    try:
        import winreg
        with winreg.OpenKey(root, subkey) as key:
            value, kind = winreg.QueryValueEx(key, name)
        return int(value) if kind == winreg.REG_DWORD else None
    except (OSError, ImportError, ValueError):
        return None


def _volume_total(root: str) -> int:
    free = ctypes.c_ulonglong()
    total = ctypes.c_ulonglong()
    ctypes.windll.kernel32.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), ctypes.byref(free))
    return total.value


def _bin_reason(path: str, size: int = 0) -> str | None:
    """Why Windows would delete this for good instead of recycling it (so it must not be tried), or None."""
    if sys.platform != "win32":
        return NO_BIN
    if len(path) >= MAX_PATH:
        return f"{NO_BIN}: the path is too long"
    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    if root.startswith("\\\\"):
        return f"{NO_BIN}: it is on a network drive"
    try:
        kernel = ctypes.windll.kernel32
        if kernel.GetDriveTypeW(root) != DRIVE_FIXED:
            return f"{NO_BIN}: it is not on a fixed disk of this computer"
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            if _registry_dword(hive, r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer",
                               "NoRecycleFiles"):
                return f"{NO_BIN}: a policy turns the bin off"
        buf = ctypes.create_unicode_buffer(64)
        if not kernel.GetVolumeNameForVolumeMountPointW(root, buf, 64):
            return f"{NO_BIN}: the drive can't be identified"
        guid = buf.value.split("Volume", 1)[-1].strip("\\")  # \\?\Volume{guid}\
        sub = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume" + "\\" + guid
        if _registry_dword(winreg.HKEY_CURRENT_USER, sub, "NukeOnDelete"):
            return f"{NO_BIN}: the bin is set to delete at once for this drive"
        capacity = _registry_dword(winreg.HKEY_CURRENT_USER, sub, "MaxCapacity")
        limit = capacity * 1024 * 1024 if capacity else _volume_total(root) // 20
        if size > limit:
            return f"{NO_BIN}: it is bigger than the bin's size for this drive ({size_text(limit)})"
    except (OSError, AttributeError):
        return f"{NO_BIN}: the drive's bin settings can't be read"
    return None


# ----------------------------------------------------------------------------------------------------- the plan

def plan(paths) -> Plan:
    """What would go and what would not. Changes nothing."""
    out = Plan()
    seen: dict[str, Item] = {}
    for raw in paths:
        path = os.fspath(raw)
        if not os.path.isabs(path):
            out.items.append(Item(path, False, "not a full path"))
            continue
        path = os.path.abspath(path)
        reason = _refusal(path)
        if reason:
            out.items.append(Item(path, False, reason))
            continue
        if not os.path.lexists(path):
            out.items.append(Item(path, False, "it is gone (moved or deleted since the scan)"))
            continue
        link = _is_link(path)
        files, folders, size = _measure(path)
        item = Item(path, True, files=files, folders=folders, bytes=size, link=link,
                    note="a link: the link itself goes, not what it points to" if link else "")
        why = _bin_reason(path, size)
        if why:
            item.ok, item.reason, item.note = False, why, ""
        key = _link_key(path)
        if key in seen:
            item.ok, item.reason = False, "listed twice"
        seen[key] = seen.get(key, item)
        out.items.append(item)
    # an item inside another ok item goes with it: it is not moved (or counted) twice
    ok_keys = {_link_key(i.path): i for i in out.items if i.ok}
    for item in out.items:
        if not item.ok:
            continue
        parent = os.path.dirname(_link_key(item.path))
        while parent and parent != os.path.dirname(parent):
            if parent in ok_keys and ok_keys[parent] is not item:
                item.ok, item.reason = False, "it is inside a folder that is also going to the bin"
                break
            parent = os.path.dirname(parent)
    return out


# ----------------------------------------------------------------------------------------------------- the move

class _ShFileOp(ctypes.Structure):
    _pack_ = 1 if ctypes.sizeof(ctypes.c_void_p) == 4 else 8
    _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_void_p),
                ("pTo", ctypes.c_void_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_void_p)]


def recycle(path: str) -> None:
    """Move one path to the Recycle Bin or raise OSError. Never deletes for good: anything the bin can't take, or
    that is not a plain full path, raises before shell32 is called."""
    if sys.platform != "win32":
        raise OSError("the Recycle Bin is Windows only")
    if not os.path.isabs(path) or any(c in path for c in "*?") or path.startswith("\\\\?\\"):
        raise OSError("not a plain full path")
    why = _bin_reason(path)
    if why:
        raise OSError(why)
    buf = ctypes.create_unicode_buffer(path + "\0")  # the buffer's own NUL makes the double NUL pFrom needs
    op = _ShFileOp(None, FO_DELETE, ctypes.addressof(buf), None, FLAGS, 0, None, None)
    shell = ctypes.WinDLL("shell32")
    shell.SHFileOperationW.argtypes = [ctypes.POINTER(_ShFileOp)]
    code = shell.SHFileOperationW(ctypes.byref(op))
    if code:
        raise OSError(f"Windows could not move it (error 0x{code:X})")
    if op.fAnyOperationsAborted:
        raise OSError("Windows stopped the move (it may have needed to delete for good)")
    if os.path.lexists(path):
        raise OSError("it is still there (in use, or no permission)")


def move(plan: Plan, *, mover: Callable[[str], None] | None = None) -> Outcome:
    """Move the plan's ok items to the Recycle Bin, one by one. mover(path) raises on failure; the default is the
    real Windows one."""
    send = mover or recycle
    out = Outcome()
    for item in plan.ok_items:
        reason = _refusal(item.path)  # looked at again: the plan may be old, or made by hand
        if reason is None and not os.path.lexists(item.path):
            reason = "it is gone (moved or deleted since the plan)"
        if reason:
            out.failed.append((item.path, reason))
            continue
        try:
            send(item.path)
        except Exception as exc:  # noqa: BLE001 - one item failing must not stop the rest
            out.failed.append((item.path, str(exc) or exc.__class__.__name__))
            continue
        out.moved.append(item.path)
        out.bytes += item.bytes
    return out
