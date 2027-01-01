"""speed.py: Latheport and the programs it runs stay out of Windows 11's efficiency mode."""

import subprocess
import sys

import pytest

from latheport import engines
from latheport.speed import full_speed

ASK = """
import ctypes, sys, time
from ctypes import wintypes
%s
k32 = ctypes.WinDLL("kernel32")
k32.GetCurrentProcess.restype = wintypes.HANDLE
k32.GetProcessInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
state = (wintypes.ULONG * 3)(1, 0, 0)
for _ in range(40):  # up to 2 s: whoever started us sets it just after the start
    assert k32.GetProcessInformation(k32.GetCurrentProcess(), 4, state, 12)
    if state[1]:
        break
    time.sleep(0.05)
print(state[1], state[2])
"""
PYTHON = getattr(sys, "_base_executable", sys.executable)  # a venv's python.exe only starts this one, which would not inherit it
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own setting")


def asked(first: str = "") -> str:
    return subprocess.run([sys.executable, "-c", ASK % first], capture_output=True, text=True, check=True, timeout=60).stdout.strip()


@windows
def test_a_program_started_the_plain_way_is_left_to_windows():
    assert asked() == "0 0"  # the control: without this the next two would prove nothing


@windows
def test_an_engine_runs_at_full_speed():
    assert engines.run([PYTHON, "-c", ASK % ""]).stdout.strip() == "1 0"


@windows
def test_the_app_runs_at_full_speed():
    assert asked("import latheport; latheport._as_app()") == "1 0"


@windows
def test_a_program_that_has_ended_does_no_harm():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert full_speed(p) in (True, False)
    assert engines.run([sys.executable, "-c", "pass"]).returncode == 0


def test_what_is_not_a_program_does_no_harm():
    assert full_speed(object()) is False
