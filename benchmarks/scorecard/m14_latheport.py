"""Latheport's player on a disc for m14.py (stage 14f on), started as `Latheport.exe TARGET` starts it
(packaging/gui_entry.py): latheport._as_app, then quickplay.start before anything else is imported (muted, never
handed over, no resume read: an empty settings key), so this process's first moments are the app's and not the
scorecard's (m14.py's own imports take about 120 ms). reelport's window is on the screen once rp_open returns and
shows the first picture by itself while Python loads Qt, so its HWND is printed then ("HWND n"); "READY" follows once
player.Player is built (its settings in a fresh INI file under %TEMP%/m14, removed when it ends: the user's own
settings and recent list are never written).

    python benchmarks/scorecard/m14_latheport.py TARGET

It answers stdin through the player's own code: "chapter_next" / "chapter_prev" (next_chapter, prev_chapter: the
chapter keys), "seek S", "title N" and "playlist N" (play_title: the Titles menu), "dvd_key K" (the keys a user
presses: arrows, Enter, T for the title menu, D for the disc menu; "resume" is the right-click menu's Resume),
"nav", "stats", "quit". Commands sent before the player is built wait for it."""

from __future__ import annotations

import sys

LATHEPORT_KEYS = {"up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "activate": 0x0D, "title_menu": 0x54,
                  "root_menu": 0x44}        # the keys a user presses in Latheport's player (player.KEYS)


def run(target: str) -> int:
    from latheport import _as_app
    _as_app()
    from latheport import quickplay
    st = quickplay.start(target, quickplay.START_MUTED, key=r"Software\Latheport-m14f-none", handover=False)
    if st is None:
        print("OPEN quickplay declined (not a video, music file or disc)", flush=True)
        return 0
    if not st.handle:
        print("OPEN error " + (st.error or ""), flush=True)
        return 0
    import ctypes
    dll = ctypes.CDLL(quickplay.dll_path())         # loaded already by quickplay: the same module
    dll.rp_window.restype = ctypes.c_void_p
    dll.rp_window.argtypes = [ctypes.c_void_p]
    print("HWND", dll.rp_window(st.handle) or 0, flush=True)

    import json
    import os
    import queue
    import threading
    from pathlib import Path

    import reelport as rp
    from PySide6.QtCore import QSettings, QTimer

    from latheport import player as lp
    app = lp.start_app()
    session = rp.Player.adopt(st.handle)
    ini = Path(os.environ["TEMP"]) / "m14" / f"latheport-14f-{os.getpid()}.ini"
    ini.parent.mkdir(parents=True, exist_ok=True)
    settings = QSettings(str(ini), QSettings.Format.IniFormat)
    pl = lp.Player(session, st.path, settings=settings, error=st.error, items=st.items, resumed=st.resumed)
    pl.closed.connect(app.quit)
    print("READY", flush=True)
    if st.error:
        print(f"ERROR {st.error}", flush=True)

    def on_event(ev) -> None:
        if ev.kind == rp.EventKind.ERROR:
            print(f"ERROR {ev.text}", flush=True)
    session.on_event(on_event)
    cmds: queue.Queue = queue.Queue()

    def read():
        for line in sys.stdin:
            cmds.put(line.strip())
            if line.strip() == "quit":
                break
        cmds.put("quit")
    threading.Thread(target=read, daemon=True).start()

    def pump():
        while not cmds.empty():
            cmd = cmds.get()
            try:
                if cmd == "quit":
                    app.quit()
                    return
                if cmd == "stats":
                    print("STATS " + json.dumps(pl.session.stats()), flush=True)
                elif cmd == "chapter_next":
                    pl.next_chapter()
                elif cmd == "chapter_prev":
                    pl.prev_chapter()
                elif cmd.startswith("seek "):
                    pl.seek_to(float(cmd.split()[1]), exact=True)
                elif cmd.startswith(("title ", "playlist ")):
                    pl.play_title(int(cmd.split()[1]))
                elif cmd == "dvd_key resume":
                    pl.dvd_key("resume")
                elif cmd.startswith("dvd_key "):
                    pl.key(LATHEPORT_KEYS[cmd.split()[1]])
                elif cmd == "nav":
                    print("NAV " + json.dumps(pl.nav), flush=True)
            except rp.ReelportError as e:
                print(f"ERROR {cmd}: {e}", flush=True)
    t = QTimer()
    t.timeout.connect(pump)
    t.start(5)
    try:
        app.exec()
    finally:
        settings.sync()
        try:
            ini.unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
