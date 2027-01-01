import functools
import os
import tempfile
from pathlib import Path

import pytest
from PIL import Image

from latheport import engines, smart
from latheport.speed import full_speed

full_speed()  # a test run has no window in front, so Windows slowed it 2 to 5 times after the first seconds

if os.environ.get("QT_QPA_PLATFORM") == "offscreen" and os.path.isdir(r"C:\Windows\Fonts"):
    # this platform has no fonts of its own and draws boxes: text then has other widths alone than in a whole run
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

# the smart tools' models for the tests that run them: downloaded once (checked against their pinned
# SHA-256s) into a folder of their own, never the one the app uses; CI keeps it between runs
TEST_MODELS = Path(os.environ.get("LATHEPORT_TEST_MODELS") or Path(tempfile.gettempdir()) / "latheport-test-models")


def pytest_addoption(parser):
    parser.addoption("--e2e", action="store_true", help="convert every sample to every format it can reach")
    parser.addoption("--screen", action="store_true", help="Pick a colour on the real screen: full-screen test "
                     "windows, the pointer moved and clicked (tests/screen_accuracy.py)")


@functools.cache
def no_card() -> str:
    """Why nothing can be drawn on a graphics card here (GitHub's machines have none), or ""."""
    import reelport as rp
    from reelport import stage
    try:
        with stage.Stage(64, 64):
            return ""
    except rp.ReelportError as e:
        return str(e)


@functools.cache
def no_sound() -> str:
    """Why nothing can be played here (GitHub's machines have no sound output), or ""."""
    import reelport as rp
    try:
        return "" if any(d["default"] for d in rp.devices()) else "no sound output"
    except rp.ReelportError as e:
        return str(e)


def pytest_configure(config):
    config.addinivalue_line("markers", "graphics_card: draws on a graphics card, and is skipped where there is none")
    config.addinivalue_line("markers", "sound_output: plays on a sound output, and is skipped where there is none")


def pytest_runtest_setup(item):
    for mark, why in (("graphics_card", no_card), ("sound_output", no_sound)):
        if item.get_closest_marker(mark) and why():
            pytest.skip(why())


@pytest.fixture(autouse=True)
def no_installs(monkeypatch):
    """Tests must never install software on the machine."""
    def refuse(key, log=None):
        raise AssertionError(f"test tried to install {key}")
    monkeypatch.setattr(engines, "install", refuse)


@pytest.fixture(autouse=True)
def no_questions_at_the_end(monkeypatch):
    """A sound editor closed with edits asks about them, and nobody is here to answer: they go. (Tests of the question
    put their own answer in.)"""
    import sys
    window = sys.modules.get("latheport.sound.window")
    if window is not None:
        monkeypatch.setattr(window, "ask_save", lambda *_a, **_k: "discard")


@pytest.fixture(autouse=True)
def qt_freed_on_qts_thread(request):
    """A test with Qt windows (the app fixture) can leave them in reference cycles, which only Python's cycle
    collector frees, and it runs on whichever thread happens to allocate then: a later test's server thread deleting
    a window crashed the whole run. Collected here, after each such test, on Qt's own thread."""
    yield
    if "app" in request.fixturenames:
        import gc
        gc.collect()


@pytest.fixture(autouse=True, scope="session")
def qt_windows_gone_before_python():
    """Tests close their windows but rarely delete them: a full run ends with ~470 top-levels left (players' panels,
    cameras, editors, viewers, main windows). Left to Python's shutdown, they went after the modules they lean on, and
    the run ended in an access violation after every test had passed. Deleted here at the end, while Python is whole."""
    yield
    import sys
    widgets = sys.modules.get("PySide6.QtWidgets")
    app = widgets.QApplication.instance() if widgets is not None else None
    if app is None:
        return
    from PySide6.QtCore import QEvent
    for w in widgets.QApplication.topLevelWidgets():
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:  # its C++ side already gone
            pass
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    import gc
    gc.collect()


@pytest.fixture(autouse=True)
def no_ffmpeg_left_in_reelport(request):
    """reelport's FFmpeg path is the DLL's, for the whole process: a test's player window sets it (the player is a
    process of its own in Latheport), and every later test's reelport probe then called FFmpeg's files its own (the
    editor's probe sent ProRes and Theora to reelport). Cleared after each test that loaded reelport. After a player
    test, the events it left queued run first: a player's QTimer.singleShot(0, find_ffmpeg) otherwise fired in the
    next test that pumped events and set the path again (the editor's MPEG-4 timeline then came from reelport).
    Only player tests: running every test's leftover events made a timing-tight editor test in test_gui fail 2 of 6."""
    yield
    import sys
    widgets = sys.modules.get("PySide6.QtWidgets")
    app = widgets.QApplication.instance() if widgets is not None else None
    if app is not None and request.node.path.name.startswith("test_player"):
        app.processEvents()
    rp = sys.modules.get("reelport")
    if rp is not None and hasattr(rp, "ffmpeg") and rp.ffmpeg():
        rp.set_ffmpeg(None)


@pytest.fixture(autouse=True)
def no_real_colours(monkeypatch, tmp_path):
    """Pick a colour's history and ChromaClick's old picks are files of each test's own, never the user's."""
    monkeypatch.setenv("LATHEPORT_COLOURS", str(tmp_path / "colours.sqlite"))
    monkeypatch.setenv("LATHEPORT_CHROMACLICK", str(tmp_path / "chromaclick-none" / "picks.sqlite"))


@pytest.fixture(autouse=True)
def no_models(monkeypatch, tmp_path_factory):
    """No smart tool is installed unless a test asks for them (smart_models): the app's own downloads on this
    computer are never read, so every test sees the same thing on any machine."""
    monkeypatch.setattr(smart, "MODELS", str(tmp_path_factory.getbasetemp() / "no-models"))
    for key in smart.TOOLS:
        engines._cache.pop(key, None)


@pytest.fixture(scope="session")
def model_cache():
    """TEST_MODELS with every smart tool in it, downloaded the first time; skipped without the network or
    ONNX Runtime."""
    if not smart.runtime_found():
        pytest.skip("ONNX Runtime isn't installed (pip install onnxruntime)")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(smart, "MODELS", str(TEST_MODELS))
        for key in smart.TOOLS:
            if not smart.found(key):
                try:
                    smart.download(key)
                except Exception as exc:  # noqa: BLE001 - offline: these tests can't run
                    pytest.skip(f"couldn't download the {key} model: {exc}")
    return TEST_MODELS


@pytest.fixture
def smart_models(monkeypatch, model_cache):
    """Every smart tool installed (from the test cache) for this test."""
    monkeypatch.setattr(smart, "MODELS", str(model_cache))
    engines.refresh()
    yield model_cache
    engines.refresh()


SEVEN_ZIP_PROGRAMS = {"7z", "7z.exe", "7za", "7za.exe", "7zz", "7zr", "7zr.exe", "7zg.exe", "7zfm.exe"}


@pytest.fixture(autouse=True)
def no_7zip(monkeypatch):
    """Latheport doesn't use 7-Zip. CI machines have it installed, so a leftover call would pass
    unnoticed: any test that starts a 7-Zip program fails."""
    import os
    import subprocess
    real = subprocess.Popen

    class Guarded(real):
        def __init__(self, args, *rest, **kwargs):
            if isinstance(args, str):  # a command line: its first word, quoted or not
                first = args[1:].split('"', 1)[0] if args.startswith('"') else (args.split() or [""])[0]
            else:
                first = str(args[0]) if isinstance(args, (list, tuple)) and args else str(args)
            name = os.path.basename(first.replace("\\", "/"))
            if name.lower() in SEVEN_ZIP_PROGRAMS:
                raise AssertionError(f"a test started 7-Zip ({first})")
            super().__init__(args, *rest, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", Guarded)


@pytest.fixture
def without_engine(monkeypatch):
    """Pretend an engine isn't installed: without_engine('ffmpeg')."""
    def hide(*keys):
        real = engines.find

        def fake(key):
            return None if key in keys else real(key)
        monkeypatch.setattr(engines, "find", fake)
    return hide


def needs(engine: str):
    return pytest.mark.skipif(not engines.available(engine), reason=f"{engine} not installed")


@pytest.fixture
def pixport_heif():
    """pixport's HEIC reader, which Latheport reads HEIC with where pixport-native has it (a dependency on Windows,
    so there it must be there); elsewhere HEIC goes through pillow-heif and the test is skipped."""
    import sys

    from pixport import heif
    if not heif.available() and sys.platform != "win32":
        pytest.skip("pixport-native isn't installed here")
    return heif


@pytest.fixture
def heic(tmp_path):
    """A photo-like HEIC written by pillow-heif (x265)."""
    import numpy as np
    import pillow_heif
    pillow_heif.register_heif_opener()
    y, x = np.mgrid[0:96, 0:144].astype(np.float32)
    rgb = np.stack([128 + 90 * np.sin(x / 11), 128 + 80 * np.cos(y / 9), 128 + 60 * np.sin((x + y) / 17)], -1)
    path = tmp_path / "photo.heic"
    Image.fromarray(rgb.astype(np.uint8)).save(path, "HEIF", quality=90)
    return path


@pytest.fixture
def png(tmp_path):
    path = tmp_path / "pic.png"
    img = Image.new("RGBA", (120, 80), (30, 120, 220, 255))
    img.paste((255, 0, 0, 0), (0, 0, 40, 40))  # transparent corner
    img.save(path)
    return path
