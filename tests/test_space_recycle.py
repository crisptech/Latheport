"""Space's Recycle Bin move: what is refused, that plan() changes nothing, and that nothing can be deleted for good.

Only test_a_real_move (opt in with LATHEPORT_TEST_RECYCLE=1) touches the real Recycle Bin, with one tiny file."""

import hashlib
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from latheport import paths, selfupdate
from latheport.safety import is_junction
from latheport.space import recycle

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the Recycle Bin is Windows only")


def env_path(name: str) -> str:
    value = os.environ.get(name)
    assert value, f"{name} is not set on this PC"
    return value


def test_refuses_the_windows_folder_and_all_inside_it():
    windows = env_path("SystemRoot")
    assert recycle._refusal(windows)
    assert "Windows folder" in recycle._refusal(os.path.join(windows, "System32", "kernel32.dll"))
    assert recycle._refusal(windows.lower()) and recycle._refusal(windows.upper())  # case does not matter


def test_refuses_program_files_and_program_data():
    for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        folder = os.environ.get(name)
        if folder:
            assert recycle._refusal(folder), name
            assert recycle._refusal(os.path.join(folder, "Anything", "file.txt")), name


def test_refuses_the_users_folder_and_each_profile_but_not_what_is_inside():
    profile = env_path("USERPROFILE")
    users = os.path.dirname(profile)
    assert "Users folder" in recycle._refusal(users)
    assert "profile" in recycle._refusal(profile)
    with os.scandir(users) as it:
        folders = [e.path for e in it if e.is_dir(follow_symlinks=False) and not recycle._is_link(e.path)]
    assert profile in folders
    for folder in folders:
        assert recycle._refusal(folder), folder
    assert recycle._refusal(os.path.join(profile, "Downloads", "big.iso")) is None
    assert recycle._refusal(os.path.join(profile, "Desktop")) is None


def test_refuses_a_drive_root_and_windows_bookkeeping():
    drive = os.path.splitdrive(env_path("SystemRoot"))[0] + "\\"
    assert "drive" in recycle._refusal(drive)
    for name in ("$Recycle.Bin", "System Volume Information", "pagefile.sys", "hiberfil.sys", "swapfile.sys"):
        assert recycle._refusal(drive + name), name
    assert recycle._refusal(drive + "$Recycle.Bin\\S-1-5-21\\$R123.txt")
    assert recycle._refusal(drive + "other.sys") is None


def test_refuses_latheports_own_folders(monkeypatch, tmp_path):
    app = tmp_path / "Latheport-app"
    app.mkdir()
    monkeypatch.setattr(selfupdate, "app_dir", lambda: app)
    assert "own folder" in recycle._refusal(str(app))
    assert "own folder" in recycle._refusal(str(app / "Latheport.exe"))
    assert "own folder" in recycle._refusal(paths.data_dir())
    assert "own folder" in recycle._refusal(os.path.join(paths.data_dir(), "models", "x.onnx"))
    assert "holds" in recycle._refusal(str(Path(paths.data_dir()).parent))  # the folder around it
    assert recycle._refusal(str(tmp_path / "somewhere-else.txt")) is None


def test_refuses_on_another_drive_letter(monkeypatch):
    for name, value in (("SystemRoot", "D:\\Windows"), ("windir", "D:\\Windows"), ("SystemDrive", "D:"),
                        ("ProgramFiles", "D:\\Program Files"), ("ProgramFiles(x86)", "D:\\Program Files (x86)"),
                        ("ProgramW6432", "D:\\Program Files"), ("ProgramData", "D:\\ProgramData"),
                        ("USERPROFILE", "D:\\Users\\someone")):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(recycle, "_known_folder", lambda name: None)
    monkeypatch.setattr(recycle, "_own_folders", lambda: ["D:\\Apps\\Latheport"])
    assert recycle._refusal("D:\\Windows\\notepad.exe")
    assert recycle._refusal("D:\\Windows")
    assert recycle._refusal("D:\\Program Files\\Thing\\x.dll")
    assert recycle._refusal("D:\\Program Files (x86)")
    assert recycle._refusal("D:\\ProgramData\\Thing")
    assert recycle._refusal("D:\\Users") and recycle._refusal("D:\\Users\\someone")
    assert recycle._refusal("D:\\Apps\\Latheport\\Latheport.exe")
    assert recycle._refusal("D:\\") and recycle._refusal("D:\\$Recycle.Bin")
    assert recycle._refusal("D:\\Users\\someone\\Documents\\a.docx") is None
    assert recycle._refusal("D:\\Stuff\\a.docx") is None


def test_refuses_what_is_not_a_plain_full_path():
    for bad in ("", "relative\\file.txt", "C:\\a\\*.txt", "C:\\a\\f?.txt", "\\\\?\\C:\\a\\b.txt"):
        assert recycle._refusal(bad), bad


def make_tree(root: Path) -> Path:
    tree = root / "tree"
    (tree / "sub" / "deeper").mkdir(parents=True)
    (tree / "a.txt").write_bytes(b"a" * 100)
    (tree / "sub" / "b.bin").write_bytes(b"b" * 2000)
    (tree / "sub" / "deeper" / "c.bin").write_bytes(b"c" * 30)
    (tree / "empty").mkdir()
    return tree


def snapshot(root: Path):
    out = {}
    for p in sorted(root.rglob("*")):
        st = p.stat()
        out[str(p)] = (st.st_mtime_ns, hashlib.md5(p.read_bytes()).hexdigest() if p.is_file() else "")
    return out


def test_plan_changes_nothing(tmp_path):
    tree = make_tree(tmp_path)
    before = snapshot(tmp_path)
    p = recycle.plan([tree, tree / "a.txt", tmp_path / "nope.txt", os.environ["SystemRoot"]])
    assert snapshot(tmp_path) == before
    assert os.path.exists(os.environ["SystemRoot"])
    assert [i.ok for i in p.items] == [True, False, False, False]  # a.txt is inside the folder that goes


def test_plan_counts_what_would_go(tmp_path):
    tree = make_tree(tmp_path)
    lone = tmp_path / "lone.txt"
    lone.write_bytes(b"x" * 7)
    p = recycle.plan([str(tree), str(lone)])
    assert (p.files, p.folders, p.bytes) == (4, 4, 100 + 2000 + 30 + 7)
    assert "4 files and 4 folders" in p.summary() and "2.1 KB" in p.summary()
    assert recycle.plan([lone]).summary().startswith("1 file, 7 bytes")


def test_a_path_that_vanished_is_refused_not_an_error(tmp_path):
    p = recycle.plan([tmp_path / "gone.txt"])
    assert not p.items[0].ok and "gone" in p.items[0].reason
    assert (p.files, p.folders, p.bytes) == (0, 0, 0)


def test_a_path_listed_twice_goes_once(tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x")
    p = recycle.plan([f, f])
    assert [i.ok for i in p.items] == [True, False] and p.files == 1


def make_junction(link: Path, target: Path) -> None:
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
    if done.returncode:
        pytest.skip("cannot make a junction here")


def test_a_junction_is_known_on_every_python(tmp_path):
    """os.path.isjunction and DirEntry.is_junction came with Python 3.12; on 3.11 a junction counted as the folder it
    points to, and a link in the Markdown window ended in an error."""
    real = make_tree(tmp_path)
    make_junction(tmp_path / "link", real)
    assert is_junction(tmp_path / "link") and is_junction(str(tmp_path / "link"))
    assert not is_junction(real) and not is_junction(real / "a.txt") and not is_junction(tmp_path / "gone")
    with os.scandir(tmp_path) as it:
        assert {e.name for e in it if is_junction(e)} == {"link"}


def test_a_junction_is_moved_as_the_link_and_never_followed(tmp_path):
    real = make_tree(tmp_path)
    link = tmp_path / "link"
    make_junction(link, real)
    p = recycle.plan([link])
    item = p.items[0]
    assert item.ok and item.link and "link" in item.note
    assert (item.files, item.folders, item.bytes) == (1, 0, 0)  # what it points to is not counted
    windows_link = tmp_path / "to-windows"
    make_junction(windows_link, Path(os.environ["SystemRoot"]))
    assert recycle.plan([windows_link]).items[0].ok  # the link goes; Windows is not touched
    assert recycle.plan([windows_link / "System32"]).items[0].ok is False  # through the link is Windows
    assert os.path.isdir(os.environ["SystemRoot"])


def test_move_gives_the_fake_mover_exactly_the_ok_items(tmp_path):
    keep = tmp_path / "keep.txt"
    keep.write_text("x")
    gone = tmp_path / "gone.txt"
    tree = make_tree(tmp_path)
    p = recycle.plan([keep, gone, tree, os.environ["SystemRoot"]])
    sent = []
    out = recycle.move(p, mover=sent.append)
    assert sent == [str(keep), str(tree)]
    assert out.moved == sent and out.failed == []
    assert out.bytes == 1 + 2130
    assert keep.exists()  # the fake moved nothing


def test_move_reports_failures_and_goes_on(tmp_path):
    a, b, c = (tmp_path / n for n in "abc")
    for f in (a, b, c):
        f.write_bytes(b"12345")
    p = recycle.plan([a, b, c])

    def mover(path):
        if path.endswith("b"):
            raise OSError("in use")

    out = recycle.move(p, mover=mover)
    assert out.moved == [str(a), str(c)] and out.failed == [(str(b), "in use")] and out.bytes == 10


def test_move_looks_again_at_a_plan_made_by_hand(tmp_path):
    hand = recycle.Plan([recycle.Item(os.environ["SystemRoot"], True), recycle.Item(str(tmp_path / "vanished"), True)])
    sent = []
    out = recycle.move(hand, mover=sent.append)
    assert sent == [] and len(out.failed) == 2 and out.moved == []


def test_the_default_mover_is_the_recycle_bin_one(monkeypatch, tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x")
    sent = []
    monkeypatch.setattr(recycle, "recycle", sent.append)
    assert recycle.move(recycle.plan([f])).moved == [str(f)] and sent == [str(f)]


def test_an_item_the_bin_cannot_take_is_refused_and_never_sent(monkeypatch, tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x")
    monkeypatch.setattr(recycle, "_bin_reason", lambda path, size=0: f"{recycle.NO_BIN}: test")
    p = recycle.plan([f])
    assert not p.items[0].ok and recycle.NO_BIN in p.items[0].reason
    sent = []
    assert recycle.move(p, mover=sent.append).moved == [] and sent == []


def test_the_real_mover_refuses_before_the_shell_when_the_bin_cannot_take_it(monkeypatch, tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x")
    monkeypatch.setattr(recycle, "_bin_reason", lambda path, size=0: recycle.NO_BIN)
    monkeypatch.setattr(recycle.ctypes, "WinDLL", lambda *a, **k: pytest.fail("shell32 was called"))
    with pytest.raises(OSError, match="Recycle Bin"):
        recycle.recycle(str(f))
    assert f.exists()
    for bad in ("relative.txt", str(tmp_path / "*.txt"), "\\\\?\\" + str(f)):
        with pytest.raises(OSError):
            recycle.recycle(bad)


def test_bin_reasons():
    assert recycle._bin_reason("\\\\server\\share\\f.txt")
    assert "too long" in recycle._bin_reason("C:\\" + "a" * 300)
    assert recycle._bin_reason(os.environ["SystemRoot"] + "\\x", size=10**18)  # bigger than any bin


def test_the_bin_turned_off_for_a_drive_is_found(monkeypatch):
    real = recycle._registry_dword
    monkeypatch.setattr(recycle, "_registry_dword",
                        lambda root, sub, name: 1 if name == "NukeOnDelete" else real(root, sub, name))
    assert "delete at once" in recycle._bin_reason(os.environ["SystemRoot"] + "\\x")
    monkeypatch.setattr(recycle, "_registry_dword", lambda root, sub, name: 1 if name == "NoRecycleFiles" else None)
    assert "policy" in recycle._bin_reason(os.environ["SystemRoot"] + "\\x")


def test_there_is_no_permanent_delete_in_the_module():
    source = Path(recycle.__file__).read_text(encoding="ascii")
    for word in ("os.remove", "os.unlink", "shutil.rmtree", "os.rmdir", "Path.unlink", ".unlink(", "rmtree"):
        assert word not in source, word
    assert recycle.FLAGS & recycle.FOF_ALLOWUNDO and recycle.FLAGS & recycle.FOF_WANTNUKEWARNING


@pytest.mark.skipif(os.environ.get("LATHEPORT_TEST_RECYCLE") != "1", reason="set LATHEPORT_TEST_RECYCLE=1")
def test_a_real_move(tmp_path):
    f = tmp_path / f"latheport-recycle-test-{uuid.uuid4().hex[:8]}.txt"
    f.write_text("recycle test")
    p = recycle.plan([f])
    assert p.items[0].ok, p.items[0].reason
    out = recycle.move(p)
    print("moved to the Recycle Bin:", f.name)
    assert out.failed == [] and out.moved == [str(f)] and out.bytes == 12
    assert not f.exists()
