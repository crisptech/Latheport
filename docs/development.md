# Development

How to send a change is in [CONTRIBUTING.md](../CONTRIBUTING.md).

```
python -m venv .venv
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m latheport              # the window
.venv\Scripts\python -m pytest                 # tests (engine tests skip if the engine is missing)
.venv\Scripts\ruff check .                     # lint
.venv\Scripts\python packaging\release.py      # build dist\Latheport\ and zip it (needs Rust's cargo too)
```

Less often:

```
.venv\Scripts\python -m pytest tests\test_e2e.py --e2e        # every format to every target it can reach (slow)
.venv\Scripts\python -m pytest tests\test_picker9.py --screen # covers each monitor for a few seconds
.venv\Scripts\python packaging\bake_shaders.py                # after editing the 3D viewer's shaders
.venv\Scripts\python packaging\screenshots.py                 # the README's pictures, from the real window
python packaging\make_icon.py                                 # the icon
.venv\Scripts\python packaging\make_fonts.py DIR              # the fonts for text on pictures (needs fontTools)
```

## Tests

- The smart tools' tests download the four models once (about 290 MB) into `%TEMP%\latheport-test-models`, or the folder `LATHEPORT_TEST_MODELS` names. Without the network they're skipped. Every other test runs as if no smart tool were installed.
- The uninstaller's tests never touch your own Latheport: the registry is redirected to a scratch key (`tests/regsandbox.py`), and every folder is pytest's.
- Anything new that writes to the registry or to a file outside the output goes on the list in `latheport/footprint.py`. `tests/test_footprint.py` reads the code and fails on a write that isn't there. The uninstaller uses the same list.

## The build

`latheport-cli.exe` is a small Rust program (`packaging/launcher`) that runs `Latheport.exe --cli`, so the download carries Latheport's code once.

`release.py` won't zip a build in which a file names your home folder, or one with a component it found no license text for. It lists them instead.

## Benchmarks

`benchmarks/scorecard` measures Latheport against other programs. Its [README](../benchmarks/scorecard/README.md) says what each script measures.

## Linux and Mac

Latheport is made for Windows. The player library plays, records and passes its tests on Ubuntu 26.04, but the whole window has not been run there. *Pick a colour*, the updater and the uninstaller are for Windows only. Nothing has been run on a Mac.

## Licenses

- Latheport's own code is MIT.
- The Windows download holds the libraries it is built on, under MIT, BSD, Apache, LGPL and other licenses. The list, with each one's source and license text, is in the zip's `licenses` folder. Qt and a few archive libraries are LGPL.
- The x265 HEIC encoder inside pillow-heif is under the GPL (version 2 or later), so the download as a whole is distributed under the GPL's terms.
- Text on pictures and videos is drawn with Inter, Lora, Anton and Caveat, each under the SIL Open Font License 1.1.
- FFmpeg is called as a separate program and keeps its own license.
- The archive tests use a few files from other projects, kept with their licenses in `tests/data/archives`: [libarchive](https://github.com/libarchive/libarchive)'s (BSD) and [dfvfs](https://github.com/log2timeline/dfvfs)'s disk images (Apache License 2.0).
