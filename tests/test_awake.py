"""awake.py: the PC doesn't sleep during long work, and the screen stays on during a film. On Windows the answer comes
from Windows itself (its execution state), not from our own calls."""

import ctypes
import subprocess
import sys
import threading

import pytest

from latheport import awake

from .conftest import needs
from .test_player import (  # noqa: F401 - fixtures
    app,
    close_player,
    needs_reelport,
    open_player,
    pump,
    rp,
    samples,
    settings,
)

windows = pytest.mark.skipif(sys.platform != "win32", reason="reads Windows' own state")
SYSTEM, DISPLAY = 1, 2


def state() -> int:
    """What Windows is asked to keep going, by any program (SystemExecutionState): 1 the system, 2 the display."""
    v = ctypes.c_ulong()
    assert ctypes.WinDLL("powrprof").CallNtPowerInformation(16, None, 0, ctypes.byref(v), 4) == 0
    return v.value & 3


@pytest.fixture
def quiet():
    if state():
        pytest.skip("another program keeps this PC awake now, so nothing can be told apart")


@windows
def test_windows_stays_awake_while_held_and_no_longer(quiet):
    with awake.hold("a test") as h:
        assert h.held and state() == SYSTEM
        with awake.hold("another", screen=True):
            assert state() == SYSTEM | DISPLAY
        assert state() == SYSTEM  # the first is still held
    assert state() == 0
    h.release()  # twice does no harm
    with pytest.raises(ValueError), awake.hold("a failing one"):
        raise ValueError
    assert state() == 0


@windows
def test_a_hold_isnt_tied_to_the_thread_that_took_it(quiet):
    got = []
    t = threading.Thread(target=lambda: got.append(awake.Hold("from a thread", screen=True)))
    t.start()
    t.join()
    assert state() == SYSTEM | DISPLAY
    got[0].release()
    assert state() == 0


@windows
def test_it_ends_with_the_process(quiet):
    code = ("import os; from latheport import awake; h = awake.Hold('x', screen=True); assert h.held; "
            "print('held', flush=True); input(); os._exit(3)")
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held" and state() == SYSTEM | DISPLAY
    p.communicate("\n", timeout=20)
    assert p.returncode == 3 and state() == 0


def test_a_system_that_refuses_stops_nothing(monkeypatch):
    def refuse(*_a):
        raise OSError("no such thing here")
    for name in ("_windows", "_mac", "_linux"):
        monkeypatch.setattr(awake, name, refuse)
    ran = []
    with awake.hold("work") as h:
        ran.append(h.held)
    assert ran == [False]


@needs_reelport
@needs("ffmpeg")
@windows
def test_the_screen_stays_on_while_a_film_plays_and_not_while_it_is_paused(app, samples, settings, quiet):  # noqa: F811
    p, session = open_player(app, samples("mp4"), settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        assert state() & DISPLAY
        p.toggle()
        assert pump(app, lambda: p.state == rp.State.PAUSED) and state() & DISPLAY == 0
        p.toggle()
        assert pump(app, lambda: p.state == rp.State.PLAYING) and state() & DISPLAY
    finally:
        close_player(app, p, session)
    assert p.awake is None and state() & DISPLAY == 0


@pytest.mark.sound_output
@needs_reelport
@needs("ffmpeg")
@windows
def test_a_song_keeps_the_pc_awake_but_not_the_screen(app, samples, settings, quiet):  # noqa: F811
    p, session = open_player(app, samples("wav"), settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING and p.sound_only)
        p.keep_awake()
        assert state() == SYSTEM
    finally:
        close_player(app, p, session)


@windows
def test_a_conversion_holds_the_pc_awake(quiet, tmp_path, monkeypatch):
    from latheport import cli, pipeline
    seen = []
    real = pipeline.convert
    monkeypatch.setattr(pipeline, "convert", lambda *a, **k: (seen.append(state()), real(*a, **k))[1])
    f = tmp_path / "a.csv"
    f.write_text("a,b\n1,2\n", encoding="utf-8")
    assert cli.main([str(f), "--to", "json"]) == 0
    assert seen == [SYSTEM] and state() == 0
