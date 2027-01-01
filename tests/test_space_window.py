"""The Space window (latheport/space/window.py) on generated folders in pytest's temp space: a scan ends on the
result with the folder's real total, a double-click goes into a folder and the path bar comes back out, the map
draws tiles and the kind filter greys the others, a picked file goes to the (stand-in) Recycle Bin only after the
question is answered yes and the rescan stays in the same folder, and duplicates are found and listed."""
import os
import sys
import time

import pytest

if sys.platform != "win32":
    pytest.skip("diskport is Windows only", allow_module_level=True)
pytest.importorskip("diskport")

from latheport.space import window as space
from latheport.space.window import SpaceWindow


@pytest.fixture
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


def pump(app, until, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return until()


def make(root):
    """A small folder: two sub-folders, a picture, a song, a big video, and two identical 2 MB files."""
    root.mkdir()
    (root / "Films").mkdir()
    (root / "Music").mkdir()
    (root / "Films" / "long.mp4").write_bytes(os.urandom(3 << 20))
    (root / "Music" / "song.flac").write_bytes(os.urandom(200_000))
    (root / "photo.jpg").write_bytes(os.urandom(50_000))
    same = os.urandom(2 << 20)
    (root / "copy-a.bin").write_bytes(same)
    (root / "Music" / "copy-b.bin").write_bytes(same)
    return root


@pytest.fixture
def win(app, tmp_path):
    asked = []
    moved = []
    state = {"answer": True}

    def ask(text, info, answer):
        asked.append((text, info, answer))
        return state["answer"]

    def mover(path):
        moved.append(path)
        os.remove(path)

    converted = []
    w = SpaceWindow(str(make(tmp_path / "scan")), recycle_mover=mover, ask=ask, convert=converted.extend)
    w.state, w.asked, w.moved, w.converted = state, asked, moved, converted
    w.resize(1100, 700)
    w.show()
    assert pump(app, lambda: w.pages.currentWidget() is w.result), "the scan never finished"
    yield w
    w.close()
    app.processEvents()


def logical_total(root):
    return sum(os.path.getsize(os.path.join(d, f)) for d, _dirs, files in os.walk(root) for f in files)


def test_the_scan_shows_the_folder_and_its_total(win):
    tree = win.tree
    assert int(tree.logical[1:].sum()) == logical_total(win.tree.root)
    names = [win.folders.topLevelItem(i).text(0) for i in range(win.folders.topLevelItemCount())]
    assert names[0] == "Films\\"  # the biggest first
    assert set(names) == {"Films\\", "Music\\", "copy-a.bin", "photo.jpg"}
    assert "in 5 files" in win.summary.text()


def test_going_into_a_folder_and_back_out(win, app):
    item = next(win.folders.topLevelItem(i) for i in range(win.folders.topLevelItemCount())
                if win.folders.topLevelItem(i).text(0) == "Music\\")
    win._open_item(item, 0)
    assert win.tree.name(win.row) == "Music"
    assert {win.folders.topLevelItem(i).text(0) for i in range(win.folders.topLevelItemCount())} == \
        {"song.flac", "copy-b.bin"}
    crumbs = [win.crumbs.itemAt(i).widget() for i in range(win.crumbs.count())]
    buttons = [c for c in crumbs if hasattr(c, "click")]
    assert buttons[-1].text() == "Music"
    buttons[0].click()
    assert win.row == 0


def test_changing_folder_neither_moves_the_map_nor_leaves_old_legend_buttons_showing(win, app):
    """The legend row under the map is refilled on every folder change: emptied, it used to fold up and let the
    map grow 32 px and shrink back (a jump), and its old buttons kept painting until Qt deleted them. Narrow, so
    the buttons don't all fit: their width used to push the map 128 px narrower and back."""
    win.resize(760, 600)
    pump(app, lambda: False, 0.2)
    sizes = []
    real_resize = win.map.resizeEvent
    win.map.resizeEvent = lambda e: (sizes.append(e.size()), real_resize(e))
    music = next(r for r in win.tree.children(0).tolist() if win.tree.name(r) == "Music")
    old_buttons = list(win.legend_buttons.values())
    win.go(music)
    showing = [b for b in old_buttons if b.isVisible()]  # before Qt has had a chance to delete them
    pump(app, lambda: False, 0.2)
    win.go(0)
    pump(app, lambda: False, 0.2)
    assert sizes == [], f"the map was resized {len(sizes)} times"
    assert showing == []
    # each kind has its button, or is under More where there is no room for it
    assert all(b.isVisible() != (k in win.legend_more_actions) for k, b in win.legend_buttons.items()) and len(win.legend_buttons) >= 2


def test_the_map_draws_every_file_and_the_filter_greys_the_rest(win, app):
    win.map.grab()  # paints it
    rows = {t.row for t in win.map.tiles}
    files = [r for r in range(1, win.tree.rows) if not win.tree.folder[r] and win.tree.size[r] > 0]
    assert set(files) <= rows
    video = next(t for t in win.map.tiles if win.tree.name(t.row) == "long.mp4")
    song = next(t for t in win.map.tiles if win.tree.name(t.row) == "song.flac")
    before = win.map._colour(song).name()
    win.legend_buttons["video"].setChecked(True)
    assert win.map._colour(video).name() == space.KIND_COLOURS["video"]
    assert win.map._colour(song).name() != before
    win.legend_buttons["video"].setChecked(False)
    assert win.map._colour(song).name() == before


def test_a_files_name_on_the_map_reads_on_every_kinds_colour():
    from PySide6.QtGui import QColor

    from latheport.picker import colour
    from latheport.space.window import KIND_COLOURS, ink
    for kind, c in KIND_COLOURS.items():
        a, b = (tuple(QColor(x).getRgb()[:3]) for x in (c, ink(QColor(c))))
        assert colour.contrast(a, b) >= 4.5, kind


def test_recycle_asks_first_and_a_no_moves_nothing(win, app):
    win.show_tab(1)  # Biggest files
    big = win.biggest.topLevelItem(0)
    assert big.text(0) == "long.mp4"
    big.setSelected(True)
    win.state["answer"] = False
    win.recycle_selected()
    assert win.asked[-1][0] == "Move 1 file, 3.0 MB, to the Recycle Bin?" and win.moved == []
    assert os.path.exists(win.tree.path(big.data(0, space.ROW)))


def test_recycle_yes_moves_and_the_rescan_stays_in_the_folder(win, app):
    films = win.tree.row_of(os.path.join(win.tree.root, "Films"))
    win.go(films)
    win.show_tab(0)
    win.folders.topLevelItem(0).setSelected(True)
    target = win.tree.path(win.folders.topLevelItem(0).data(0, space.ROW))
    win.recycle_selected()
    assert win.moved == [target] and not os.path.exists(target)
    assert pump(app, lambda: win.pages.currentWidget() is win.result and win.tree.row_of(target) is None)
    assert win.tree.name(win.row) == "Films"
    assert win.tree.size[win.row] == 0


def test_duplicates_are_found_and_listed(win, app):
    win.show_tab(4)
    win.find_duplicates()
    assert pump(app, lambda: win.dups is not None)
    assert len(win.dups.groups) == 1
    g = win.dups.groups[0]
    assert sorted(os.path.basename(p) for p in g.paths) == ["copy-a.bin", "copy-b.bin"]
    assert win.dup_list.topLevelItem(0).childCount() == 2
    assert "frees 2.0 MB" in win.dup_note.text()


def test_space_is_a_launch_word_handed_to_an_open_latheport():
    """`Latheport.exe --space [folder]`: a word of its own, passed on to a Latheport that's already open."""
    from latheport import instance
    assert instance.MODES["--space"] == "space"
    assert instance.parse_message("--space\nD:\\Downloads") == ([instance.Path("D:\\Downloads")], "space")
    assert instance.parse_message("--space") == ([], "space")


def test_a_missing_folder_or_scanner_is_said_not_raised(app, tmp_path, monkeypatch):
    w = SpaceWindow(str(tmp_path / "not-there"))
    assert w.pages.currentWidget() is w.scan_page and "couldn't be looked through" in w.scan_text.text()
    monkeypatch.setitem(sys.modules, "diskport", None)  # import diskport now raises ImportError
    w.start(str(tmp_path))
    assert "needs Latheport's disk scanner" in w.scan_text.text()
    w.close()


def test_make_smaller_hands_the_picked_files_to_the_main_window(win):
    win.show_tab(1)  # Biggest files
    win.biggest.topLevelItem(0).setSelected(True)
    assert win.smaller_button.isEnabled()
    win.make_smaller()
    assert win.converted == [win.tree.path(win.biggest.topLevelItem(0).data(0, space.ROW))]
    win.biggest.clearSelection()
    win.show_tab(0)
    folder = next(win.folders.topLevelItem(i) for i in range(win.folders.topLevelItemCount())
                  if win.folders.topLevelItem(i).text(0) == "Films\\")
    folder.setSelected(True)
    assert not win.smaller_button.isEnabled()  # a folder: nothing to make smaller from here


def test_scans_one_after_another_never_take_the_program_down(tmp_path):
    """The thread that sorts a scan out was let go while it was still ending, and Qt ends the program for that: 4 of 4 runs
    under a nested event loop. In a program of its own, since it takes the whole run with it."""
    import subprocess
    root = make(tmp_path / "again")
    code = f"""
from latheport.qtdraw import app
a = app()
from PySide6.QtTest import QTest
from latheport.space.window import SpaceWindow
w = SpaceWindow({str(root)!r})
w.show()
for i in range(12):
    QTest.qWait((0, 30, 120, 300)[i % 4])
    w.start({str(root)!r})
for _ in range(1000):  # only as long as it needs: a busy PC took more than 4 s
    QTest.qWait(20)
    if w.pages.currentWidget() is w.result:
        break
w.find_duplicates()
for _ in range(1000):
    QTest.qWait(20)
    if w._dup_job is None:
        break
print("rows", w.biggest.topLevelItemCount(), len(w.dups.groups), flush=True)
w.close()
print("closed", all(j.isFinished() for j in w._running), flush=True)
import os
os._exit(0)
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert (r.returncode, r.stdout.split("\n")[:2]) == (0, ["rows 5 1", "closed True"]), (hex(r.returncode & 0xffffffff), r.stdout, r.stderr[-600:])


def test_picking_something_leaves_the_map_as_it_is(app, win):
    """The words under the list became shorter with a pick, the list narrower, and every tile moved under the pointer."""
    was = win.map.width()
    big = max((tl for tl in win.map.tiles if not win.tree.folder[tl.row]), key=lambda tl: tl.w * tl.h)
    win.map.picked.emit(big.row)
    pump(app, lambda: False, 0.2)
    assert win.selected_paths()
    assert win.map.width() == was
