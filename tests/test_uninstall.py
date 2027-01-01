"""The uninstaller (uninstall.py, footprint.py, the window and latheport-cli.exe --finish-uninstall), never on this
PC's own Latheport: HKEY_CURRENT_USER is redirected to a scratch key for the test (tests/regsandbox.py, which refuses
to run unless winreg and QSettings writes both land there), and every folder (AppData, Local AppData, %TEMP%, the
Start menu, the app's folder) is one of pytest's. The real keys are compared before and after each test.

The gate: every feature that writes is run for real (settings, presets, colours, Default apps, the right-click menu,
Start with Windows, the Start menu shortcut, a smart-tool download, an update, resume positions, a recording...),
the registry and folders are snapshotted, Latheport is uninstalled, and they are snapshotted again: what is left is
exactly what was there before plus what is left alone on purpose (and, with a Keep choice, what it keeps). Its control
drops one entry from the list: the gate must then fail."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest

from latheport import defaults, footprint, uninstall
from latheport.footprint import COLOURS, ENGINES, SETTINGS, Roots

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")

from .regsandbox import Sandbox, SandboxError, differences

LAUNCHER = Path(__file__).resolve().parent.parent / "packaging" / "launcher"
DROP = os.environ.get("LATHEPORT_TEST_DROP_ENTRY", "")  # a control run: this entry left off the list


@pytest.fixture
def box():
    with Sandbox() as b:
        yield b
    assert b.real_changes() == []  # the real keys are as they were


@pytest.fixture
def roots(tmp_path, monkeypatch, box) -> Roots:
    """Scratch folders for everything, and the code pointed at them."""
    import getpass

    from latheport import engines, instance, smart
    base = tmp_path / "pc"
    appdata, local, temp = base / "AppData" / "Roaming", base / "AppData" / "Local", base / "Temp"
    programs = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    app = base / "Apps" / "Latheport"  # made by use_every_feature (the unzip), or a test of its own
    for d in (appdata, local, temp, programs, app.parent):
        d.mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    for var in ("LATHEPORT_PRESETS", "LATHEPORT_COLOURS", "LATHEPORT_MODELS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(engines, "ENGINE_HOME", str(local / "Latheport" / "engines"))
    monkeypatch.setattr(smart, "HOME", str(local / "Latheport"))
    monkeypatch.setattr(smart, "MODELS", str(local / "Latheport" / "models"))
    monkeypatch.setattr(defaults, "notify", lambda: None)  # Explorer isn't told about a scratch key
    # no real Latheport is asked to close: the names its window and player answer on are the test's own
    monkeypatch.setattr(instance, "SERVER_NAME", f"Latheport-test-{uuid.uuid4().hex[:8]}")
    monkeypatch.setattr(instance, "PLAYER_SERVER", f"Latheport-test-player-{uuid.uuid4().hex[:8]}")
    return Roots(appdata=appdata, local=local, temp=temp, programs=programs, app=app, user=getpass.getuser())


# ---------------------------------------------------------------- what is there

def snapshot(box: Sandbox, r: Roots) -> set[str]:
    """Every registry key and value in the scratch key and every file and folder in the scratch folders."""
    out = set()
    for key, vals in box.scratch_dump().items():
        out.add(f"reg:{key}")
        out |= {f"reg:{key}|{n}={d}" for n, _t, d in vals}
    base = r.appdata.parents[1]
    for p in base.rglob("*"):
        out.add(f"{'dir' if p.is_dir() else 'file'}:{p.relative_to(base).as_posix()}")
    return out


def _set(key: str, name: str, value: str = "x") -> None:
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)


def plant_others(r: Roots) -> None:
    """What other programs and the user have, as on a real PC: none of it may change."""
    import winreg
    classes = footprint.CLASSES
    _set(rf"{classes}\.mp4\OpenWithProgids", "VLC.mp4")  # a sibling value in a key Windows owns
    _set(rf"{classes}\.mkv", "", "VLC.mkv")
    _set(rf"{classes}\*\shell\Other\command", "", "other.exe %1")
    _set(rf"{classes}\Directory\shell\Other\command", "", "other.exe %1")
    _set(rf"{footprint.SFA}\.zip\shell\Other\command", "", "other.exe %1")
    _set(footprint.RUN, "OtherApp", r"C:\Other\other.exe")
    _set(footprint.REGAPPS, "OtherPlayer", r"Software\Other\Capabilities")
    _set(rf"{footprint.UNINSTALL}\OtherApp", "DisplayName", "Other App")
    _set(rf"{footprint.NOTIFICATIONS}\Other.App", "Enabled", "1")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Other\Settings", 0, winreg.KEY_SET_VALUE):
        pass
    (r.appdata / "OtherApp").mkdir()
    (r.appdata / "OtherApp" / "settings.ini").write_text("x", encoding="utf-8")
    (r.temp / "something-else").mkdir()
    (r.temp / "latheport-test-models").mkdir()  # named like Latheport's, but not one tempfile made
    (r.temp / "latheport-test-models" / "model.onnx").write_bytes(b"x")
    mine = r.app.parent / "Latheport.failed"  # the user's own folder named like an update's: no marker
    mine.mkdir()
    (mine / "my photos.txt").write_text("keep", encoding="utf-8")
    (r.programs / "Other.lnk").write_bytes(b"L")
    # Windows' shell, the first time a program writes a shortcut, fills in keys and caches of its own (Internet
    # zones, the shell extension cache, Local AppData\Microsoft\Windows\Caches): already there on a real PC, so
    # written here before the "before" snapshot, by another program's shortcut outside the folders compared
    from puretech_tray.shortcut import create_shortcut
    outside = r.appdata.parents[2] / "other-program"
    outside.mkdir(exist_ok=True)
    create_shortcut(str(outside / "Other.lnk"), "Other.App", sys.executable)


def use_every_feature(r: Roots) -> dict[str, Path]:
    """Every feature that writes, through Latheport's own code wherever it can run in a test."""
    import winreg

    from PySide6.QtCore import QSettings

    from latheport import (
        capture,
        engines,
        gui,
        options,
        recent,
        resume,
        selfupdate,
        startup,
        theme,
    )
    from latheport.picker.history import History, Pick
    # settings (the registry, as the app keeps them), resume positions, recent files, the recordings folder
    s = QSettings("Latheport", "Latheport")
    s.setValue("player/volume", 0.4)
    s.setValue("watch/list", '[{"folder": "C:/x", "target": "pdf"}]')
    video = r.app.parent / "film.mkv"
    video.write_bytes(b"\0" * 1000)
    s.setValue(resume.KEY, resume.remember(None, video, 600.0, 3600.0))
    recent.add(s, str(video))
    recordings = r.app.parent / "Videos" / "Latheport"
    s.setValue(capture.FOLDER_KEY, str(recordings))
    s.sync()
    recordings.mkdir(parents=True)  # what capture does before a recording; reelport writes the MP4
    (recordings / "Recording 2026-12-06 20-00-00.mp4").write_bytes(b"\0" * 2000)
    # presets, colours
    options.save_preset("Mine", {"quality": 70})
    History().add(Pick((10, 20, 30)))
    # Windows: Default apps, the right-click menu, Start with Windows, the Start menu shortcut
    defaults.install()
    gui.install_context_menu()
    startup.enable()
    gui.install_start_menu()
    # what Windows writes once a notification shows (stand-in)
    _set(rf"{footprint.NOTIFICATIONS}\{footprint.APP_ID}", "ShowInActionCenter", "1")
    # a smart tool and ONNX Runtime downloaded (stand-ins for the download), a download a crash stopped, winget
    ort = Path(engines.ENGINE_HOME) / "onnxruntime-1.20.1-win_amd64" / "onnxruntime" / "capi"
    ort.mkdir(parents=True)
    (ort / "onnxruntime.dll").write_bytes(b"\0" * 50_000)
    (Path(engines.ENGINE_HOME) / "latheport-ort-abcd1234").mkdir()
    (Path(engines.ENGINE_HOME) / "gmsh").mkdir()  # before 2.0, for CAD parts
    (Path(engines.ENGINE_HOME) / "gmsh" / "gmsh-4.15.dll").write_bytes(b"\0" * 90_000)
    (Path(engines.ENGINE_HOME) / "latheport-gmsh-abcd1234").mkdir()
    model = r.local / "Latheport" / "models" / "upscale"
    model.mkdir(parents=True)
    (model / "model.onnx").write_bytes(b"\0" * 30_000)
    (r.local / "Latheport" / "models" / "latheport-ocr-ab12cd34").mkdir()
    engines.remember_winget("Gyan.FFmpeg")
    # LibreOffice's profile and its lock, as a conversion made them before 2.0 (2.0 no longer runs LibreOffice)
    (r.local / "Latheport" / "libreoffice-profile" / "user").mkdir(parents=True)
    (r.local / "Latheport" / "libreoffice-profile" / "user" / "registrymodifications.xcu").write_bytes(b"<x/>")
    (r.local / "Latheport" / "libreoffice-profile.lock").write_bytes(b"")
    # %TEMP%: the theme's icons, the one-window lock a crash left, work folders a crash left
    theme._theme_icons("#123456")
    (r.temp / f"Latheport-{r.user}.lock").write_text("1234\n", encoding="utf-8")
    for prefix in ("latheport-", "latheport-view-", "latheport-frame-", "latheport-update-", "latheport-sound-"):
        work = Path(tempfile.mkdtemp(prefix=prefix))
        (work / "part").write_bytes(b"x")
    # the program (unzipped), and an update: its download, the unpacked version, the old copy (the launcher's)
    r.app.mkdir()
    for name, data in (("Latheport.exe", b"MZ app" * 1000), ("latheport-cli.exe", b"MZ cli")):
        (r.app / name).write_bytes(data)
    for folder in ("_internal", "licenses"):
        (r.app / folder).mkdir()
        (r.app / folder / "x.dll").write_bytes(b"\0" * 5000)
    (r.app / "LICENSE.txt").write_text("MIT", encoding="utf-8")
    (r.app / selfupdate.READY).write_text("1.5.3", encoding="utf-8")  # it came by an update
    assert selfupdate.why_not(r.app) is None  # writes its probe files and takes them out
    (r.app.parent / "Latheport.update-9.9.9.zip.part").write_bytes(b"PK")
    staged = r.app.parent / "Latheport.update-9.9.9"
    staged.mkdir()
    (staged / selfupdate.READY).write_text("9.9.9", encoding="utf-8")
    old = r.app.parent / "Latheport.old"
    old.mkdir()
    (old / selfupdate.ASIDE).write_text("", encoding="utf-8")
    (old / "Latheport.exe").write_bytes(b"MZ old")
    # Windows' Installed apps entry
    uninstall.write_entry(r.app, "1.5.2")
    assert winreg  # (imported for the planted keys above)
    return {"recordings": recordings, "video": video}


def left_on_purpose(made: dict[str, Path], r: Roots) -> set[str]:
    """What the uninstaller leaves by design: the recording and its folder (Videos\\Latheport, the user's), and the
    video the test played (the user's file)."""
    base = r.appdata.parents[1]
    rec = made["recordings"]
    return {f"dir:{rec.parent.relative_to(base).as_posix()}", f"dir:{rec.relative_to(base).as_posix()}",
            *(f"file:{p.relative_to(base).as_posix()}" for p in rec.iterdir()),
            f"file:{made['video'].relative_to(base).as_posix()}"}


def _covered(item: str, traces: list[footprint.Trace], r: Roots) -> bool:
    """Whether a snapshot item is one of the traces or inside one."""
    base = r.appdata.parents[1]
    kind, _, rest = item.partition(":")
    for t in traces:
        if kind == "reg" and t.kind in ("key", "value"):
            key, _, value = rest.partition("|")
            if t.kind == "value":
                if key.lower() == t.where.lower() and value.split("=", 1)[0] == t.name:
                    return True
            elif key.lower() == t.where.lower() or key.lower().startswith(t.where.lower() + "\\"):
                return True
        elif kind in ("dir", "file") and t.kind in ("file", "folder"):
            where = Path(t.where).relative_to(base).as_posix()
            if rest == where or rest.startswith(where + "/"):
                return True
    return False


def _ancestors_of(items: set[str], pool: set[str]) -> set[str]:
    """The keys and folders in pool that hold any of items."""
    out = set()
    for p in pool:
        kind, _, rest = p.partition(":")
        if kind not in ("dir", "reg") or "|" in rest:
            continue
        sep = "/" if kind == "dir" else "\\"
        for i in items:
            ik, _, irest = i.partition(":")
            if (ik == "reg") == (kind == "reg") and irest.split("|", 1)[0].startswith(rest + sep):
                out.add(p)
                break
    return out


def gate(box: Sandbox, r: Roots, keep: frozenset[str] = frozenset()) -> list[str]:
    """The whole round: problems found, in words ([] when the uninstall is exact)."""
    if DROP:
        import latheport.footprint as fp
        fp.ENTRIES[:] = [e for e in fp.ENTRIES if e.key != DROP]
    plant_others(r)
    before = snapshot(box, r)
    made = use_every_feature(r)
    used = snapshot(box, r)
    p = uninstall.plan(r, uninstall.Choices(keep))
    out = uninstall.run(p, program_now=True)
    after = snapshot(box, r)
    problems = [f"couldn't remove {t.label}: {why}" for t, why in out.failed]
    kept_items = {i for i in used - before if _covered(i, p.kept, r)}
    expected = before | left_on_purpose(made, r) | kept_items | _ancestors_of(kept_items, used)
    problems += [f"left behind: {i}" for i in sorted(after - expected)]
    problems += [f"gone, but wasn't to go: {i}" for i in sorted(expected - after)]
    gone = used - after
    problems += [f"removed but not in the plan (the dry run): {i}" for i in sorted(gone)
                 if not _covered(i, p.remove, r)]
    problems += [f"in the plan but not removed: {t.label}" for t in p.remove
                 if t.how not in ("empty", "shared") and footprint.still_there(t)]
    assert len(used - before) > 150, "the features wrote what they should"  # a check that could pass on nothing
    return problems


# ---------------------------------------------------------------- the gate and its control

def test_uninstall_leaves_nothing_but_what_is_left_on_purpose(box, roots):
    assert gate(box, roots) == []
    # values in keys Windows owns: only ours went; the key and the other program's value stay
    assert footprint.values(footprint.RUN) == {"OtherApp": r"C:\Other\other.exe"}
    assert footprint.values(footprint.REGAPPS) == {"OtherPlayer": r"Software\Other\Capabilities"}
    assert footprint.values(rf"{footprint.CLASSES}\.mp4\OpenWithProgids") == {"VLC.mp4": "x"}
    # a folder named like an update's old copy, without the launcher's marker, is the user's: never deleted
    assert (roots.app.parent / "Latheport.failed" / "my photos.txt").read_text(encoding="utf-8") == "keep"
    assert (roots.temp / "latheport-test-models" / "model.onnx").is_file()
    assert not roots.app.exists() and not (roots.app.parent / "Latheport.old").exists()


@pytest.mark.parametrize("keep", [{SETTINGS}, {ENGINES}, {COLOURS}, {SETTINGS, ENGINES, COLOURS}],
                         ids=["settings", "engines", "colours", "all-three"])
def test_each_keep_choice_keeps_exactly_its_own(box, roots, keep):
    assert gate(box, roots, frozenset(keep)) == []
    kept = {t.entry for t in footprint.found(roots)}
    want = {SETTINGS: {"settings", "presets", "appdata-folder", "software"}, ENGINES: {"engines", "models",
            "winget-record", "local-folder"}, COLOURS: {"colours", "appdata-folder"}}
    assert kept == set().union(*(want[k] for k in keep))


def test_control_an_entry_left_off_the_list_fails_the_gate(box, roots, monkeypatch):
    """Start with Windows taken off the list: its Run value stays behind, and the gate says so."""
    monkeypatch.setattr(footprint, "ENTRIES", [e for e in footprint.ENTRIES if e.key != "start-with-windows"])
    problems = gate(box, roots)
    assert problems == [rf"left behind: reg:{footprint.RUN}|Latheport={_run_command()}"]


def _run_command() -> str:
    from latheport import startup
    return repr(startup.command())


def test_dry_run_lists_exactly_what_the_real_run_removes(box, roots, capsys, monkeypatch):
    from latheport import cli
    plant_others(roots)
    use_every_feature(roots)
    monkeypatch.setattr(Roots, "here", classmethod(lambda cls: roots))
    before = snapshot(box, roots)
    assert cli.main(["uninstall", "--dry-run", "--keep-colours"]) == 0
    listed = capsys.readouterr().out
    assert snapshot(box, roots) == before  # a dry run changes nothing
    p = uninstall.plan(roots, uninstall.Choices(frozenset({COLOURS})))
    for t in p.remove:
        assert t.label in listed
    started = []
    monkeypatch.setattr(uninstall, "start_helper", lambda app, pids: started.append(app) or object())
    assert cli.main(["uninstall", "--yes", "--keep-colours"]) == 0
    out = capsys.readouterr().out
    assert "Everything was removed." in out and started == [roots.app]
    gone = before - snapshot(box, roots)
    # each line of the dry run went (its folder or key, or the value), and nothing that wasn't listed
    lines = [ln.strip() for ln in listed.splitlines() if ln.startswith("  ")]
    for i in gone:
        assert any(_covered(i, [t], roots) and t.label in listed for t in p.remove), i
    removed_now = [t for t in p.remove if t.how not in ("empty", "shared", "app")]
    assert all(not footprint.still_there(t) for t in removed_now)
    assert sum(1 for ln in lines if "HKCU" in ln or ":" in ln) >= len(p.remove)
    # without --yes and no terminal to ask in, nothing is removed
    assert cli.main(["uninstall"]) in (0, 2)


def test_a_dry_run_says_sizes_and_what_is_kept_and_left(box, roots, capsys, monkeypatch):
    plant_others(roots)
    use_every_feature(roots)
    monkeypatch.setattr(Roots, "here", classmethod(lambda cls: roots))
    assert uninstall.main(["--dry-run", "--keep-engines"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Latheport ") and " will be removed:" in out
    assert "Kept, as you chose:" in out and "onnxruntime-1.20.1-win_amd64" in out.split("Kept, as you chose:")[1]
    assert "winget uninstall --id Gyan.FFmpeg" in out  # offered, not done
    assert "Left alone:" in out and "Videos\\Latheport" in out


def test_the_sandbox_refuses_when_a_write_would_reach_the_real_keys(monkeypatch):
    """Its proof must be able to fail: with the override switched off (a no-op), the canary reaches the real hive,
    and the sandbox refuses (and takes the canary out again)."""
    import tests.regsandbox as rs
    monkeypatch.setattr(rs, "_override", lambda handle: None)
    sb = rs.Sandbox()
    with pytest.raises(SandboxError, match="didn't catch a write"):
        sb.__enter__()
    assert sb.real_changes() == []


def test_control_a_real_write_shows_in_the_before_and_after_compare():
    """The real keys' compare must be able to see a change: one value with a scratch name written into a watched
    real key that exists (no override here), seen by the compare, and taken out at once."""
    import winreg
    sb = Sandbox()
    sb.before = sb.real_dump()
    watched = next(k for k in sb.watched if footprint.key_exists(k))  # the real HKCU: no override here
    name = f"m21-control-{uuid.uuid4().hex[:8]}"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, watched, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, "control")
        seen = sb.real_changes()
    finally:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, watched, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    assert seen == [rf"{sb.sid}\{watched}"]
    assert sb.real_changes() == []


# ---------------------------------------------------------------- pieces

def test_only_our_value_goes_from_a_key_windows_owns(box, roots):
    from latheport import startup
    _set(footprint.RUN, "OtherApp", "other.exe")
    startup.enable()
    _set(footprint.REGAPPS, "OtherPlayer", "x")
    defaults.install()
    out = uninstall.run(uninstall.plan(roots))
    assert out.ok
    assert footprint.values(footprint.RUN) == {"OtherApp": "other.exe"}
    assert footprint.values(footprint.REGAPPS) == {"OtherPlayer": "x"}


def test_our_own_folders_go_only_once_empty(box, roots):
    """A file of the user's in %APPDATA%\\Latheport keeps the folder (and is said), the rest goes."""
    from latheport import options
    options.save_preset("Mine", {"quality": 70})
    (roots.appdata / "Latheport" / "notes.txt").write_text("mine", encoding="utf-8")
    out = uninstall.run(uninstall.plan(roots))
    assert not (roots.appdata / "Latheport" / "presets.json").exists()
    assert (roots.appdata / "Latheport" / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert [(t.where, why) for t, why in out.failed] == [
        (str(roots.appdata / "Latheport"), "holds things Latheport didn't make, so it stays: notes.txt")]


def test_the_program_folder_keeps_the_users_files(box, roots):
    roots.app.mkdir()
    for name in footprint.RELEASE[:2]:
        (roots.app / name).write_bytes(b"MZ")
    (roots.app / "my settings.ini").write_text("x", encoding="utf-8")
    out = uninstall.run(uninstall.plan(roots), program_now=True)
    assert sorted(p.name for p in roots.app.iterdir()) == ["my settings.ini"]
    assert len(out.failed) == 1 and "my settings.ini" in out.failed[0][1]


def test_a_failure_says_why(box, roots, monkeypatch):
    options_file = roots.appdata / "Latheport" / "presets.json"
    from latheport import options
    options.save_preset("Mine", {"quality": 70})
    real = footprint.remove

    def locked(t):
        if t.where == str(options_file):
            raise PermissionError(13, "Access is denied")
        real(t)
    monkeypatch.setattr(footprint, "remove", locked)
    out = uninstall.run(uninstall.plan(roots))
    whys = {t.where: why for t, why in out.failed}
    assert whys[str(options_file)] == "in use or not allowed (a program still has it open)"


def test_winget_programs_are_offered_off_by_default_and_removed_only_when_ticked(box, roots):
    from latheport import engines
    engines.remember_winget("Gyan.FFmpeg", str(roots.local / "Latheport" / "winget.json"))
    p = uninstall.plan(roots)
    assert p.winget == [("Gyan.FFmpeg", "FFmpeg")] and p.choices.winget == ()
    asked = []
    out = uninstall.run(p, winget=lambda wid: asked.append(wid) or (0, ""))
    assert asked == [] and out.winget == []
    p = uninstall.plan(roots, uninstall.Choices(winget=("Gyan.FFmpeg",)))
    out = uninstall.run(p, winget=lambda wid: asked.append(wid) or (0, ""))
    assert asked == ["Gyan.FFmpeg"] and out.winget == [("Gyan.FFmpeg", "removed")]


def test_a_libreoffice_latheport_installed_before_2_0_is_still_offered(box, roots):
    """2.0 no longer uses LibreOffice (16n), but one an older Latheport installed through winget is still offered,
    off by default, so nobody is left with 350 MB they didn't choose."""
    from latheport import engines
    assert "libreoffice" not in engines.ENGINES
    record = str(roots.local / "Latheport" / "winget.json")
    engines.remember_winget("TheDocumentFoundation.LibreOffice", record)
    engines.remember_winget("Someone.Else", record)  # the control: an id Latheport never installed is not offered
    p = uninstall.plan(roots)
    assert p.winget == [("TheDocumentFoundation.LibreOffice", "LibreOffice")] and p.choices.winget == ()
    asked = []
    out = uninstall.run(uninstall.plan(roots, uninstall.Choices(winget=("TheDocumentFoundation.LibreOffice",))),
                        winget=lambda wid: asked.append(wid) or (0, ""))
    assert asked == ["TheDocumentFoundation.LibreOffice"]
    assert out.winget == [("TheDocumentFoundation.LibreOffice", "removed")]


def test_the_installed_apps_entry(box, roots):
    roots.app.mkdir()
    uninstall.write_entry(roots.app, "1.5.2", size=230 * 1024 * 1024)
    v = footprint.values(rf"{footprint.UNINSTALL}\Latheport")
    assert v["DisplayName"] == "Latheport" and v["Publisher"] == "Crisp Tech" and v["DisplayVersion"] == "1.5.2"
    assert v["EstimatedSize"] == 230 * 1024 and v["NoModify"] == 1 and v["NoRepair"] == 1
    assert v["UninstallString"] == f'"{roots.app / "Latheport.exe"}" --uninstall'
    assert v["QuietUninstallString"] == f'"{roots.app / "latheport-cli.exe"}" uninstall --yes'
    assert v["InstallLocation"] == str(roots.app) and v["DisplayIcon"] == f'"{roots.app / "Latheport.exe"}",0'
    assert not uninstall.entry_outdated(roots.app, "1.5.2")
    assert uninstall.entry_outdated(roots.app, "2.0.0")  # a new version refreshes it
    assert uninstall.entry_outdated(roots.app.parent / "Moved", "1.5.2")  # so does a moved folder


def test_the_installed_apps_entry_is_never_written_from_source(box):
    assert not getattr(sys, "frozen", False)
    assert uninstall.refresh_entry() is False
    assert not footprint.key_exists(rf"{footprint.UNINSTALL}\Latheport")


def test_the_built_app_writes_and_refreshes_its_entry(box, roots, monkeypatch):
    from latheport import selfupdate
    roots.app.mkdir()
    (roots.app / "Latheport.exe").write_bytes(b"MZ" * 100)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(selfupdate, "app_dir", lambda: roots.app)
    assert uninstall.refresh_entry() is True
    assert uninstall.refresh_entry() is False  # up to date: not written again
    monkeypatch.setattr(uninstall, "__version__", "9.0.0")
    assert uninstall.refresh_entry() is True
    assert footprint.values(rf"{footprint.UNINSTALL}\Latheport")["DisplayVersion"] == "9.0.0"


def test_the_cli_and_help(capsys):
    from latheport import cli
    with pytest.raises(SystemExit):
        cli.main(["uninstall", "--help"])
    out = capsys.readouterr().out
    for flag in ("--keep-settings", "--keep-engines", "--keep-colours", "--dry-run", "--yes"):
        assert flag in out
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "latheport uninstall --dry-run" in capsys.readouterr().out


# ---------------------------------------------------------------- the window

@pytest.fixture
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


def test_the_window_lists_keeps_and_says_everything_was_removed(app, box, roots):
    from latheport.uninstall_window import UninstallDialog
    use_every_feature(roots)
    prepared = []
    finished = []
    d = UninstallDialog(None, roots, prepare=lambda: prepared.append(1) or [], done=finished.append,
                        program_now=True)
    texts = [w.text() for w in d.findChildren(type(d.title))]
    assert "Smart tools" in texts and "Right-click menu" in texts and "In all" in texts
    assert d.keeps[ENGINES].text().startswith("Keep downloaded engines and smart tools (")
    assert d.winget_boxes["Gyan.FFmpeg"].text() == "Uninstall FFmpeg too"
    assert not d.winget_boxes["Gyan.FFmpeg"].isChecked()  # off by default
    d.keeps[COLOURS].setChecked(True)
    assert any(t.entry == "colours" for t in d.current.kept)
    d.go.click()
    assert prepared == [1]
    titles = [w.text() for w in d.findChildren(type(d.title))]
    assert "Everything was removed" in titles
    assert {t.entry for t in footprint.found(roots)} == {"colours", "appdata-folder"}
    d.accept()
    assert len(finished) == 1 and finished[0].ok


def test_the_window_says_what_it_could_not_close(app, box, roots, monkeypatch):
    from latheport import gui
    from latheport.uninstall_window import UninstallDialog
    startup_value = []
    from latheport import startup
    startup.enable()
    shown = []
    monkeypatch.setattr(gui.Message, "exec", lambda self: shown.append(self.main.text()) or 0)
    d = UninstallDialog(None, roots, prepare=lambda: ["the conversion that's running"], program_now=True)
    d.go.click()
    assert shown == ["Close the conversion that's running first."]
    assert startup.enabled() and d.outcome is None and not startup_value


def test_the_window_closes_a_player_and_its_own_windows_first(app, box, roots, monkeypatch, tmp_path):
    """prepare_uninstall: the player is asked to close (over its channel), the main window's timers stop, its icon
    and windows go; a running conversion stops it."""
    from PySide6 import QtCore

    from latheport import gui, instance
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    asked = []
    answers = iter(["ok", "ok", None])
    monkeypatch.setattr(instance, "ask", lambda cmd, server=None, wait_ms=0: asked.append(cmd) or next(answers))
    win = gui.Window()
    win.update_timer.start()
    lock = QtCore.QLockFile(str(tmp_path / "Latheport-test.lock"))  # the one-window lock run() holds
    assert lock.tryLock(0)
    win.instance_lock = lock
    other = gui.Message(win, "x", "x")
    other.show()
    assert win.prepare_uninstall() == []
    assert asked == ["close", "close", "close"] and not other.isVisible() and not win.update_timer.isActive()
    assert not win.isVisible() and not win.tray.visible
    assert not (tmp_path / "Latheport-test.lock").exists()  # given back, so its file can go
    app.setQuitOnLastWindowClosed(True)
    win.close()


# ---------------------------------------------------------------- the launcher's last step

def _cargo_build() -> Path | None:
    cargo = shutil.which("cargo")
    if cargo is None:
        return None
    r = subprocess.run([cargo, "build", "--release", "--examples", "--bins"], cwd=LAUNCHER, capture_output=True,
                       timeout=600, check=False)
    return LAUNCHER / "target" / "release" if r.returncode == 0 else None


@pytest.fixture(scope="module")
def built():
    out = _cargo_build()
    if out is None:
        pytest.skip("needs Rust's cargo to build the launcher")
    return out


def _program(tmp_path: Path, built: Path) -> Path:
    app = tmp_path / "Apps" / "Latheport"
    (app / "_internal").mkdir(parents=True)
    (app / "licenses").mkdir()
    shutil.copy2(built / "examples" / "fake_app.exe", app / "Latheport.exe")
    shutil.copy2(built / "latheport-cli.exe", app / "latheport-cli.exe")
    (app / "_internal" / "python313.dll").write_bytes(b"\0" * 1000)
    (app / "licenses" / "LICENSE.txt").write_text("x", encoding="utf-8")
    return app


def _still_running() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])


def test_the_launcher_removes_the_program_folder_after_latheport_closes(built, tmp_path):
    app = _program(tmp_path, built)
    work = tmp_path / "helper"
    work.mkdir()
    shutil.copy2(app / "latheport-cli.exe", work / "latheport-uninstall.exe")
    latheport = _still_running()
    began = time.monotonic()
    r = subprocess.run([str(work / "latheport-uninstall.exe"), "--finish-uninstall", str(latheport.pid), str(app),
                        str(work / "uninstall.log"), "quiet"], cwd=app, timeout=120, check=False)
    log = (work / "uninstall.log").read_text(encoding="utf-8")
    assert r.returncode == 0, log
    assert time.monotonic() - began > 1.0 and latheport.poll() is not None  # it waited for Latheport to close
    assert not app.exists() and app.parent.is_dir(), log  # the folder went, its parent stays
    assert "everything was removed" in log


def test_the_launcher_leaves_the_users_files_and_says_so(built, tmp_path):
    app = _program(tmp_path, built)
    (app / "my notes.txt").write_text("keep", encoding="utf-8")
    work = tmp_path / "helper"
    work.mkdir()
    shutil.copy2(app / "latheport-cli.exe", work / "latheport-uninstall.exe")
    r = subprocess.run([str(work / "latheport-uninstall.exe"), "--finish-uninstall", "0", str(app),
                        str(work / "uninstall.log"), "quiet"], timeout=120, check=False)
    log = (work / "uninstall.log").read_text(encoding="utf-8")
    assert r.returncode == 1
    assert sorted(p.name for p in app.iterdir()) == ["my notes.txt"]
    assert "left: my notes.txt (not Latheport's)" in log


def test_the_launcher_does_nothing_in_a_folder_that_isnt_latheports(built, tmp_path):
    folder = tmp_path / "Documents"
    folder.mkdir()
    (folder / "licenses").mkdir()
    (folder / "licenses" / "mine.txt").write_text("keep", encoding="utf-8")
    log = tmp_path / "uninstall.log"
    r = subprocess.run([str(built / "latheport-cli.exe"), "--finish-uninstall", "0", str(folder), str(log), "quiet"],
                       timeout=60, check=False)
    assert r.returncode == 1 and (folder / "licenses" / "mine.txt").is_file()
    assert "nothing done" in log.read_text(encoding="utf-8")


def test_start_helper_hands_over_to_a_copy_outside_the_folder(built, tmp_path, monkeypatch):
    """uninstall.start_helper: a copy of latheport-cli.exe in a latheport-uninstall-<8> folder (in this test's own
    temp folder), which removes the program's folder once this process... here a stand-in, has closed, then its own
    folder."""
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    app = _program(tmp_path, built)
    latheport = _still_running()
    proc = uninstall.start_helper(app, [latheport.pid])
    assert proc is not None and proc.wait(timeout=120) == 0
    assert latheport.wait(timeout=10) == 0  # it waited for it
    assert not app.exists()
    helper = [p for p in temp.iterdir() if p.name.startswith("latheport-uninstall-")]
    deadline = time.monotonic() + 15
    while helper and helper[0].exists() and time.monotonic() < deadline:  # its own folder goes after it ends
        time.sleep(0.2)
    assert len(helper) == 1 and not helper[0].exists()


def test_the_program_folder_goes_with_all_the_release_put_in_it():
    """packaging/release.py's folder, the uninstaller's list and the launcher's list are one: a file missing from a
    list kept the whole folder, as if it were the user's."""
    import re

    from latheport import selfupdate
    root = Path(__file__).resolve().parents[1]
    rust = (root / "packaging" / "launcher" / "src" / "uninstall.rs").read_text(encoding="utf-8")
    listed = re.findall(r'"([^"]+)"', re.search(r"const RELEASE: \[&str; \d+\] =(.*?);", rust, re.DOTALL)[1])
    assert tuple(listed) == footprint.RELEASE
    made = re.findall(r'\bapp / "([^"]+)"', (root / "packaging" / "release.py").read_text(encoding="utf-8"))
    assert {"_internal", "licenses", "LICENSE.txt", "latheport-cli.exe"} <= set(made) <= set(footprint.RELEASE)
    assert selfupdate.READY in footprint.RELEASE and selfupdate.ASIDE in footprint.RELEASE


def test_what_counts_as_a_change_of_the_real_keys():
    run, other = r"S-1\Run", ("OneDrive", 1, "'C:/OneDrive.exe'")
    assert differences({run: []}, {run: [other]}) == [] and differences({}, {run: [other]}) == []  # another program's
    assert differences({run: [other]}, {run: []}) == [run] and differences({run: [other]}, {}) == [run]  # theirs, gone
    assert differences({run: [other]}, {run: [("OneDrive", 1, "'x'")]}) == [run]  # theirs, changed
    assert differences({run: []}, {run: [("Latheport", 1, "'x'")]}) == [run]
    assert differences({run: []}, {run: [("a", 1, "'C:/Latheport.exe'")]}) == [run]
    assert differences({}, {r"S-1\Latheport": []}) == [r"S-1\Latheport"]
