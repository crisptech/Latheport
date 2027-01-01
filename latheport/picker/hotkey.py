"""Global shortcuts through Windows' RegisterHotKey: Windows itself watches the keys and sends one message when the
shortcut is pressed. Nothing of Latheport runs on other key presses (ChromaClick's keyboard hook ran Python for
every key pressed anywhere, and took F6 to F12 from every program), and the keys are freed again when the
shortcut is turned off or Latheport ends.

The messages arrive at a hidden message-only window made here, on the thread that made it (Qt's), so the
callback runs where the windows are."""

from __future__ import annotations

import ctypes
import sys
import weakref
from ctypes import wintypes

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY = 0x0312
MODIFIERS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN,
             "windows": MOD_WIN, "meta": MOD_WIN}
MOD_ORDER = (("Win", MOD_WIN), ("Ctrl", MOD_CONTROL), ("Alt", MOD_ALT), ("Shift", MOD_SHIFT))
KEYS = {**{chr(c): c for c in range(ord("A"), ord("Z") + 1)}, **{str(d): 0x30 + d for d in range(10)},
        **{f"F{n}": 0x6F + n for n in range(1, 25)},
        "Space": 0x20, "Enter": 0x0D, "Tab": 0x09, "Esc": 0x1B, "Escape": 0x1B, "Backspace": 0x08,
        "Insert": 0x2D, "Delete": 0x2E, "Home": 0x24, "End": 0x23, "PageUp": 0x21, "PageDown": 0x22,
        "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28, "PrintScreen": 0x2C, "Pause": 0x13,
        "ScrollLock": 0x91, **{f"Num{d}": 0x60 + d for d in range(10)}}
_ALIASES = {"print": "PrintScreen", "prtsc": "PrintScreen", "pgup": "PageUp", "pgdn": "PageDown", "del": "Delete",
            "ins": "Insert", "return": "Enter", "spacebar": "Space"}


class ShortcutError(ValueError):
    pass


def parse(text: str) -> tuple[int, int]:
    """"Win+Alt+C" -> (MOD_WIN | MOD_ALT, the C key's code). A shortcut needs one key; a modifier with it unless
    it's a function key (F1 to F24) or Pause (a bare letter would take that letter from every program)."""
    parts = [p.strip() for p in str(text).replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ShortcutError("No shortcut")
    mods, key = 0, None
    for i, p in enumerate(parts):
        low = p.lower()
        if low in MODIFIERS and i < len(parts) - 1:
            mods |= MODIFIERS[low]
            continue
        if i != len(parts) - 1:
            raise ShortcutError(f"“{p}” isn't Ctrl, Alt, Shift or Win")
        name = _ALIASES.get(low) or next((k for k in KEYS if k.lower() == low), None)
        if name is None:
            raise ShortcutError(f"“{p}” isn't a key Latheport knows")
        key = KEYS[name]
    if key is None:
        raise ShortcutError("A shortcut needs a key, not only Ctrl, Alt, Shift or Win")
    bare_ok = 0x70 <= key <= 0x87 or key in (0x13, 0x2C, 0x91)
    if not (mods & (MOD_WIN | MOD_CONTROL | MOD_ALT)) and not bare_ok:
        raise ShortcutError("Add Ctrl, Alt or Win (on its own that key would be taken from every program)")
    if key == 0x7B and not mods:
        raise ShortcutError("F12 on its own is kept by Windows (for debuggers): add Ctrl, Alt, Shift or Win")
    return mods, key


def text(mods: int, key: int) -> str:
    """The shortcut written the way Settings shows it (parse's own spelling)."""
    name = next((k for k, v in KEYS.items() if v == key and k != "Escape"), f"0x{key:02X}")
    return "+".join([n for n, m in MOD_ORDER if mods & m] + [name])


def normal(shortcut: str) -> str:
    return text(*parse(shortcut))


_WINDOWS: dict[int, weakref.ref] = {}  # each Hotkeys window's owner, weakly: a dropped one is simply gone
_CLASS: tuple | None = None  # (name, instance, procedure): made once for the process and never freed


def _window_class() -> tuple:
    """The window class every Hotkeys window is made from. Its window procedure is one for the whole process and is
    kept for good: a procedure made per object and freed with it (a Hotkeys dropped without close(), or its class
    name met again by a new object with the same id) left Windows calling freed memory, which crashed the process."""
    global _CLASS
    if _CLASS is not None:
        return _CLASS
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    def proc(hwnd, msg, wp, lp):
        if msg == WM_HOTKEY:
            ref = _WINDOWS.get(int(hwnd or 0))
            owner = ref() if ref is not None else None
            cb = owner.callbacks.get(int(wp)) if owner is not None else None
            if cb is not None:
                try:
                    cb()
                except Exception:  # noqa: BLE001 - never let a shortcut's error end the program
                    import traceback
                    traceback.print_exc()
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    inst = kernel32.GetModuleHandleW(None)
    name = "LatheportHotkeys"
    procedure = WNDPROC(proc)
    wc = WNDCLASSW(0, procedure, 0, 0, inst, None, None, None, None, name)
    user32.RegisterClassW.restype = wintypes.ATOM
    if not user32.RegisterClassW(ctypes.byref(wc)):
        raise OSError("couldn't make the shortcut window's class")
    _CLASS = (name, inst, procedure)
    return _CLASS


class Hotkeys:
    """Shortcuts held by this process. register() returns None when it worked, else why not (in use by another
    program, or not a shortcut); unregister() and close() free them."""

    def __init__(self):
        self.callbacks: dict[int, object] = {}
        self.hwnd = None
        self._next = 0xB100  # ids of our own

    def _window(self) -> int:
        if self.hwnd:
            return self.hwnd
        user32 = ctypes.windll.user32
        name, inst, _ = _window_class()
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                           wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        HWND_MESSAGE = wintypes.HWND(-3)
        self.hwnd = user32.CreateWindowExW(0, name, name, 0, 0, 0, 0, 0, HWND_MESSAGE, None, inst, None)
        if not self.hwnd:
            raise OSError("couldn't make the shortcut window")
        _WINDOWS[int(self.hwnd)] = weakref.ref(self)
        return self.hwnd

    def register(self, shortcut: str, callback) -> tuple[int | None, str | None]:
        """(the id to unregister it with, None) when it worked; (None, why not) otherwise."""
        if sys.platform != "win32":
            return None, "Shortcuts anywhere are for Windows here"
        try:
            mods, key = parse(shortcut)
        except ShortcutError as exc:
            return None, str(exc)
        return self.register_keys(mods, key, callback)

    def register_keys(self, mods: int, key: int, callback) -> tuple[int | None, str | None]:
        """register() without parse's rules: the picker takes Esc this way while it's on screen, so Esc cancels even
        when another window has the keyboard."""
        if sys.platform != "win32":
            return None, "Shortcuts anywhere are for Windows here"
        hid = self._next
        self._next += 1
        user32 = ctypes.windll.user32
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        if not user32.RegisterHotKey(self._window(), hid, mods | MOD_NOREPEAT, key):
            return None, f"{text(mods, key)} is in use by Windows or another program"
        self.callbacks[hid] = callback
        return hid, None

    def unregister(self, hid: int | None) -> None:
        if hid is None or hid not in self.callbacks:
            return
        user32 = ctypes.windll.user32
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey(self.hwnd, hid)
        self.callbacks.pop(hid, None)

    def close(self) -> None:
        for hid in list(self.callbacks):
            self.unregister(hid)
        if self.hwnd:
            user32 = ctypes.windll.user32
            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.DestroyWindow(self.hwnd)
            _WINDOWS.pop(int(self.hwnd), None)
            self.hwnd = None

    def __len__(self) -> int:
        return len(self.callbacks)


def taken(shortcut: str) -> bool | None:
    """Whether another program holds this shortcut now (tried and freed at once); None when it can't be told."""
    if sys.platform != "win32":
        return None
    h = Hotkeys()
    try:
        hid, why = h.register(shortcut, lambda: None)
        if hid is None:
            return None if why and "in use" not in why else True
        return False
    finally:
        h.close()
