"""HKEY_CURRENT_USER redirected to a scratch key for this process (RegOverridePredefKey, advapi32), so winreg, Qt's
QSettings and everything Latheport writes there lands under HKCU\\Software\\Latheport-test\\<random>, never in the real
keys. The real hive is still read through HKEY_USERS\\<this user's SID>, which the override doesn't touch: that is how
the tests check that a write reached the scratch key and not the real one, and compare the real keys before and after.

    with Sandbox() as box:      # refuses (SandboxError) unless every way of writing is caught
        ...                     # winreg / QSettings / Latheport code: all in box.key
    box.real_changes()          # the real keys' differences since the sandbox began (should be [])
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import uuid

SCRATCH_PARENT = r"Software\Latheport-test"
# the real keys compared before and after (relative to the user's hive)
WATCHED = (r"Software\Latheport", r"Software\Classes\*\shell\Latheport", r"Software\Classes\Directory\shell\Latheport",
           r"Software\Microsoft\Windows\CurrentVersion\Run", r"Software\RegisteredApplications",
           r"Software\Microsoft\Windows\CurrentVersion\Uninstall")


class SandboxError(RuntimeError):
    pass


def sid() -> str:
    out = subprocess.run([r"C:\Windows\System32\whoami.exe", "/user", "/fo", "csv", "/nh"], capture_output=True,
                         text=True, check=True).stdout.strip()
    return out.rsplit(",", 1)[1].strip('"')


def dump(root, key: str) -> dict[str, list]:
    """Every key under root\\key with its values (name, type, data)."""
    import winreg
    out: dict[str, list] = {}
    try:
        with winreg.OpenKey(root, key) as k:
            subkeys, count, _ = winreg.QueryInfoKey(k)
            out[key] = sorted((n, t, repr(d)) for n, d, t in (winreg.EnumValue(k, i) for i in range(count)))
            names = [winreg.EnumKey(k, i) for i in range(subkeys)]
    except OSError:
        return out
    for n in names:
        out.update(dump(root, rf"{key}\{n}"))
    return out


def differences(a: dict, b: dict) -> list[str]:
    """The keys that differ. Something new that doesn't name Latheport is another program's (a PC just started has OneDrive
    add itself to Run); anything of theirs gone or changed, and anything new that names Latheport, counts."""
    def ours(key: str) -> bool:
        gone = [v for v in a.get(key, []) if v not in b.get(key, [])]
        new = [v for v in b.get(key, []) if v not in a.get(key, [])]
        return key not in b or bool(gone) or any("latheport" in f"{key} {v}".lower() for v in new) or (not new and "latheport" in key.lower())
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k) and ours(k))


def _override(handle) -> None:
    import winreg
    adv = ctypes.WinDLL("advapi32")
    adv.RegOverridePredefKey.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    adv.RegOverridePredefKey.restype = ctypes.c_long
    rc = adv.RegOverridePredefKey(ctypes.c_void_p(winreg.HKEY_CURRENT_USER), handle)
    if rc != 0:
        raise SandboxError(f"RegOverridePredefKey failed ({rc})")


def _delete_tree(root, key: str) -> None:
    import winreg
    try:
        with winreg.OpenKey(root, key) as k:
            subs = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except FileNotFoundError:
        return
    for s in subs:
        _delete_tree(root, rf"{key}\{s}")
    winreg.DeleteKey(root, key)


class Sandbox:
    def __init__(self, watched: tuple[str, ...] = WATCHED):
        if sys.platform != "win32":
            raise SandboxError("Windows only")
        self.sid = sid()
        self.name = f"m21-{uuid.uuid4().hex[:12]}"
        self.key = rf"{SCRATCH_PARENT}\{self.name}"  # in the real hive
        self.watched = watched
        self.before: dict = {}
        self.handle = None
        self.parent_was_there = True

    # the real hive, read without the override
    def real(self, key: str) -> str:
        return rf"{self.sid}\{key}"

    def real_dump(self) -> dict:
        import winreg
        out = {}
        for key in self.watched:
            out.update(dump(winreg.HKEY_USERS, self.real(key)))
        return out

    def real_changes(self) -> list[str]:
        return differences(self.before, self.real_dump())

    def scratch_dump(self) -> dict:
        """The scratch key's contents, named as the code under test sees them (relative to its HKEY_CURRENT_USER)."""
        import winreg
        base = self.real(self.key)
        return {k[len(base) + 1:]: v for k, v in dump(winreg.HKEY_USERS, base).items() if k != base}

    def __enter__(self):
        import winreg
        self.before = self.real_dump()
        self.parent_was_there = bool(dump(winreg.HKEY_CURRENT_USER, SCRATCH_PARENT))
        self.handle = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_ALL_ACCESS)
        _override(ctypes.c_void_p(int(self.handle)))
        try:
            self._prove()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _prove(self) -> None:
        """Every way the code under test writes the registry must land in the scratch key: winreg (CreateKeyEx,
        SetValueEx) and Qt's QSettings. One canary each; if either reaches the real hive, this refuses to go on."""
        import winreg

        from PySide6.QtCore import QSettings
        canary = f"Latheport-m21-canary-{uuid.uuid4().hex[:8]}"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, rf"Software\{canary}", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "winreg", 0, winreg.REG_SZ, "1")
        s = QSettings(canary, "qt")
        s.setValue("qsettings", "1")
        s.sync()
        del s
        real = dump(winreg.HKEY_USERS, self.real(rf"Software\{canary}"))
        caught = dump(winreg.HKEY_USERS, self.real(rf"{self.key}\Software\{canary}"))
        if real:  # it reached the real hive: take it out again and refuse
            _delete_tree(winreg.HKEY_USERS, self.real(rf"Software\{canary}"))
            raise SandboxError(f"the override didn't catch a write: it reached HKCU\\Software\\{canary}")
        names = {v[0] for vals in caught.values() for v in vals}
        if not {"winreg", "qsettings"} <= names:
            raise SandboxError(f"the scratch key didn't get every canary: {sorted(names)}")
        _delete_tree(winreg.HKEY_CURRENT_USER, rf"Software\{canary}")

    def __exit__(self, *exc) -> None:
        import winreg
        if self.handle is not None:
            _override(None)  # HKEY_CURRENT_USER is the real one again
            self.handle.Close()
            self.handle = None
        _delete_tree(winreg.HKEY_CURRENT_USER, self.key)
        if self.parent_was_there:
            return
        try:  # the parent too, when this made it and nothing else is in it
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SCRATCH_PARENT) as k:
                empty = winreg.QueryInfoKey(k)[:2] == (0, 0)
            if empty:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, SCRATCH_PARENT)
        except OSError:
            pass
