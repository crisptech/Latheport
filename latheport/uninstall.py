"""Uninstall Latheport: everything on footprint.ENTRIES that is on this computer goes, except what the Keep choices
keep, then every item is looked for again and what couldn't go is said, with why.

Order: Latheport's other processes close first (the player, then the main window and its notification-area icon),
Default apps are handed back (defaults.remove()), then each trace in the list's order, parents that must be empty
last. The program's own folder can't be removed while Latheport runs from it: a copy of latheport-cli.exe in %TEMP%
(`--finish-uninstall`, packaging/launcher/src/uninstall.rs) waits for Latheport to close, removes what the release put
there and the folder once it is empty, then its own folder.

The Installed apps entry (Settings > Apps > Installed apps) is written here too: only by the built app, running from
its own folder (refresh_entry), per user (HKEY_CURRENT_USER), no administrator rights."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, footprint
from .footprint import COLOURS, ENGINES, SETTINGS, Entry, Roots, Trace

PUBLISHER = "Crisp Tech"
HOME_PAGE = "https://github.com/crisptech/Latheport"
HELPER = "latheport-uninstall.exe"


@dataclass(frozen=True)
class Choices:
    keep: frozenset[str] = frozenset()  # SETTINGS, ENGINES, COLOURS
    winget: tuple[str, ...] = ()  # winget ids to uninstall too (ticked; none by default)


@dataclass
class Plan:
    roots: Roots
    choices: Choices
    remove: list[Trace]  # in the order they go
    kept: list[Trace]  # found, and kept by a Keep choice
    winget: list[tuple[str, str]]  # (id, name) offered with a tick box
    left: list[Entry] = field(default_factory=lambda: [e for e in footprint.ENTRIES if e.left])

    @property
    def size(self) -> int:
        return sum(t.size for t in self.remove if t.how not in ("empty", "shared"))

    def kept_size(self, keep: str) -> int:
        """How much a Keep choice keeps (or, unticked, frees): its traces' size, whether kept now or not."""
        return sum(t.size for t in [*self.remove, *self.kept]
                   if footprint.BY_KEY[t.entry].keep == keep and t.how not in ("empty", "shared"))


@dataclass
class Outcome:
    removed: list[Trace]
    failed: list[tuple[Trace, str]]  # what is still there, and why
    program: Trace | None = None  # the program's folder, removed once Latheport has closed
    winget: list[tuple[str, str]] = field(default_factory=list)  # (id, what winget said) for each tried

    @property
    def ok(self) -> bool:
        return not self.failed


def entries(choices: Choices) -> list[Entry]:
    return [e for e in footprint.ENTRIES if not e.left and e.here]


def _order(traces: list[Trace]) -> list[Trace]:
    """The list's order, then what must be empty to go (deepest first), then the program's folder."""
    def late(t: Trace) -> bool:
        return t.how in ("empty", "shared") or footprint.BY_KEY[t.entry].late
    first = [t for t in traces if not late(t) and t.how != "app"]
    last = sorted((t for t in traces if late(t)), key=lambda t: t.where.count("\\") + t.where.count("/"),
                  reverse=True)
    return first + last + [t for t in traces if t.how == "app"]


def plan(roots: Roots | None = None, choices: Choices | None = None) -> Plan:
    roots = roots or Roots.here()
    choices = choices or Choices()
    traces = footprint.found(roots, entries(choices))
    keep = [t for t in traces if footprint.BY_KEY[t.entry].keep in choices.keep]
    go = [t for t in traces if t not in keep]
    return Plan(roots, choices, _order(go), keep, footprint.winget_programs(roots))


def _why(exc: OSError) -> str:
    if isinstance(exc, PermissionError) or getattr(exc, "winerror", 0) in (5, 32, 33):
        return "in use or not allowed (a program still has it open)"
    return exc.strerror or str(exc)


def run(p: Plan, program_now: bool = False,
        winget: Callable[[str], tuple[int, str]] | None = None) -> Outcome:
    """Removes what the plan lists, then checks. program_now: remove the program's folder here as well (a run from
    a scratch copy, the tests); otherwise it is left for the launcher's helper (start_helper)."""
    errors: dict[Trace, str] = {}
    if any(t.entry == "default-apps" for t in p.remove) and sys.platform == "win32":
        from . import defaults
        try:
            defaults.remove()  # Default apps handed back the way Settings' button does it
        except OSError as exc:
            errors.update({t: _why(exc) for t in p.remove if t.entry == "default-apps"})
    for t in p.remove:
        if t.how == "app" and not program_now:
            continue
        try:
            footprint.remove(t)
        except OSError as exc:
            errors[t] = _why(exc)
    tried = []
    for wid in p.choices.winget:
        code, said = (winget or _winget_uninstall)(wid)
        tried.append((wid, "removed" if code == 0 else said or f"winget ended with {code}"))
    out = check(p, errors, program_now)
    out.winget = tried
    return out


def check(p: Plan, errors: dict[Trace, str] | None = None, program_now: bool = True) -> Outcome:
    """Every item of the plan looked for again; what is still there, with why. Anything of Latheport's that came back
    meanwhile (another Latheport still running) is said too."""
    errors = errors or {}
    kept_names = {(os.path.normcase(os.path.dirname(t.where)) if t.kind in ("file", "folder") else
                   t.where.rsplit("\\", 1)[0].lower(), os.path.basename(t.where).lower() if t.kind != "value" else "")
                  for t in p.kept}
    removed, failed = [], []
    program = None
    for t in p.remove:
        if t.how == "app" and not program_now:
            program = t
            continue
        if not footprint.still_there(t):
            removed.append(t)
            continue
        if t.how == "shared":
            continue  # another program's key, or one it uses too: it stays while anything is in it
        if t.how == "empty":
            parent = os.path.normcase(t.where) if t.kind == "folder" else t.where.lower()
            others = [n for n in footprint.contents(t) if (parent, n.lower()) not in kept_names]
            if not others:
                continue  # it holds only what was kept
            failed.append((t, "holds things Latheport didn't make, so it stays: " + ", ".join(others[:5])
                           + (f" and {len(others) - 5} more" if len(others) > 5 else "")))
        elif t.how == "app":
            left = footprint.contents(t)
            failed.append((t, errors.get(t) or "holds files of yours, so it stays: " + ", ".join(left[:5])))
        else:
            failed.append((t, errors.get(t) or "still there (a program may have it open)"))
    gone = {(t.kind, t.where.lower(), t.name) for t in p.remove}
    again = [t for t in footprint.found(p.roots, entries(p.choices))
             if (t.kind, t.where.lower(), t.name) not in gone and t not in p.kept
             and footprint.BY_KEY[t.entry].keep not in p.choices.keep and t.how not in ("empty", "shared")]
    failed += [(t, "came back: is another Latheport still open?") for t in again]
    return Outcome(removed, failed, program)


def _winget_uninstall(winget_id: str) -> tuple[int, str]:
    from . import engines
    exe = engines.which("winget")
    if not exe:
        return 1, "winget isn't available"
    try:
        r = subprocess.run([exe, "uninstall", "--exact", "--id", winget_id, "--silent", "--disable-interactivity"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                           check=False, creationflags=engines.NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    said = (r.stdout or r.stderr or "").strip().splitlines()
    return r.returncode, said[-1] if said else ""


# ---------------------------------------------------------------- Latheport's other processes

def close_others(window: bool = True, wait_s: float = 10.0) -> list[str]:
    """Closes an open player and (window) the main window with its notification-area icon, of this user. Returns
    what could not be closed, in words."""
    from . import instance
    left = []
    end = time.monotonic() + wait_s
    while instance.ask("close", server=instance.PLAYER_SERVER, wait_ms=300) is not None:  # a player answers until it is gone (one at a time)
        if time.monotonic() > end:
            left.append("the player")
            break
        time.sleep(0.2)
    if window and instance.forward([], "quit", server=instance.SERVER_NAME):
        from PySide6.QtCore import QLockFile
        lock = QLockFile(str(Path(tempfile.gettempdir()) / f"{instance.SERVER_NAME}.lock"))
        while not lock.tryLock(0):
            if time.monotonic() > end:
                left.append("the main window")
                break
            time.sleep(0.2)
        else:
            lock.unlock()
    return left


# ---------------------------------------------------------------- the program's folder, after Latheport closes

def start_helper(app: Path, pids: list[int]) -> subprocess.Popen | None:
    """A copy of latheport-cli.exe in %TEMP% (latheport-uninstall-<8>) that waits for these processes to end, then
    removes the program's folder (packaging/launcher/src/uninstall.rs). None when there is no launcher to copy."""
    launcher = app / footprint.RELEASE[1]
    if sys.platform != "win32" or not launcher.is_file():
        return None
    work = Path(tempfile.mkdtemp(prefix="latheport-uninstall-"))
    exe = work / HELPER
    shutil.copy2(launcher, exe)
    args = [str(exe), "--finish-uninstall", ",".join(str(p) for p in pids), str(app), str(work / "uninstall.log")]
    from .selfupdate import BREAKAWAY, NEW_GROUP, NO_WINDOW
    try:
        return subprocess.Popen(args, creationflags=NO_WINDOW | NEW_GROUP | BREAKAWAY, close_fds=True, cwd=work)
    except OSError:
        return subprocess.Popen(args, creationflags=NO_WINDOW | NEW_GROUP, close_fds=True, cwd=work)


# ---------------------------------------------------------------- Installed apps (Settings > Apps)

def entry_values(app: Path, version: str = __version__, size: int | None = None) -> dict[str, object]:
    exe = app / footprint.RELEASE[0]
    return {"DisplayName": "Latheport", "DisplayIcon": f'"{exe}",0', "DisplayVersion": version,
            "Publisher": PUBLISHER, "InstallLocation": str(app), "URLInfoAbout": HOME_PAGE,
            "UninstallString": f'"{exe}" --uninstall',
            "QuietUninstallString": f'"{app / footprint.RELEASE[1]}" uninstall --yes',
            "EstimatedSize": (footprint.size_of(app) if size is None else size) // 1024,
            "NoModify": 1, "NoRepair": 1}


def write_entry(app: Path, version: str = __version__, size: int | None = None) -> None:
    import winreg
    key = rf"{footprint.UNINSTALL}\{footprint.APP}"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
        for name, value in entry_values(app, version, size).items():
            kind = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
            winreg.SetValueEx(k, name, 0, kind, value)


def entry_outdated(app: Path, version: str = __version__) -> bool:
    have = footprint.values(rf"{footprint.UNINSTALL}\{footprint.APP}")
    return (have.get("DisplayVersion") != version or have.get("InstallLocation") != str(app)
            or have.get("UninstallString") != entry_values(app, version, 0)["UninstallString"])


def refresh_entry() -> bool:
    """The built app, running from its own folder: its Installed apps entry, written when it is missing or names
    another version or folder. Never from source (a run from source has no folder to remove). True when written."""
    from . import selfupdate
    app = selfupdate.app_dir()
    if app is None or sys.platform != "win32" or not entry_outdated(app, __version__):
        return False
    write_entry(app, __version__)
    return True


# ---------------------------------------------------------------- the command line

def describe(p: Plan) -> list[str]:
    """The plan in lines: what goes (each with its size), what is kept, what is left alone."""
    lines = [f"Latheport {__version__}: {len(p.remove)} items, {footprint.text_size(p.size)}, will be removed:"]
    for t in p.remove:
        extra = " (if empty)" if t.how in ("empty", "shared") else " (after Latheport closes)" if t.how == "app" else ""
        lines.append(f"  {t.label}  {footprint.text_size(t.size)}{extra}" if t.how not in ("empty", "shared") else
                     f"  {t.label}{extra}")
    if p.kept:
        lines.append("Kept, as you chose:")
        lines += [f"  {t.label}  {footprint.text_size(t.size)}" for t in p.kept if t.how not in ("empty", "shared")]
    if p.winget:
        lines.append("Installed through winget, left installed (other programs may use them):")
        lines += [f"  {name}: winget uninstall --id {wid}" for wid, name in p.winget]
    lines.append("Left alone: " + "; ".join(e.where for e in p.left if e.key not in ("winget",)) + ".")
    return lines


def main(argv: list[str]) -> int:
    import argparse
    if sys.platform != "win32":
        print("Uninstalling from Latheport is for Windows. Remove the program's folder and Latheport's data folder.",
              file=sys.stderr)
        return 2
    ap = argparse.ArgumentParser(
        prog="latheport uninstall",
        description="Remove Latheport from this computer: its settings, presets, colour history, downloaded engines "
                    "and smart tools, the right-click menu, Default apps, Start with Windows, the Start menu "
                    "shortcut, its Installed apps entry, what updates left, its temporary files and (the installed "
                    "app) its own folder. What you made with it stays. Latheport's other windows close first.")
    ap.add_argument("--keep-settings", action="store_true", help="keep your settings and presets")
    ap.add_argument("--keep-engines", action="store_true", help="keep downloaded engines and smart tools")
    ap.add_argument("--keep-colours", "--keep-colors", action="store_true", help="keep your colour history")
    ap.add_argument("--dry-run", action="store_true", help="list what would be removed, with sizes; remove nothing")
    ap.add_argument("-y", "--yes", action="store_true", help="don't ask first")
    a = ap.parse_args(argv)
    keep = frozenset(k for k, on in ((SETTINGS, a.keep_settings), (ENGINES, a.keep_engines),
                                     (COLOURS, a.keep_colours)) if on)
    choices = Choices(keep)
    p = plan(choices=choices)
    for line in describe(p):
        print(line)
    if a.dry_run:
        return 0
    if not p.remove:
        print("Nothing of Latheport's is on this computer.")
        return 0
    if not a.yes:
        try:
            interactive = sys.stdin is not None and sys.stdin.isatty()
        except (OSError, ValueError):
            interactive = False
        if not interactive:
            print("Run again with --yes to remove it.", file=sys.stderr)
            return 2
        print("Remove these? [y/N] ", end="", flush=True)
        try:
            if input().strip().lower() not in ("y", "yes"):
                return 1
        except EOFError:
            return 1
    stuck = close_others()
    if stuck:
        print(f"Couldn't close {' and '.join(stuck)}: close it and try again.", file=sys.stderr)
        return 1
    out = run(plan(p.roots, choices))
    return report(out)


def report(out: Outcome) -> int:
    if out.program is not None:
        pids = [os.getpid()] + ([os.getppid()] if getattr(sys, "frozen", False) else [])
        if start_helper(Path(out.program.where), pids) is None:
            out.failed.append((out.program, "latheport-cli.exe isn't there to remove it"))
        else:
            print(f"Latheport's folder ({out.program.where}) is removed once this command ends.")
    for wid, said in out.winget:
        print(f"winget {wid}: {said}")
    if out.ok:
        print("Everything was removed.")
        return 0
    print("Couldn't remove:", file=sys.stderr)
    for t, why in out.failed:
        print(f"  {t.label}: {why}", file=sys.stderr)
    return 1
