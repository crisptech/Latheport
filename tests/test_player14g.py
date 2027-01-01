"""M14 14g: a disc's first picture. quickplay.start reaches rp_open without importing the reelport package (its import
took 42 to 50 ms before rp_open when Latheport runs from source; the built app joins its bundle's folder instead), and
the DLL it loads is the one the package loads. Each check has a control that must fail."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from .test_player import needs_reelport, rp

ROOT = Path(__file__).resolve().parents[1]
KIT = Path(os.environ.get("LATHEPORT_M14_KIT") or ROOT / "work" / "m14" / "discs")


def fresh(code: str, **env) -> list[str]:
    """Runs code in a fresh interpreter; its RESULT line's words."""
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT),
                         env={**os.environ, **env}, timeout=120, check=False)
    lines = [ln for ln in out.stdout.splitlines() if ln.startswith("RESULT ")]
    assert lines, out.stderr[-2000:]
    return lines[-1].split(" ", 2)[1:]


@needs_reelport
def test_the_dll_is_found_without_importing_the_package():
    imported, path = fresh("import sys; from latheport import quickplay; p = quickplay.dll_path(); "
                           "print('RESULT', 'reelport' in sys.modules, p)", REELPORT_DLL="")
    assert imported == "False"
    assert Path(path).resolve() == Path(rp.dll_path()).resolve() and Path(path).is_file()
    # REELPORT_DLL wins, as the package's own rule has it
    other = str(ROOT / "nowhere" / "reelport.dll")
    assert fresh("from latheport import quickplay; print('RESULT', 'x', quickplay.dll_path())",
                 REELPORT_DLL=other)[1] == other
    # the control: the way before 14g (the package's dll_path) imports it, and the check above sees that
    assert fresh("import sys; from reelport import dll_path; print('RESULT', 'reelport' in sys.modules, dll_path())",
                 REELPORT_DLL="")[0] == "True"


@needs_reelport
def test_a_disc_starts_before_the_package_is_imported():
    disc = KIT / "dvd-ntsc"
    if not disc.exists():
        pytest.skip("the M14 test kit's dvd-ntsc isn't here (work/m14/make_discs.py makes it)")
    code = f"""
import sys
from latheport import quickplay
s = quickplay.start({str(disc)!r}, extra_flags=quickplay.HIDDEN | quickplay.START_MUTED,
                    key=r'Software\\Latheport-test\\none', handover=False)
before = 'reelport' in sys.modules
import reelport
p = reelport.Player.adopt(s.handle)
print('RESULT', before, bool(s.handle) and not s.error)
p.close()
"""
    assert fresh(code, REELPORT_DLL="") == ["False", "True"]
