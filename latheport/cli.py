"""latheport command line.

  latheport photo.heic --to png          convert (output lands next to the input)
  latheport *.wav --to mp3 -o out        batch, into a folder
  latheport report.docx --list           what can this become?
  latheport stuff --to 7z                compress a file or folder
  latheport archive.rar --extract        unpack
  latheport clip.mov --to gif --plan     show the route and what it can't keep, convert nothing
  latheport *.jpg --to webp --preset "Smaller for email and web"
  latheport photo.png --to jpg --quality 80 --json
  latheport talk.mp4 --to mp4 --start 1:30 --end 5:00 --target-size 10
  latheport part1.mp4 part2.mp4 --to mp4 --join   join videos (or sound) into one, in order
  latheport view model.fbx               look at a 3D model, in a window
  latheport notes.md                     read and write a Markdown file, in the Markdown window
  latheport watch Downloads --to pdf     convert what lands in a folder (into Downloads/Converted)
  latheport presets                      list presets and settings
  latheport defaults [--remove]          offer Latheport as a default app in Windows (or stop)
  latheport uninstall [--dry-run]        remove Latheport and what it keeps on this computer
  latheport engines [--install KEY]      show / install conversion engines
"""

from __future__ import annotations

import argparse
import glob
import json
import signal
import subprocess
import sys
from pathlib import Path

from . import __version__, awake, cancel, engines, options, pipeline, registry
from .assurance import Report
from .detect import detect, normalize
from .errors import ConversionError, EngineMissingError
from .formats import CATEGORIES, DROPPED_IN, category, describe, suggest, viewable


def _expand(patterns: list[str]) -> list[Path]:
    """Windows shells don't expand wildcards, so do it here."""
    paths: list[Path] = []
    for p in patterns:
        hits = glob.glob(p) if any(c in p for c in "*?[") else [p]
        paths += [Path(h) for h in hits]
    return paths


def _ask_install(keys: list[str], assume_yes: bool, out=None) -> bool:
    out = out or sys.stdout
    for key in keys:
        eng = engines.ENGINES[key]
        if not assume_yes:
            required = f"{eng.name} is required. Re-run with -y to install it."
            if sys.stdin is None or not sys.stdin.isatty():  # the built exe can have no stdin at all
                print(required, file=sys.stderr)
                return False
            # the question goes to stderr, so --json output stays only JSON
            print(f"{eng.name} ({engines.size_text(key)}) is needed for this. Install it now? [y/N] ", end="", file=sys.stderr, flush=True)
            try:
                answer = input()
            except EOFError:  # NUL passes for a terminal on Windows, and has nothing to read
                print(f"\n{required}", file=sys.stderr)
                return False
            if answer.strip().lower() not in ("y", "yes"):
                return False
        print(f"Installing {eng.name}...", file=out)
        try:
            ok = engines.install(key, log=lambda line: print("  " + line, file=out))
        except ConversionError as exc:
            print(f"Couldn't install {eng.name}: {exc}", file=sys.stderr)
            return False
        if not ok:
            print(f"Couldn't install {eng.name}.", file=sys.stderr)
            return False
    return True


def cmd_engines(args) -> int:
    if args.install:
        key = args.install.lower()
        shown = [e.key for e in engines.ENGINES.values() if not e.hidden]
        if key not in shown:
            print(f"Unknown engine '{key}'. Choose from: {', '.join(shown)}", file=sys.stderr)
            return 2
        return 0 if _ask_install([key], True) else 1
    for eng, path in engines.status():
        state = path if path else f"not installed  (latheport engines --install {eng.key}, {engines.size_text(eng.key)})"
        print(f"  {eng.name:<12} {state}")
    import packport
    from bookport.djvu import _accel as books
    from pixport import _accel as pictures
    for name, compiled, without in (("packport", packport.accelerated(), "archives unpack more slowly"),
                                    ("bookport", books.accelerated(), "DjVu books take longer"),
                                    ("pixport", pictures.accelerated(), "RAW photos take longer, and no JPEG XL")):
        state = f"compiled decoders ({name}-native)" if compiled else f"Python decoders ({name}-native isn't installed: {without})"
        print(f"  {name:<12} {state}")
    return 0


def cmd_list(paths: list[Path], as_json: bool = False) -> int:
    for path in paths:
        fmt = detect(path)
        routes = registry.targets(fmt)
        if as_json:
            _emit({"source": str(path), "source_format": fmt, "kind": describe(fmt),
                   "suggested": suggest(fmt, routes), "extract": pipeline.can_extract(fmt),
                   "targets": [{"format": dst, "category": category(dst), "route": _arrow(fmt, route),
                                "needs": [engines.ENGINES[k].name for k in route.missing_engines]}
                               for dst, route in sorted(routes.items())]})
            continue
        print(f"{path.name}  [{describe(fmt)}]")
        if not routes:
            print("  (nothing)")
        if fmt in DROPPED_IN:
            print("  " + DROPPED_IN[fmt])
        common = suggest(fmt, routes)
        if common:
            print(f"  {'Most common':<13} {common}")
        by_cat: dict[str, list[str]] = {}
        for dst, route in routes.items():
            by_cat.setdefault(category(dst), []).append(dst + ("*" if route.missing_engines else ""))
        for cat in CATEGORIES:
            if cat in by_cat:
                print(f"  {cat:<13} {' '.join(sorted(by_cat[cat]))}")
        if any(r.missing_engines for r in routes.values()):
            print("  * needs an engine that will be installed on first use")
        if pipeline.can_extract(fmt):
            print("  Archive       --extract")
    return 0


def _emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False, default=str), flush=True)


def _arrow(fmt: str, route) -> str:
    return " → ".join([fmt.upper()] + [e.dst.upper() for e in route.edges])


def cmd_plan(paths: list[Path], target: str, settings: dict, as_json: bool) -> int:
    """Each file's route, what it can't keep and the settings it takes, converting nothing."""
    failures = 0
    for path in paths:
        try:
            p = pipeline.plan(path, target, settings)
        except (ConversionError, OSError) as exc:  # OSError: missing, locked or unreadable
            _fail(path, exc, "", as_json)
            failures += 1
            continue
        if as_json:
            _emit(p)
            continue
        tools = ", ".join(dict.fromkeys(st["tool"] for st in p["steps"]))
        print(f"{path.name}: {p['route']} via {tools}")
        for line in p["notes"]:
            print(f"  {line}")
        if p["takes"]:
            used = p["settings"]
            print("  Settings: " + ", ".join(f"{k}={used[k]}" if k in used else k for k in p["takes"]))
        if p["needs"]:
            print(f"  Needs {' and '.join(p['needs'])} (installed on first use)")
    return 1 if failures else 0


def cmd_convert(paths: list[Path], target: str | None, extract: bool, out: str | None, yes: bool,
                settings: dict | None = None, as_json: bool = False, join: bool = False) -> int:
    """Ctrl+C stops the conversion as Cancel does in the window: at its next safe point, cleaned up
    (and the files after it aren't started). A second Ctrl+C stops at once."""
    token = cancel.Token()

    def stop(_signum, _frame):
        if token.cancelled:
            raise KeyboardInterrupt
        print("Stopping... (Ctrl+C again to stop at once)", file=sys.stderr, flush=True)
        token.cancel()

    previous = signal.signal(signal.SIGINT, stop)
    try:
        with cancel.using(token), awake.hold("Converting files"):
            if join:
                return _join(paths, target, out, yes, settings, as_json)
            return _convert_files(paths, target, extract, out, yes, settings, as_json)
    except cancel.Cancelled:
        print("Stopped: what was being converted wasn't saved", file=sys.stderr)
        return 130
    finally:
        signal.signal(signal.SIGINT, previous)


def _join(paths: list[Path], target: str, out: str | None, yes: bool, settings: dict | None, as_json: bool) -> int:
    info = sys.stderr if as_json else sys.stdout
    for attempt in range(2):
        try:
            report = Report()
            result = pipeline.join(paths, target, out, report=report, options=settings)
        except EngineMissingError as exc:
            if attempt == 0 and _ask_install(exc.engines, yes, info):
                continue
            _fail(paths[0], exc, "", as_json)
            return 1
        except (ConversionError, OSError) as exc:
            _fail(paths[0], exc, "", as_json)
            return 1
        if as_json:
            _emit(report.to_dict())
        else:
            print(f"{len(paths)} files -> {result}")
            for note in report.lines()[1:]:
                print(f"  {note}")
        return 0
    return 1


def _convert_files(paths: list[Path], target: str | None, extract: bool, out: str | None, yes: bool,
                   settings: dict | None, as_json: bool) -> int:
    failures = 0
    info = sys.stderr if as_json else sys.stdout  # with --json, stdout holds only the reports
    for i, path in enumerate(paths, 1):
        prefix = f"[{i}/{len(paths)}] " if len(paths) > 1 and not as_json else ""
        for attempt in range(2):
            try:
                notes: list[str] = []
                report = None
                if extract:
                    result = pipeline.extract(path, out, notes=notes)
                else:
                    report = Report()
                    result = pipeline.convert(path, target, out, report=report, options=settings)
                    notes = report.lines()[1:]
                if as_json:
                    _emit(report.to_dict() if report else {"source": str(path), "output": str(result), "notes": notes})
                else:
                    print(f"{prefix}{path.name} -> {result}")
                    for note in notes:
                        print(f"{prefix}  {note}")
                break
            except cancel.Cancelled:
                raise
            except EngineMissingError as exc:
                if attempt == 0 and _ask_install(exc.engines, yes, info):
                    continue
                _fail(path, exc, prefix, as_json)
                failures += 1
                break
            except (ConversionError, OSError) as exc:
                _fail(path, exc, prefix, as_json)
                failures += 1
                break
    return 1 if failures else 0


def _fail(path: Path, exc: Exception, prefix: str, as_json: bool) -> None:
    if as_json:
        _emit({"source": str(path), "error": str(exc)})
    else:
        print(f"{prefix}{path.name}: {exc}", file=sys.stderr)


def _text_boxes(texts: list[str], places: list[str], meme: bool) -> list[dict]:
    """--text boxes: each where its --text-at says, else one at the bottom, or the first at the top
    and the rest at the bottom (as memes go)."""
    if len(places) > len(texts):
        raise ValueError("There's a --text-at for each --text, not more")
    default = ["bottom"] if len(texts) == 1 else ["top"] + ["bottom"] * (len(texts) - 1)
    return options.check_boxes([options.text_box(t, places[i] if i < len(places) else default[i], meme)
                                for i, t in enumerate(texts)])


def cmd_defaults(remove: bool) -> int:
    """Offers Latheport to Windows as a player for video and sound and the app for Markdown (Default apps, "Open
    with"), or takes that out.
    It never makes Latheport the default: the user picks that, in Open with or in Windows' Default apps."""
    from . import defaults
    if sys.platform != "win32":
        print("Default apps are a Windows setting", file=sys.stderr)
        return 2
    try:
        if remove:
            defaults.remove()
            left = defaults.leftovers()
            if left:
                print("Couldn't take out: " + ", ".join(left), file=sys.stderr)
                return 1
            print("Latheport is no longer offered in Default apps or Open with. "
                  "Files you had set to open with it go back to Windows' choice.")
            return 0
        exts = defaults.install()
    except OSError as exc:
        print(f"Couldn't change the registry: {exc}", file=sys.stderr)
        return 1
    missing = defaults.problems()
    if missing:
        print("Registered, but: " + "; ".join(missing), file=sys.stderr)
        return 1
    print(f"Latheport is offered for {len(exts)} kinds of files: {', '.join(exts)} (videos and music open in the "
          f"player, Markdown in the Markdown window).")
    print("Nothing was made the default. To pick Latheport for a kind of file, right-click one, choose Open with > "
          "Choose another app, pick Latheport and click Always; or use Settings > Apps > Default apps.")
    return 0


def cmd_presets() -> int:
    print("Presets (--preset NAME):")
    for name, values in options.all_presets().items():
        mine = "" if name in options.PRESETS else "  (yours)"
        print(f"  {name}{mine}: " + (", ".join(f"{k}={v}" for k, v in values.items()) or "Latheport's own settings"))
    print("\nSettings (each applies only where a conversion takes it; unset ones keep the defaults):")
    for st in options.SETTINGS.values():
        if st.boxes:
            print(f"  --text TEXT [--text-at top|middle|bottom] [--text-style plain|meme]: {st.help}. Default: {st.auto}")
            continue
        if st.form == "hides":
            print(f"  --hide HOW:LEFT,TOP,WIDTH,HEIGHT (again for more): {st.help}. Default: {st.auto}")
            continue
        print(f"  --{st.key.replace('_', '-'):<14} {st.kind:<34} {st.help}. Default: {st.auto}")
    return 0


def cmd_watch(folders: list[Path], target: str, settings: dict, as_json: bool) -> int:
    """Convert what lands in the folders until Ctrl+C."""
    from . import watch
    watches = [watch.Watch(f.resolve(), target, settings) for f in folders]
    info = sys.stderr if as_json else sys.stdout
    for w in watches:
        print(f"Watching {w.folder}: new files become {target.upper()} in {w.out}", file=info)
    print("Files already there are left alone. Ctrl+C stops.", file=info, flush=True)
    token = cancel.Token()

    def convert(path: Path, w) -> None:
        try:
            with cancel.using(token), awake.hold("Converting files"):
                report = Report()
                result = pipeline.convert(path, w.target, w.out, report=report, options=w.options)
        except cancel.Cancelled:
            return
        except Exception as exc:  # noqa: BLE001 - one odd file doesn't end a watch that runs for days
            _fail(path, exc, "", as_json)
            return
        if as_json:
            _emit(report.to_dict())
        else:
            print(f"{path.name} -> {result}", flush=True)
            for note in report.lines()[1:]:
                print(f"  {note}")

    previous = signal.signal(signal.SIGINT, lambda *_: token.cancel())
    try:
        watch.run(watches, convert, lambda: token.cancelled)
    finally:
        signal.signal(signal.SIGINT, previous)
    print("Stopped watching", file=info)
    return 0


def cmd_view(paths: list[Path]) -> int:
    """Open each model in the 3D viewer. The installed terminal tool has no window code of its
    own, so it hands the files to Latheport.exe next to it."""
    for path in paths:
        if not path.is_file() or not viewable(detect(path)):
            print(f"{path.name} isn't a 3D model or CAD part Latheport can show", file=sys.stderr)
            return 2
    files = [str(p.resolve()) for p in paths]
    if getattr(sys, "frozen", False):
        app = Path(sys.executable).with_name("Latheport.exe")
        if not app.is_file():
            print(f"Latheport.exe isn't next to {Path(sys.executable).name}, so there's no window to show "
                  "the model in", file=sys.stderr)
            return 1
        subprocess.Popen([str(app), "--view", *files])
        return 0
    from .instance import main as gui_main
    return gui_main(["--view", *files])


def cmd_markdown(path: Path) -> int:
    """A Markdown file in the Markdown window, through the one running Latheport (instance.py): an open Latheport
    takes it (a file already open there comes to the front), else this process becomes Latheport. The installed
    terminal tool hands it to Latheport.exe next to it, as a double-click does."""
    if getattr(sys, "frozen", False):
        app = Path(sys.executable).with_name("Latheport.exe")
        if not app.is_file():
            print(f"Latheport.exe isn't next to {Path(sys.executable).name}, so there's no window to show "
                  f"{path.name} in", file=sys.stderr)
            return 1
        subprocess.Popen([str(app), "--markdown", str(path.resolve())])
        return 0
    from .instance import MARKDOWN_MARKER
    from .instance import main as gui_main
    return gui_main([MARKDOWN_MARKER, str(path)])


def cmd_play(paths: list) -> int:
    """Play videos and songs in Latheport's player: files, folders (in Explorer's order), M3U or M3U8 playlists,
    radio stations' lists (PLS, ASX, XSPF), web addresses (http:// or https://, radio too) and discs (a DVD or Blu-ray
    folder, an .iso image, a drive), one after another. The installed terminal tool
    hands them to Latheport.exe next to it (which starts playing before it loads anything else); from source they
    play in this process."""
    from . import discs, playlist, quickplay
    paths = [playlist.item(p) for p in paths]  # an address stays as it is (a Path would lose its //)
    for path in paths:
        if not path.exists():
            print(f"Not found: {path}", file=sys.stderr)
            return 2
    if len(paths) == 1 and paths[0].is_file() and not quickplay.playable(str(paths[0])) \
            and not playlist.is_list(paths[0]) and not isinstance(paths[0], (playlist.Address, discs.Disc)):
        print(f"{paths[0].name} isn't a video or music file Latheport plays (it can convert it: --to FORMAT)",
              file=sys.stderr)
        return 2
    items, _ = playlist.expand(paths)
    if not items:
        print("There's no video or music file in " + ", ".join(p.name or str(p) for p in paths), file=sys.stderr)
        return 2
    # a disc (its folder, image or drive) as reelport opens it (discs.canonical)
    resolved = [str(p) if isinstance(p, playlist.Address) else discs.canonical(p) or str(Path(p).resolve())
                for p in paths]
    if getattr(sys, "frozen", False):
        app = Path(sys.executable).with_name("Latheport.exe")
        if not app.is_file():
            print(f"Latheport.exe isn't next to {Path(sys.executable).name}, so there's no player to start",
                  file=sys.stderr)
            return 1
        one = len(resolved) == 1 and (quickplay.playable(resolved[0]) or quickplay.is_url(resolved[0])
                                      or discs.is_disc(resolved[0]))
        subprocess.Popen([str(app), *resolved] if one else [str(app), "--play", *resolved])
        return 0
    from .player import main as play
    return play(paths=resolved)


def main(argv: list[str] | None = None) -> int:
    from . import _as_app
    _as_app()
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            # a pipe or file gets UTF-8 (what scripts reading --json expect); a console keeps its own
            piped = not stream.isatty()
            stream.reconfigure(**({"encoding": "utf-8"} if piped else {}), errors="replace")

    if argv and argv[0] == "engines":
        p = argparse.ArgumentParser(prog="latheport engines", description="Show or install conversion engines")
        shown = [e.key for e in engines.ENGINES.values() if not e.hidden]
        p.add_argument("--install", metavar="KEY", help=f"one of: {', '.join(shown)}")
        return cmd_engines(p.parse_args(argv[1:]))

    if argv and argv[0] == "presets":
        return cmd_presets()

    if argv and argv[0] == "uninstall":
        from .uninstall import main as uninstall_main
        return uninstall_main(argv[1:])

    if argv and argv[0] == "defaults":
        p = argparse.ArgumentParser(prog="latheport defaults", description="Offer Latheport to Windows as a player "
                                    "for video and sound files (42 kinds) and as the app for Markdown files (6 kinds, "
                                    "opened in the Markdown window): it appears in Open with and is registered "
                                    "with Default apps, for the current user. Nothing is made the default; you pick that in "
                                    "Windows. The right-click entries are separate.")
        p.add_argument("--remove", action="store_true", help="take Latheport out of Default apps and Open with "
                       "('latheport uninstall' does this too)")
        return cmd_defaults(p.parse_args(argv[1:]).remove)

    if argv and argv[0] == "watch":
        p = argparse.ArgumentParser(prog="latheport watch", description="Convert the files that land in folders, "
                                    "into a Converted folder inside each, until Ctrl+C")
        p.add_argument("folders", nargs="+", help="folders to watch")
        p.add_argument("--to", "-t", required=True, metavar="FORMAT", help="what new files become")
        p.add_argument("--json", action="store_true", help="one JSON report per file on stdout")
        p.add_argument("--preset", metavar="NAME", help="a named set of settings")
        for st in options.SETTINGS.values():
            if st.remember:
                p.add_argument(f"--{st.key.replace('_', '-')}", dest=st.key, metavar=st.metavar,
                               help=f"{st.help} (default: {st.auto})".replace("%", "%%"))
        a = p.parse_args(argv[1:])
        folders = [Path(f) for f in a.folders]
        missing = [str(f) for f in folders if not f.is_dir()]
        if missing:
            print(f"Not a folder: {', '.join(missing)}", file=sys.stderr)
            return 2
        try:
            settings = options.preset(a.preset) if a.preset else {}
            settings.update(options.clean({k: getattr(a, k, None) for k in options.SETTINGS}))
        except KeyError:
            print(f"No preset named '{a.preset}'. Run 'latheport presets' to see them.", file=sys.stderr)
            return 2
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return cmd_watch(folders, normalize(a.to), settings, a.json)

    if argv and argv[0] == "play":
        p = argparse.ArgumentParser(prog="latheport play", description="Play videos and music in Latheport's "
                                    "player, one after another (Space pauses, arrows seek, N and P go to the next "
                                    "and previous file, F is full screen, M mutes; right-click the picture for the "
                                    "rest)")
        p.add_argument("files", nargs="+", help="video or music files (MP4, MKV, WebM, AVI, MP3, FLAC, M4A, Ogg...), "
                       "folders (played in Explorer's order), M3U/M3U8 playlists, radio lists (PLS, ASX, XSPF), "
                       "web addresses (http://, https://, radio stations too) or DVDs and Blu-rays (a disc's folder, "
                       "an .iso image or a drive such as D:\\)")
        return cmd_play(p.parse_args(argv[1:]).files)

    if len(argv) == 1 and not argv[0].startswith("-") and Path(argv[0]).is_file():
        from .quickplay import playable
        if playable(argv[0]):  # `latheport film.mkv`: nothing to convert it to was asked, so it plays
            return cmd_play([Path(argv[0])])
        from .mdfile import is_markdown
        if is_markdown(argv[0]):  # `latheport notes.md` (and a double-click from source): the Markdown window
            return cmd_markdown(Path(argv[0]))

    if argv and argv[0] in ("colour", "color"):
        from .picker.command import main as colour_main
        return colour_main(argv[1:])

    if argv and argv[0] == "view":
        p = argparse.ArgumentParser(prog="latheport view", description="Show 3D models in a window")
        p.add_argument("files", nargs="+", help="3D models or CAD parts")
        paths = _expand(p.parse_args(argv[1:]).files)
        missing = [str(x) for x in paths if not x.exists()]
        if missing or not paths:
            print(f"Not found: {', '.join(missing) or ' '.join(argv[1:])}", file=sys.stderr)
            return 2
        return cmd_view(paths)

    p = argparse.ArgumentParser(prog="latheport", description="Convert, compress, edit or extract any file.",
                                epilog="Run 'latheport engines' to see installed conversion engines, "
                                       "'latheport view FILE' to look at a 3D model, "
                                       "'latheport play FILE' to play a video or song, "
                                       "'latheport NOTES.md' to read and write a Markdown file, "
                                       "'latheport colour --pick' to pick a colour from the screen, "
                                       "'latheport defaults' to offer Latheport as a default app, "
                                       "'latheport presets' for presets and settings, or "
                                       "'latheport uninstall --dry-run' to see what removing Latheport takes out.")
    p.add_argument("files", nargs="+", help="files or folders (wildcards ok)")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--to", "-t", metavar="FORMAT", help="target format, e.g. png, mp3, pdf, zip")
    mode.add_argument("--list", "-l", action="store_true", help="show what each file can become")
    mode.add_argument("--extract", "-x", action="store_true", help="extract archives")
    p.add_argument("-o", "--out", metavar="DIR", help="output folder (default: next to each input)")
    p.add_argument("-y", "--yes", action="store_true", help="install missing engines without asking")
    p.add_argument("--plan", action="store_true", help="show each file's route and what it can't keep; convert nothing")
    p.add_argument("--join", action="store_true", help="join sound or video files into one --to file, in the order given")
    p.add_argument("--json", action="store_true", help="one JSON report per file on stdout (route, notes, checks)")
    group = p.add_argument_group("settings", "Each applies only where a conversion takes it; unset ones keep the "
                                             "defaults. 'latheport presets' lists them all.")
    group.add_argument("--preset", metavar="NAME", help='a named set of settings, e.g. "Smaller for email and web"')
    for st in options.SETTINGS.values():
        if st.boxes:  # text boxes: --text, one box each, where --text-at says
            group.add_argument("--text", action="append", metavar="TEXT",
                               help="text on the picture or video; give it again for more (default: none)")
            group.add_argument("--text-at", action="append", choices=("top", "middle", "bottom"),
                               help="where each --text goes, in the same order (default: bottom for one, "
                                    "then top and bottom for two)")
            group.add_argument("--text-style", choices=("plain", "meme"), default="plain",
                               help="plain (white with a shadow) or meme (big, upper case, outlined)")
            continue
        if st.form == "hides":  # parts to hide: --hide, one each
            group.add_argument("--hide", action="append", metavar="HOW:L,T,W,H",
                               help="a part to hide, as blur, pixelate or cover, then left,top,width,height in percent (pixelate:10,10,20,20; blur/40:... for a lighter blur, 1 to 100); give it again for more")
            continue
        group.add_argument(f"--{st.key.replace('_', '-')}", dest=st.key, metavar=st.metavar,
                           help=f"{st.help} (default: {st.auto})".replace("%", "%%"))
    p.add_argument("--version", action="version", version=f"Latheport {__version__}")
    args = p.parse_args(argv)

    paths = _expand(args.files)
    missing = [str(x) for x in paths if not x.exists()]
    if missing or not paths:
        print(f"Not found: {', '.join(missing) or ' '.join(args.files)}", file=sys.stderr)
        return 2
    if args.list:
        return cmd_list(paths, args.json)
    try:
        settings = options.preset(args.preset) if args.preset else {}
        settings.update(options.clean({k: getattr(args, k, None) for k in options.SETTINGS}))
        if args.text:
            settings["texts"] = _text_boxes(args.text, args.text_at or [], args.text_style == "meme")
        if args.hide:
            settings["hides"] = options.check_hides([options.parse_hide(h) for h in args.hide])
    except KeyError:
        print(f"No preset named '{args.preset}'. Run 'latheport presets' to see them.", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.plan:
        if not args.to:
            print("--plan needs --to FORMAT", file=sys.stderr)
            return 2
        return cmd_plan(paths, normalize(args.to), settings, args.json)
    if args.join and (not args.to or len(paths) < 2):
        print("--join needs --to FORMAT and two files or more", file=sys.stderr)
        return 2
    return cmd_convert(paths, normalize(args.to) if args.to else None, args.extract, args.out, args.yes,
                       settings, args.json, args.join)


if __name__ == "__main__":
    sys.exit(main())
