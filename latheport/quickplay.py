"""The player's first moment. packaging/gui_entry.py calls start() on its first lines when Latheport is opened
on one video or music file: reelport.dll opens the window, starts Direct3D, opens the file, shows the first
picture and starts the sound on its own threads while Python goes on to load Qt and the controls (player.py).

Only modules Python has loaded already are used here (os, sys, ctypes, winreg), so the call comes before
anything heavy. A Latheport player that is already open takes the file instead (rp_handover), in a few
milliseconds, and this process ends."""

from __future__ import annotations

import _thread
import ctypes
import os
import shutil
import sys
import time

# What the player plays (by extension; reelport itself says why when a file of these is one it can't play). What
# reelport can't read or decode itself goes to FFmpeg when it is installed (WMV, DV, Theora and the like).
VIDEO = {"mp4", "m4v", "mov", "mkv", "webm", "avi", "ts", "mts", "m2ts", "mpg", "mpeg", "vob", "flv", "f4v",
         "ogv", "wmv", "asf", "dv", "3gp", "3g2", "divx", "mxf"}
SOUND = {"mp3", "mp2", "mpa", "m4a", "m4b", "aac", "flac", "wav", "ogg", "oga", "opus", "mka", "ac3", "eac3", "ec3", "dts",
         "wma", "aiff", "aif", "wv"}
PLAYABLE = VIDEO | SOUND

# reelport.h's flags
ACCEPT_HANDOVER = 32768
HOST_INPUT = 65536
START_MUTED = 16384
HIDDEN = 4096
HOST_FRAMES = 131072
# where Latheport paints the pictures itself (playerwindow.wanted: always off Windows), reelport opens no window
FLAGS = ACCEPT_HANDOVER | (HOST_FRAMES if sys.platform != "win32" or os.environ.get("LATHEPORT_QT_PLAYER") == "1" else HOST_INPUT)
UNSUPPORTED = -4  # reelport.h's RP_E_UNSUPPORTED: an image with neither VIDEO_TS nor BDMV

# Where the player keeps its volume and where long files were left: QSettings("Latheport", "Latheport") under
# "player/" (player.py writes them, through Qt; this reads the registry directly so the first sound is at the right
# level and a long film starts where it was left).
SETTINGS_KEY = r"Software\Latheport\Latheport\player"
HANDOVER_MS = 1500

# What a song without a cover shows (the setting "player/visualizer"; the player and the main window's menu share it).
VISUAL_KEY = "player/visualizer"
VISUALS = {"bars": "Bars (the spectrum)", "levels": "Levels (a meter a channel)", "off": "Off (a music note)"}
VISUAL_DEFAULT = "bars"


def playable(path: str) -> bool:
    """Whether Latheport opens this file in the player (by its extension; an HLS playlist or a DASH manifest is one
    too)."""
    return os.path.splitext(path)[1].lower().lstrip(".") in PLAYABLE or is_stream(path)


# Tags only HLS playlists have: a .m3u8 holding one of them is a stream (reelport plays it as one video), not a list
# of files to play in turn.
HLS_TAGS = ("#EXT-X-TARGETDURATION", "#EXT-X-STREAM-INF", "#EXT-X-MEDIA-SEQUENCE", "#EXT-X-ENDLIST", "#EXT-X-MEDIA:")


def is_hls(path) -> bool:
    """Whether `path` is an HLS stream (reelport plays it as one video): a web address whose path ends in .m3u8, or
    a .m3u8 file that starts with #EXTM3U and holds HLS tags (a plain playlist of files is not one, nor an IPTV
    list whose channels have an HLS tag after them: an HLS playlist names its tags before its first segment)."""
    s = str(path).strip()
    if is_url(s):
        return s.split("?", 1)[0].split("#", 1)[0].lower().endswith(".m3u8")
    if not s.lower().endswith(".m3u8"):
        return False
    try:
        with open(s, "rb") as f:
            head = f.read(65536)
    except OSError:
        return False
    text = head.decode("utf-8", "replace").lstrip("\ufeff").lstrip()
    if not text.startswith("#EXTM3U"):
        return False
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            break  # the first entry, before any HLS tag
        if any(line.startswith(t) for t in HLS_TAGS):
            return True
    # a tag further down (#EXT-X-ENDLIST at the end): HLS, unless the entries are IPTV channels
    lower = text.lower()
    return any(t in text for t in HLS_TAGS) and "group-title=" not in lower and "tvg-" not in lower


def is_dash(path) -> bool:
    """Whether `path` is a DASH stream (reelport plays it as one video): a web address whose path ends in .mpd, or a
    .mpd file whose start holds an MPD element (as reelport tells them)."""
    s = str(path).strip()
    if is_url(s):
        return s.split("?", 1)[0].split("#", 1)[0].lower().endswith(".mpd")
    if not s.lower().endswith(".mpd"):
        return False
    try:
        with open(s, "rb") as f:
            head = f.read(16384)
    except OSError:
        return False
    return b"<MPD" in head


def is_stream(path) -> bool:
    """Whether `path` is an HLS or DASH stream: one video, its segments read from the web (or beside the file)."""
    return is_hls(path) or is_dash(path)


def is_url(text) -> bool:
    """Whether `text` is an address the player opens (http://, https://, an IPTV channel's udp://, or a camera's
    rtsp://, any case; rtsps:// too, which reelport refuses by name); reelport reads it."""
    t = str(text).strip()
    return t[:8].lower().startswith(("http://", "https://", "udp://", "rtsp://", "rtsps://"))


def is_rtsp(text) -> bool:
    """Whether `text` is a camera's address (rtsp:// or rtsps://, any case)."""
    return str(text).strip()[:8].lower().startswith(("rtsp://", "rtsps://"))


def split_credentials(url) -> tuple[str, str, str]:
    """(the address without its user name and password, the user name, the password; %XX decoded): user:password@
    taken out of an address, so that nothing shown or kept (the title, the playlist, Recent, the settings) holds
    them. An address without them comes back as it is, with "" for both."""
    import re  # here, not at the top: start() runs before anything else is loaded
    from urllib.parse import unquote
    s = str(url).strip()
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)([^/?#]*)@(.*)$", s)
    if not m:
        return s, "", ""
    user, _, password = m.group(2).partition(":")
    return m.group(1) + m.group(3), unquote(user), unquote(password)


def user_agent() -> str:
    """What the player's web requests call themselves: Latheport and its version, nothing about the user or the PC."""
    from . import __version__
    return f"Latheport/{__version__}"


class Options(ctypes.Structure):  # rp_options
    _fields_ = [("size", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("parent", ctypes.c_void_p),
                ("x", ctypes.c_int32), ("y", ctypes.c_int32), ("width", ctypes.c_int32), ("height", ctypes.c_int32),
                ("start", ctypes.c_double), ("video_track", ctypes.c_int64), ("sound_track", ctypes.c_int64),
                ("volume", ctypes.c_double), ("speed", ctypes.c_double)]


class Start:
    """What start() did: a session `handle` playing `path`; or `handed_over` to an open player; or an `error`.
    `items` is the whole list when several files, a folder or a playlist were opened (path is the first);
    `resumed` is where the file was started when it was left there last time (0: the beginning)."""

    def __init__(self, path: str, handle: int = 0, error: str = "", handed_over: bool = False,
                 items: list | None = None, resumed: float = 0.0, credentials: tuple | None = None):
        self.path, self.handle, self.error, self.handed_over = path, handle, error, handed_over
        self.items, self.resumed = items, resumed
        # a camera's (user, password, allow_basic) from user:password@ in its address (path is the address without
        # them): kept in memory for the player, never saved
        self.credentials = credentials


IS_LIST = b"the address is a playlist"  # reelport's statistics say it a few ms after such an address answers


class Follow:
    """An address may turn out to be a list (an IPTV provider's, a station's): it is then read and its first entry
    opened here, while Python goes on to load Qt, instead of 0.5 s later by the player's window. The window asks
    `take` for what was done, once. From then on nothing more is opened here, so exactly one of the two opens the
    first entry."""

    def __init__(self, dll, handle: int, url: str, key: str):
        self.dll, self.handle, self.url, self.key = dll, handle, url, key
        self.lock = _thread.allocate_lock()
        self.reading = self.taken = self.done = False
        self.then = None
        # what was read: reelport's JSON as a dict (None: it can't be read, `why`); the entry opened here ("": none),
        # where it was started, and its load's error and code when that failed at once
        self.got: dict | None = None
        self.why, self.opened, self.at, self.load_why, self.load_code = "", "", 0.0, "", 0
        _thread.start_new_thread(self.run, ())

    def take(self, then) -> bool:
        """The player's window is up: True when the address is a list being followed, and `then(self)` is called when
        it has been (from the thread that calls or the follower's); False: it isn't, or not known yet, and the window
        does what it does for any address."""
        with self.lock:
            self.taken = True
            if not self.reading:
                return False
            if not self.done:
                self.then = then
                return True
        then(self)
        return True

    def run(self) -> None:
        d, buf = self.dll, ctypes.create_string_buffer(4096)
        d.rp_stats.restype = ctypes.c_size_t
        d.rp_stats.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        d.rp_state.restype = ctypes.c_int32
        d.rp_state.argtypes = [ctypes.c_void_p]
        while True:
            state = d.rp_state(self.handle)
            d.rp_stats(self.handle, buf, len(buf))
            with self.lock:
                if self.taken:
                    return
                if IS_LIST in buf.value:
                    self.reading = True
                    break
            if state != 1:  # reelport.State.OPENING: it plays, or it failed in another way
                return
            time.sleep(0.004)
        # Python hands over between threads every 5 ms, and the other one is busy loading Qt: each small step here (a
        # module's file read) would wait that long
        turn = sys.getswitchinterval()
        sys.setswitchinterval(0.0002)
        try:
            self.follow()
        except Exception as exc:  # noqa: BLE001 - the window has to hear how it ended
            self.why = self.why or str(exc)
        finally:
            sys.setswitchinterval(turn)
        with self.lock:
            self.done = True
            then = self.then
        if then is not None:
            then(self)

    def follow(self) -> None:
        import json
        d, cap = self.dll, 1 << 16
        d.rp_read_list.restype = ctypes.c_size_t
        d.rp_read_list.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_size_t]
        while True:
            buf = ctypes.create_string_buffer(cap)
            n = d.rp_read_list(self.url, buf, cap)
            if n == 0:
                self.why = _last_error(d)
                return
            if n < cap:
                break
            cap = n + 256
        self.got = json.loads(buf.raw[:n].decode("utf-8", "replace"))
        first = next((u for u in (str(e.get("url") or "").strip() for e in self.got.get("entries") or [])), "")
        if not is_url(first) or is_rtsp(first):
            return  # a file, or a camera (its password is the window's to take out)
        self.at = resume_at(first, self.key)
        d.rp_load.restype = ctypes.c_int32
        d.rp_load.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_double, ctypes.c_uint32]
        with self.lock:
            if self.taken:
                return
            self.opened = first
        self.load_code = d.rp_load(self.handle, first, self.at, 0)
        if self.load_code < 0:
            self.load_why = _last_error(d) or f"error {self.load_code}"


FOLLOWS: dict[int, Follow] = {}  # by session handle, until the player's window takes them


def dll_path() -> str:
    """reelport.dll: in the built app, next to the reelport package in the bundle; from source, the one the package
    loads (reelport.dll_path's rule: REELPORT_DLL, beside the package, else the repository's build), found without
    importing the package, whose import takes about 45 ms that the first picture would wait for."""
    name = {"win32": "reelport.dll", "darwin": "libreelport.dylib"}.get(sys.platform, "libreelport.so")
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "reelport", name)
    if os.environ.get("REELPORT_DLL"):
        return os.environ["REELPORT_DLL"]
    from importlib.util import find_spec
    spec = find_spec("reelport")
    if spec is None or not spec.origin:
        from reelport import dll_path as package_dll
        return str(package_dll())
    here = os.path.dirname(os.path.realpath(spec.origin))
    beside = os.path.join(here, name)
    if os.path.exists(beside):
        return beside
    return os.path.join(os.path.dirname(os.path.dirname(here)), "target", "release", name)


def saved(name: str, key: str = SETTINGS_KEY) -> str | None:
    """One of the player's settings as player.py wrote it through Qt, as text; None when there is none. Windows:
    straight from the registry, Qt isn't loaded yet; elsewhere the player's window is Qt's, so Qt comes first anyway
    (its settings are a file there)."""
    try:
        import winreg
    except ImportError:
        value = _qt_settings().value(f"player/{name}")
        return None if value is None else str(value)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return None


def _qt_settings():
    from PySide6.QtCore import QSettings
    return QSettings("Latheport", "Latheport")


def saved_sound(key: str = SETTINGS_KEY) -> tuple[float, bool]:
    """(volume 0 to 1, muted) as the player left them; (1.0, False) when there's nothing saved."""
    volume, muted = saved("volume", key), saved("muted", key)
    try:
        level = 1.0 if volume is None else min(max(int(volume), 0), 100) / 100
    except ValueError:
        level = 1.0
    return level, str(muted).lower() in ("1", "true")


def find_ffmpeg() -> str:
    """ffmpeg.exe where engines.find looks first (PATH, winget's links and packages, Program Files), found with os
    alone ("" when it isn't there): reelport plays what it can't read or decode itself through it. A Chocolatey
    launcher is left to engines.find (player.py asks it once Qt is up and opens such a file again)."""
    if sys.platform != "win32":
        found = shutil.which("ffmpeg")
        if found:
            return found
        extra = ("/opt/homebrew/bin", "/usr/local/bin") if sys.platform == "darwin" else ()
        return next((p for p in (os.path.join(d, "ffmpeg") for d in extra) if os.path.isfile(p)), "")
    local = os.environ.get("LOCALAPPDATA", "")
    places = [os.path.join(d, "ffmpeg.exe") for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    places.append(os.path.join(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe"))
    packages = os.path.join(local, "Microsoft", "WinGet", "Packages")
    try:
        for name in sorted(os.listdir(packages), reverse=True):
            if name.startswith("Gyan.FFmpeg"):
                for sub in sorted(os.listdir(os.path.join(packages, name)), reverse=True):
                    places.append(os.path.join(packages, name, sub, "bin", "ffmpeg.exe"))
    except OSError:
        pass
    places.append(os.path.join(os.environ.get("ProgramFiles", ""), "ffmpeg", "bin", "ffmpeg.exe"))
    for exe in places:
        if os.path.isabs(exe) and os.path.isfile(exe) and not os.path.isfile(
                os.path.join(os.path.dirname(os.path.dirname(exe)), "choco.exe")):
            return exe
    return ""


def resume_at(path: str, key: str = SETTINGS_KEY) -> float:
    """Where this file was left last time (resume.py), read from the player's settings; 0 for the beginning."""
    text = saved("resume", key)
    if not text:
        return 0.0
    from .resume import find
    return find(text, path)


def _last_error(dll) -> str:
    buf = ctypes.create_string_buffer(1024)
    dll.rp_last_error(buf, len(buf))
    return buf.value.decode("utf-8", "replace")


def start_list(paths: list[str], extra_flags: int = 0, key: str = SETTINGS_KEY) -> Start | None:
    """Plays several files, folders or playlists as one list (the first file now, the rest next); None when
    there's nothing in them to play."""
    from .playlist import expand
    items, _ = expand(paths)
    if not items:
        return None
    s = start(str(items[0]), extra_flags, key, handover=len(items) == 1)
    if s is not None and not s.handed_over:
        # files as text; an address (a str) as it is: one from a station's list keeps its title and its list
        s.items = [p if isinstance(p, str) else str(p) for p in items]
    return s


def start(path: str, extra_flags: int = 0, key: str = SETTINGS_KEY, handover: bool = True) -> Start | None:
    """Plays `path` in reelport's window (None when it isn't a video or music file: the caller goes on as
    before). A session another Latheport player has open takes the file instead (handed_over). A playlist
    (.m3u, .m3u8, or a station's .pls, .asx, .wax, .wvx, .xspf, also at an address) plays its entries in turn."""
    web = is_url(path)
    if os.path.splitext(path.split("?", 1)[0].split("#", 1)[0].strip())[1].lower() in (".pls", ".asx", ".wax", ".wvx", ".xspf"):
        return start_list([path.strip() if web else path], extra_flags, key)
    shown, creds = path, None
    disc = None if web else _disc(path)
    if disc:
        path = shown = disc  # a DVD or Blu-ray: its folder, image or drive as reelport opens it (discs.canonical)
    elif web:
        path = path.strip()  # an address plays whatever its name ends in (reelport says why when it can't)
        shown, user, password = split_credentials(path) if is_rtsp(path) else (path, "", "")
        creds = (user, password, False) if user else None  # reelport takes them from the address it opens
    elif is_stream(path):
        path = os.path.abspath(path)  # an HLS playlist or a DASH manifest is one stream, not a list of files
    elif os.path.splitext(path)[1].lower() in (".m3u", ".m3u8"):
        return start_list([path], extra_flags, key)
    elif not playable(path):
        return None
    else:
        path = os.path.abspath(path)
    try:
        dll = ctypes.CDLL(dll_path())
    except OSError as exc:
        return Start(shown, error=f"The player's library couldn't be loaded ({exc}).")
    dll.rp_handover.restype = ctypes.c_int32
    dll.rp_handover.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    dll.rp_open.restype = ctypes.c_void_p
    dll.rp_open.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(Options)]
    dll.rp_last_error.restype = ctypes.c_size_t
    dll.rp_last_error.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    if disc and _other_image(dll, disc):
        return None  # an image of something else (a program's installer): the main window takes it, as before
    if handover and not extra_flags & HIDDEN:
        if sys.platform == "win32":
            ctypes.windll.user32.AllowSetForegroundWindow(-1)  # the open player may come to the front with it
        if (dll.rp_handover(path, HANDOVER_MS) == 0) if not FLAGS & HOST_FRAMES else _hand_over(path):
            return Start(shown, handed_over=True)
    if hasattr(dll, "rp_set_user_agent"):
        dll.rp_set_user_agent.restype = ctypes.c_int32
        dll.rp_set_user_agent.argtypes = [ctypes.c_wchar_p]
        dll.rp_set_user_agent(user_agent())
    ffmpeg = find_ffmpeg()
    if ffmpeg and hasattr(dll, "rp_set_ffmpeg"):
        dll.rp_set_ffmpeg.restype = ctypes.c_int32
        dll.rp_set_ffmpeg.argtypes = [ctypes.c_wchar_p]
        dll.rp_set_ffmpeg(ffmpeg)
    volume, muted = saved_sound(key)
    at = resume_at(shown, key)
    o = Options(size=ctypes.sizeof(Options), flags=FLAGS | extra_flags | (START_MUTED if muted else 0), volume=volume,
                speed=1.0, start=at)
    handle = dll.rp_open(_source(path) if disc else path, ctypes.byref(o))
    if not handle:
        return Start(shown, error=_last_error(dll), credentials=creds)
    if web and not is_rtsp(path) and path[:4].lower() != "udp:":
        FOLLOWS[handle] = Follow(dll, handle, path, key)
    return Start(shown, handle=handle, resumed=at, credentials=creds)


def _hand_over(path: str) -> bool:
    """Whether a player open in a window of its own (playerwindow.py) took the file: reelport hands files over between
    windows of its own only. A camera's name and password go along; nothing else can read the channel."""
    from .instance import ask
    return "\n" not in path and ask(f"open {path}", wait_ms=HANDOVER_MS) == "ok"


def _disc(path: str) -> str | None:
    """The disc `path` names, as reelport opens it (discs.canonical), or None."""
    from .discs import canonical
    return canonical(path)


def _source(disc: str) -> str:
    """What reelport opens for a disc: its own folder (discs.source), where it also looks for protection."""
    from .discs import source
    return source(disc)


def _other_image(dll, disc: str) -> bool:
    """Whether an .iso holds no DVD or Blu-ray at all (reelport reads its files and finds neither VIDEO_TS nor BDMV: a
    program's installer, a backup), asked before it is played; a protected or damaged disc is the player's to
    explain."""
    if not disc.lower().endswith(".iso") or not hasattr(dll, "rp_disc_titles_json"):
        return False
    dll.rp_disc_open.restype = ctypes.c_void_p
    dll.rp_disc_open.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    dll.rp_disc_titles_json.restype = ctypes.c_size_t
    dll.rp_disc_titles_json.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    dll.rp_disc_close.argtypes = [ctypes.c_void_p]
    dll.rp_last_code.restype = ctypes.c_int32
    d = dll.rp_disc_open(disc.split("|", 1)[0], 0)
    if not d:
        return False  # not readable as a disc: reelport says why when it is played
    try:
        n = dll.rp_disc_titles_json(d, None, 0)
        return n == 0 and dll.rp_last_code() == UNSUPPORTED
    finally:
        dll.rp_disc_close(d)
