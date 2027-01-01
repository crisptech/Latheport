import sys

from latheport import _as_app

_as_app()  # before anything loads NumPy: the player, the window and the command line all start here

if len(sys.argv) == 2 and not sys.argv[1].startswith("-"):
    # One video or music file (a double-click): reelport opens the window, the file, the first picture and the
    # sound on its own threads before anything heavy is imported; the player's controls follow (player.py).
    # Anything else, and a file of another kind, goes on to the main window below.
    from latheport.quickplay import start as _quickstart

    _started = _quickstart(sys.argv[1])
    if _started is not None:
        from latheport.player import main as _player

        sys.exit(_player(_started))

if len(sys.argv) > 2 and sys.argv[1] == "--play":
    # Several files, a folder or a playlist for the player (`latheport play A B C`): the first plays as above, the
    # rest follow in its playlist.
    from latheport.quickplay import start_list as _startlist

    _started = _startlist(sys.argv[2:])
    from latheport.player import main as _player

    sys.exit(_player(_started, paths=sys.argv[2:]))

if len(sys.argv) > 1 and sys.argv[1] == "--cli":
    # started by latheport-cli.exe (packaging/launcher): take its console, so Ctrl+C reaches
    # this program too; output goes to the handles it passed on (its console, a pipe or a file)
    import ctypes

    ctypes.windll.kernel32.AttachConsole(-1)  # ATTACH_PARENT_PROCESS

    # a window program doesn't get Python's Ctrl+C handling: without this, Windows ends it on the
    # spot (temporary folder and all). Ctrl+C becomes Python's SIGINT, which the CLI turns into
    # a clean stop.
    import _thread
    import signal

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
    def _on_ctrl(event: int) -> int:
        if event in (0, 1):  # CTRL_C_EVENT, CTRL_BREAK_EVENT
            _thread.interrupt_main(signal.SIGINT)
            return 1
        return 0

    ctypes.windll.kernel32.SetConsoleCtrlHandler(_on_ctrl, 1)
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:  # nothing passed on: write to the console itself
            setattr(sys, name, open("CONOUT$", "w", encoding="utf-8", errors="replace"))  # noqa: SIM115
    from latheport.cli import main as cli_main

    # an exception that leaves this file becomes a crash window, which would hold up a script
    # until someone closes it: a terminal tool reports it on stderr and exits instead
    try:
        code = cli_main(sys.argv[2:])
    except Exception:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        code = 1
    sys.exit(code)

try:
    from latheport.instance import main

    sys.exit(main())
except Exception:
    # Started by an update's last step (`--updated MARKER`) and stopped before its window opened: end at once, so the
    # launcher puts the old version back. The crash window would keep this open until the launcher takes it for started.
    import os

    mark = sys.argv[sys.argv.index("--updated") + 1:][:1] if "--updated" in sys.argv else []
    if not mark or os.path.exists(mark[0]):
        raise
    import contextlib
    import traceback

    with contextlib.suppress(OSError), open(mark[0] + ".error.txt", "w", encoding="utf-8") as f:
        traceback.print_exc(file=f)
    os._exit(1)
