"""One Latheport window per user. The first launch takes a lock and opens the window; later
launches (a right-click on more files) hand their files to it and exit. That hand-off needs only
QtCore and QtNetwork, so it runs before the window code and the converters are imported."""

from __future__ import annotations

import getpass
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QLockFile
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from . import textsize

SERVER_NAME = f"Latheport-{getpass.getuser()}"

# A command-line flag, and the first line of a forwarded message, saying what to do with the
# files. Without one they're opened for converting (one video or music file alone is played:
# packaging/gui_entry.py; Markdown files open in the Markdown window: main), so the right-click menu says
# --convert outright.
CONVERT_MARKER = "--convert"
EXTRACT_MARKER = "--extract"
VIEW_MARKER = "--view"
EDIT_MARKER = "--edit"  # the player's Edit button: the main window with the file, then the editor
TRAY_MARKER = "--tray"  # Start with Windows (startup.py): the notification area only, no window
UNINSTALL_MARKER = "--uninstall"  # Windows' Installed apps (uninstall.py): the uninstall window
QUIT_MARKER = "--quit"  # `latheport uninstall`: the open window and its icon close
SPACE_MARKER = "--space"  # the Space window (space/window.py), with a folder to scan or none
SOUND_MARKER = "--sound"  # the sound editor (sound/window.py), with a file to open or none
PHOTO_MARKER = "--photo"  # the photo editor (photo/window.py), with a picture to open or none
VIDEO_MARKER = "--video"  # the video editor (video/window.py), with a project or a file to begin with, or none
MARKDOWN_MARKER = "--markdown"  # the Markdown window, one per file (a file already open comes to the front)
MODES = {CONVERT_MARKER: "convert", EXTRACT_MARKER: "extract", VIEW_MARKER: "view", EDIT_MARKER: "edit",
         TRAY_MARKER: "tray", UNINSTALL_MARKER: "uninstall", QUIT_MARKER: "quit", MARKDOWN_MARKER: "markdown",
         SPACE_MARKER: "space", SOUND_MARKER: "sound", PHOTO_MARKER: "photo", VIDEO_MARKER: "video"}
WAIT_S = 15  # how long a launch waits for the open window to answer


def forward(files: list[str], mode: str = "convert", server: str = SERVER_NAME) -> bool:
    """If Latheport is already open, hand it our files and let it handle them."""
    sock = QLocalSocket()
    sock.connectToServer(server)
    if not sock.waitForConnected(300):
        return False
    marker = [m for m, name in MODES.items() if name == mode and mode != "convert"]
    sock.write("\n".join(marker + files).encode("utf-8"))
    while sock.bytesToWrite() and sock.waitForBytesWritten(1000):
        pass  # a long list goes out in several writes; this process may exit right after
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.UnconnectedState:
        sock.waitForDisconnected(1000)
    return True


def parse_message(data: str) -> tuple[list[Path], str]:
    """(files, "convert" | "extract" | "view" | "edit" | "markdown" | ...)"""
    lines = [ln for ln in data.splitlines() if ln.strip()]
    if lines and lines[0] in MODES:
        return [Path(p) for p in lines[1:]], MODES[lines[0]]
    return [Path(p) for p in lines], "convert"


def open_in_window(files: list[str], mode: str = "convert") -> bool:
    """Hand files to Latheport's main window: the open one, or a new Latheport that opens it (the player's
    Convert and Edit buttons). The player's process never loads the window itself, so a conversion goes on
    when the player is closed. False when no new process could be started."""
    if forward(files, mode):
        return True
    marker = next(m for m, name in MODES.items() if name == mode)
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, marker, *files]
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        cmd = [str(pythonw if pythonw.exists() else sys.executable), "-m", "latheport", "--gui", marker, *files]
    import subprocess
    try:
        subprocess.Popen(cmd, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


def open_in_player(files: list[str]) -> bool:
    """Play these files as a double-click would: an open player takes one over (quickplay's hand-over), else a new
    player starts; several play as a list. False when no process could be started."""
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, *files] if len(files) == 1 else [sys.executable, "--play", *files]
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        cmd = [str(pythonw if pythonw.exists() else sys.executable), "-m", "latheport", "play", *files]
    import subprocess
    try:
        subprocess.Popen(cmd, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


def listen(server: QLocalServer, handle) -> None:
    """Call handle(message) for each message another Latheport process sends. A long file list
    can arrive in pieces, so each is handled once its sender hangs up."""
    def on_connection():
        conn = server.nextPendingConnection()
        buf = bytearray()

        def read():
            buf.extend(bytes(conn.readAll()))

        def done():
            if conn.property("handled"):
                return
            conn.setProperty("handled", True)
            read()
            handle(buf.decode("utf-8", "replace"))
            conn.deleteLater()
        conn.readyRead.connect(read)
        conn.disconnected.connect(done)
        if conn.state() == QLocalSocket.UnconnectedState:  # it was over before we got here
            done()
    server.newConnection.connect(on_connection)


# The player is a process of its own (quickplay.py, player.py). It answers on a channel of its own, so the
# notification area's menu can show and drive what is playing: one command line in, one line back.
PLAYER_SERVER = f"Latheport-player-{getpass.getuser()}"
ASK_MS = 250  # how long the menu waits for the player's answer


def ask(command: str, server: str = PLAYER_SERVER, wait_ms: int = ASK_MS) -> str | None:
    """Send the open player one command (player.Player.remote) and return its answer; None when no player is open
    or it didn't answer in time. Blocking calls only, so it works from a thread without an event loop (the
    notification area's menu is evaluated on puretech-tray's own thread)."""
    sock = QLocalSocket()
    sock.connectToServer(server)
    if not sock.waitForConnected(wait_ms):
        return None
    try:
        sock.write((command.strip() + "\n").encode("utf-8"))
        sock.waitForBytesWritten(wait_ms)
        buf = bytearray()
        deadline = time.monotonic() + wait_ms / 1000
        while b"\n" not in buf:
            left = int((deadline - time.monotonic()) * 1000)
            if left <= 0:
                break
            got = sock.waitForReadyRead(left)
            buf.extend(bytes(sock.readAll()))
            if not got and sock.state() == QLocalSocket.UnconnectedState:
                break
        return buf.split(b"\n", 1)[0].decode("utf-8", "replace") if b"\n" in buf else None
    finally:
        sock.abort()


def serve(server: QLocalServer, handle) -> None:
    """Answer ask() on `server`: handle(command) returns the answer line (an exception answers nothing)."""
    def on_connection():
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            buf = bytearray()

            def read(conn=conn, buf=buf):
                buf.extend(bytes(conn.readAll()))
                if b"\n" not in buf or conn.property("answered"):
                    return
                conn.setProperty("answered", True)
                line = buf.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
                try:
                    answer = str(handle(line) or "")
                except Exception:  # noqa: BLE001 - the asking side gets no answer and moves on
                    answer = ""
                conn.write((answer.replace("\n", " ") + "\n").encode("utf-8"))
                conn.flush()
                conn.disconnectFromServer()
            conn.readyRead.connect(read)
            conn.disconnected.connect(conn.deleteLater)
            read()
    server.newConnection.connect(on_connection)


def player_server(handle, name: str = PLAYER_SERVER) -> QLocalServer | None:
    """The player's end of the channel (only this user can reach it); None when another player holds the name."""
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(name):
        return None
    serve(server, handle)
    return server


def main(argv: list[str] | None = None) -> int:
    """Open the window, or hand the files to the one that's open."""
    from . import _as_app
    _as_app()
    argv = [a for a in (sys.argv[1:] if argv is None else argv) if a != "--gui"]
    argv, after_update = update_flags(argv)
    mode = next((MODES[a] for a in argv if a in MODES), None)
    files = [str(Path(a).resolve()) for a in argv if a not in MODES]
    if mode is None:  # no word for what to do (a double-click, Open with): Markdown files go to their window
        from .mdfile import is_markdown
        mode = "markdown" if files and all(is_markdown(f) for f in files) else "convert"
    lock = QLockFile(str(Path(tempfile.gettempdir()) / f"{SERVER_NAME}.lock"))
    deadline = time.monotonic() + WAIT_S
    while not lock.tryLock(0):  # QLockFile frees a lock its owner left behind when it crashed
        if forward(files, mode, SERVER_NAME):  # the open one may still be starting, or closing
            return 0
        if time.monotonic() > deadline:
            _busy()
            return 1
        time.sleep(0.1)
    if mode == "quit":  # nothing was open to close
        lock.unlock()
        return 0
    if mode == "markdown" and files:  # its page on screen before the rest of Latheport loads (gui.run finds it)
        from .mdwindow import open_first
        open_first(files)
    from .gui import run
    return run(files, mode, lock, after_update)


def update_flags(argv: list[str]) -> tuple[list[str], dict]:
    """What the update's last step passes (packaging/launcher/src/update.rs): `--updated MARKER` to the new version,
    `--update-failed VERSION` to the old one when the new one didn't start. Taken out, so they aren't files."""
    rest, flags = [], {}
    it = iter(argv)
    for a in it:
        if a in ("--updated", "--update-failed"):
            flags[a.lstrip("-")] = next(it, "")
        else:
            rest.append(a)
    return rest, flags


def _busy() -> None:
    """The open window holds the lock but isn't answering: say so, rather than open a second."""
    from PySide6.QtWidgets import QApplication

    from . import gui
    textsize.follow()
    app = QApplication.instance() or QApplication(sys.argv[:1])  # a dialog needs one
    gui.apply_theme(app)
    gui.Message(None, "Latheport", "Latheport is already open but isn't answering.",
                "Close it (or end it in Task Manager) and try again.").exec()
