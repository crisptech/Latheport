"""The README's pictures, taken from the real window (never mocked up), with sample files made
here (never anyone's own):

    .venv\\Scripts\\python packaging\\screenshots.py [BIG_ARCHIVE | --promo | --markdown]

- screenshots/latheport.png: the photo editor, dark, with a made-up photo (a caption added, made warmer), beside
  the release: its headline (GONE), measured times (TIMES, against BEFORE) and what's new (NEW). It heads the README and is the picture for the release's post.
- screenshots/after_converting_{light,dark}.png: a two-part GLB made into an STL, with Details open
- screenshots/extracting_{light,dark}.png: a big archive unpacking, megabytes done and Cancel
- screenshots/markdown_{light,dark}.png: the Markdown window in Side by side on a made-up file, opened as a
  double-click opens it (--markdown makes only these two)

BIG_ARCHIVE: a 7z that takes several seconds to unpack (PPMd is slow on purpose); without one, a
100 MB one is made in a temporary folder first (about a minute).
"""

from __future__ import annotations

import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "screenshots"

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSettings, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication

from latheport import __version__, gui, registry
from latheport import theme as palettes

NEW = ["Edit video, sound and layered photos, all on your PC", "Word, Excel and PowerPoint files without LibreOffice"]
GONE = "Now a player and three editors"
BEFORE = "VLC 3.0.24"
# seconds from starting the program with the file to its first picture, the built 2.0.0 against BEFORE, same PC, the two
# taking turns, medians of 5 (benchmarks/scorecard/m7player.py, 2026-12-26): what, before, now
TIMES = [("H.264 video, 1080p", 0.685, 0.400), ("HEVC video, 4K at 60 frames", 0.727, 0.406),
         ("A song with its cover", 0.600, 0.427)]


def pump(app, until, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not until() and time.monotonic() < deadline:
        app.processEvents()
        # processEvents leaves these for the event loop proper: rows replaced would stay on screen
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.01)
    return until()


def big_archive(work: Path) -> Path:
    """100 MB of made-up text in a PPMd 7z: slow enough to unpack to photograph it part-way."""
    import py7zr
    rng = random.Random(13)
    words = [w for w in ["the", "quick", "brown", "fox", "jumps", "over", "a", "lazy", "dog", "while", "seven", "archives", "unpack", "in", "time"]]
    text = work / "book.txt"
    with text.open("w", encoding="ascii") as f:
        while f.tell() < 100 << 20:
            f.write(" ".join(rng.choice(words) for _ in range(5000)) + "\n")
    arc = work / "big archive.7z"
    with py7zr.SevenZipFile(arc, "w", filters=[{"id": py7zr.FILTER_PPMD, "order": 6, "mem": 24}]) as z:
        z.write(text, "book.txt")
    text.unlink()
    return arc


def settle(app) -> None:
    """Let a 3D preview that's loading on its thread finish (a window closed under it crashes)."""
    viewer = sys.modules.get("latheport.viewer")
    for job in list(viewer._RUNNING) if viewer else []:
        job.wait()
    app.processEvents()


def window(app, theme: str, settings_dir: Path):
    palettes.is_dark = lambda t=theme: t == "dark"
    palettes.apply_theme(app)
    settings = QSettings(str(settings_dir / f"settings-{theme}.ini"), QSettings.IniFormat)
    gui.QSettings = lambda *a: settings
    w = gui.Window()
    w.show()
    pump(app, lambda: False, 0.4)
    return w


def extracting(app, theme: str, archive: Path, work: Path) -> QImage:
    """The window part-way through unpacking archive: megabytes done, and Cancel."""
    w = window(app, theme, work)
    try:
        w.set_files([archive])
        w.start_extract()
        # packport unpacks it in a few seconds: photographed as soon as the megabytes show
        if not pump(app, lambda: " MB" in w.status.text() and " of " in w.status.text(), 60):
            raise RuntimeError(f"no megabytes in the status line: {w.status.text()!r}")
        pump(app, lambda: False, 0.3)
        shot = w.grab().toImage()
        job = w.job
        if job is None:
            raise RuntimeError("the archive finished unpacking before its picture: use a bigger one")
        w.confirm_stop = lambda: True
        w.convert_clicked()  # Cancel
        pump(app, lambda: w.job is None, 20)
        job.wait()
        return shot
    finally:
        w.close()
        settle(app)
        for p in archive.parent.iterdir():
            if p != archive and p.stem.startswith(archive.stem):
                shutil.rmtree(p, ignore_errors=True)


def after_converting(app, theme: str, model: Path, work: Path) -> QImage:
    """A two-part GLB made into an STL, the window and its Details side by side."""
    w = window(app, theme, work)
    try:
        w.set_files([model])
        pump(app, lambda: False, 1.5)  # the 3D preview loads
        settle(app)
        w.picker.set_current("stl")
        w.convert_clicked()
        pump(app, lambda: w.job is None, 60)
        pump(app, lambda: False, 1.0)
        dialog = w.show_details()
        pump(app, lambda: False, 0.6)
        a, b = w.grab().toImage(), dialog.grab().toImage()
        dialog.close()
        pad = 24
        theme_bg = QColor(palettes.DARK["bg"] if theme == "dark" else palettes.LIGHT["bg"])
        img = QImage(a.width() + b.width() + 3 * pad, max(a.height(), b.height()) + 2 * pad, QImage.Format_RGB32)
        img.fill(theme_bg)
        p = QPainter(img)
        p.drawImage(pad, pad, a)
        p.drawImage(2 * pad + a.width(), pad, b)
        p.end()
        return img
    finally:
        settle(app)
        w.close()
        settle(app)
        for p in model.parent.glob(f"{model.stem}*.stl"):
            p.unlink()


MARKDOWN = """# Field notes

A small project kept in **Markdown**: notes, a list of what is left, and the *numbers* from the last run.
Each change is saved with `Ctrl+S`; see [the changelog](changelog.md) for what came before.

> [!NOTE]
> The page on the right follows the source on the left as you type.

## What is left

- [x] Collect the samples
- [ ] Check the second batch
- [ ] Send the report

## Numbers

| Sample | Weight | Kept |
| :-- | --: | :-: |
| North | 12.4 g | yes |
| River | 9.8 g | no |
| Stone | 15.1 g | yes |

![The weights by week](img/chart.png)

## The script

```python
def kept(samples):
    \"\"\"The samples that passed, heaviest first.\"\"\"
    return sorted((s for s in samples if s.ok), key=lambda s: -s.weight)
```

## Open questions

> Does the river sample need weighing again, or was the scale off that day?

1. Weigh it again on Monday.
2. Compare with the spring numbers.

Footnotes work too.[^1]

[^1]: Like this one.
"""


def markdown_sample(folder: Path) -> Path:
    """A made-up Markdown file (never anyone's own) with what the page shows: a note, a task list, a table, a
    picture (drawn here), coloured code, a quote, a numbered list and a footnote."""
    (folder / "img").mkdir(parents=True, exist_ok=True)
    chart = QImage(520, 200, QImage.Format_RGB32)
    chart.fill(QColor("#f6f8fa"))
    p = QPainter(chart)
    p.setRenderHint(QPainter.Antialiasing)
    for k, (height, colour) in enumerate(zip((120, 96, 150, 132, 160, 108), ("#c2410c", "#ea580c", "#c2410c",
                                                                             "#ea580c", "#c2410c", "#ea580c"),
                                             strict=True)):
        p.fillRect(QRectF(40 + k * 76, 180 - height, 48, height), QColor(colour))
    p.setPen(QPen(QColor("#57606a"), 2))
    p.drawLine(24, 181, 496, 181)
    p.end()
    chart.save(str(folder / "img" / "chart.png"))
    path = folder / "field-notes.md"
    path.write_text(MARKDOWN, encoding="utf-8")
    return path


def markdown(app, theme: str, work: Path) -> QImage:
    """The Markdown window in Side by side, opened as a double-click opens it: the message a second Latheport
    process hands the open one (instance.forward), taken by the main window (hidden, as after a double-click)."""
    from latheport import instance, mdwindow
    palettes.is_dark = lambda t=theme: t == "dark"
    palettes.apply_theme(app)
    settings = QSettings(str(work / f"settings-md-{theme}.ini"), QSettings.IniFormat)
    settings.setValue(mdwindow.LAYOUT_KEY, "side")
    gui.QSettings = lambda *a: settings
    mdwindow.QSettings = lambda *a: settings
    sample = markdown_sample(work / f"notes-{theme}")
    w = gui.Window()
    md = None
    try:
        w.on_message(f"{instance.MARKDOWN_MARKER}\n{sample}\n")
        md = mdwindow.window_for(sample)
        md.resize(1440, 900)
        pump(app, lambda: False, 1.0)
        md.editor.setFocus()
        cursor = md.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.Start)
        cursor.movePosition(cursor.MoveOperation.Down, n=2)
        cursor.movePosition(cursor.MoveOperation.EndOfLine)
        md.editor.setTextCursor(cursor)
        pump(app, lambda: False, 0.6)
        return md.grab().toImage()
    finally:
        if md is not None:
            md.close()
        w.close()
        app.processEvents()


def landscape(path: Path, seed: int, sky: tuple, ground: tuple) -> Path:
    """A made-up photo (never anyone's own): a sky at golden hour, the sun, three ridges and a still lake."""
    w, h = 1600, 1067
    rng = random.Random(seed)
    img = QImage(w, h, QImage.Format_RGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    grad = QLinearGradient(0, 0, 0, h * 0.62)
    for at, colour in zip((0, 0.55, 1), sky, strict=True):
        grad.setColorAt(at, QColor(colour))
    p.fillRect(img.rect(), grad)
    sun = QRadialGradient(QPointF(w * 0.68, h * 0.44), 260)
    sun.setColorAt(0, QColor(255, 236, 170, 255))
    sun.setColorAt(0.18, QColor(255, 214, 140, 230))
    sun.setColorAt(1, QColor(255, 180, 120, 0))
    p.fillRect(img.rect(), sun)
    horizon = h * 0.62
    for k, colour in enumerate(ground):  # far to near, each ridge lower and darker
        ridge = QPainterPath(QPointF(0, h))
        base = horizon - 150 + 55 * k
        x = 0.0
        while x <= w:
            ridge.lineTo(x, base - rng.uniform(20, 120 - 25 * k))
            x += rng.uniform(60, 140)
        ridge.lineTo(w, h)
        ridge.closeSubpath()
        p.fillPath(ridge, QColor(colour))
    water = QLinearGradient(0, horizon, 0, h)
    water.setColorAt(0, QColor(sky[2]).darker(115))
    water.setColorAt(1, QColor(sky[0]).darker(160))
    p.fillRect(QRectF(0, horizon, w, h - horizon), water)
    p.setPen(QPen(QColor(255, 225, 170, 150), 3))
    for k in range(14):  # the sun's path on the water
        y = horizon + 18 + k * 22
        half = 140 - 8 * k + rng.uniform(-20, 20)
        p.drawLine(QPointF(w * 0.68 - half, y), QPointF(w * 0.68 + half, y))
    p.end()
    img.save(str(path), "JPG", 92)
    return path


def editing(app, theme: str, work: Path) -> QImage:
    """The photo editor with a made-up photo: a caption with a shadow, and made richer and warmer by layers that stay
    changeable."""
    from latheport.photo.window import PhotoWindow
    first = landscape(work / "lake at sunset.jpg", 7, ("#2b3a67", "#c96f53", "#f6c177"),
                      ("#4a3b52", "#33283d", "#1e1826"))
    palettes.is_dark = lambda t=theme: t == "dark"
    palettes.apply_theme(app)
    w = PhotoWindow()
    w.resize(1280, 800)
    w.show()
    w.open(str(first))
    w.wait()
    for kind, values in (("vibrance", {"vibrance": 35}), ("brightness", {"contrast": 18}), ("photo_filter", {"density": 25})):
        w.add_adjustment(kind)
        w.change_adjustment(values)
    w.colours[0] = [1.0, 1.0, 1.0]
    w.add_text([110.0, 130.0])
    w.change_drawn("text", {"text": "Golden hour", "size": 120.0})
    w.add_style("shadow")
    pump(app, lambda: False, 2)
    shot = w.grab().toImage()
    w.dirty = False
    w.close()
    settle(app)
    return shot


def promo(shot: QImage) -> QImage:
    """1600 x 900 (an X post's picture, and the top of the README): the real window on the left; on the
    right the release, its headline, its times beside the other program's, and what's new."""
    dark = palettes.DARK
    img = QImage(1600, 900, QImage.Format_RGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    bg = QLinearGradient(0, 0, 1600, 900)
    bg.setColorAt(0, QColor("#16130f"))
    bg.setColorAt(1, QColor("#2a1d17"))  # warm, to go with the copper
    p.fillRect(img.rect(), bg)
    # a soft glow of the accent colour behind the window
    glow = QRadialGradient(QPointF(400, 450), 520)
    accent = QColor(dark["accent"])
    glow.setColorAt(0, QColor(accent.red(), accent.green(), accent.blue(), 70))
    glow.setColorAt(1, QColor(accent.red(), accent.green(), accent.blue(), 0))
    p.fillRect(img.rect(), glow)
    # the window, scaled to fit, on a card
    scaled = shot.scaled(720, 760, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    x, y = (780 - scaled.width()) // 2, (900 - scaled.height()) // 2
    card = QPainterPath()
    card.addRoundedRect(QRectF(x - 1, y - 1, scaled.width() + 2, scaled.height() + 2), 18, 18)
    p.fillPath(card, QColor(dark["border"]))
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(x, y, scaled.width(), scaled.height()), 17, 17)
    p.save()
    p.setClipPath(clip)
    p.drawImage(x, y, scaled)
    p.restore()

    def text(s, size, color, at, weight=QFont.Normal, width=760, align=Qt.AlignLeft):
        f = QFont("Segoe UI", 1)
        f.setPixelSize(size)
        f.setWeight(weight)
        p.setFont(f)
        p.setPen(QColor(color))
        p.drawText(QRect(at.x(), at.y(), width, size * 2), align | Qt.AlignTop, s)

    left = 800
    icon = QImage(str(ROOT / "latheport" / "assets" / "icon.png")).scaled(64, 64, Qt.KeepAspectRatio,
                                                                          Qt.SmoothTransformation)
    p.drawImage(left, 92, icon)
    text("Latheport", 56, dark["text"], QPoint(left + 84, 84), QFont.DemiBold)
    # the version as a pill beside the name
    f = QFont("Segoe UI", 1)
    f.setPixelSize(56)
    f.setWeight(QFont.DemiBold)
    name_w = QFontMetrics(f).horizontalAdvance("Latheport")
    pill = QRectF(left + 84 + name_w + 22, 104, 110, 42)
    path = QPainterPath()
    path.addRoundedRect(pill, 21, 21)
    p.fillPath(path, QColor(accent.red(), accent.green(), accent.blue(), 60))
    f.setPixelSize(24)
    f.setWeight(QFont.Bold)
    p.setFont(f)
    p.setPen(QColor(dark["accent"]))
    ink = QFontMetrics(f).tightBoundingRect(__version__)  # the digits themselves: no descenders to centre on
    p.drawText(QPointF(pill.center().x() - ink.width() / 2 - ink.x(), pill.center().y() - ink.height() / 2 - ink.y()),
               __version__)
    text("Play it, convert it, edit it.", 34, dark["text"], QPoint(left, 190), QFont.DemiBold)
    ins = {s for s in registry._edges if s != "*"}
    outs = {e.dst for es in registry._edges.values() for e in es}
    text(f"{len(ins)} formats in, {len(outs)} out. Free and open source, for Windows.", 22, dark["muted"],
         QPoint(left, 244))
    # the engines gone, then the times, before and now
    text(GONE, 24, dark["accent"], QPoint(left, 300), QFont.DemiBold)
    text(f"DOUBLE-CLICK TO FIRST PICTURE, {BEFORE} (GREY) AND LATHEPORT", 17, dark["muted"], QPoint(left, 356), QFont.DemiBold)

    def seconds(v: float) -> str:
        return f"{v:.1f} s" if v >= 1 else f"{v:.2f} s"

    for k, (what, before, now) in enumerate(TIMES):
        top = 390 + 92 * k
        text(what, 21, dark["text"], QPoint(left, top), QFont.DemiBold)
        for j, (v, colour) in enumerate(((before, QColor(dark["border"])), (now, accent))):
            bar = QPainterPath()
            width = max(6.0, 500 * v / before)
            bar.addRoundedRect(QRectF(left, top + 32 + 24 * j, width, 18), 5, 5)
            p.fillPath(bar, colour)
            text(seconds(v), 17, dark["muted"] if j == 0 else dark["text"], QPoint(left + int(width) + 12, top + 29 + 24 * j),
                 QFont.Normal if j == 0 else QFont.Bold, 160)
        text(f"{round(before / now, 1):g}x", 32, dark["accent"],
             QPoint(left + 590, top + 26), QFont.Bold, 130, Qt.AlignRight)
    p.setPen(QPen(QColor(dark["border"]), 2))
    p.drawLine(left, 672, 1520, 672)
    for k, line in enumerate(NEW):
        p.setBrush(accent)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPoint(left + 6, 711 + 42 * k), 5, 5)
        text(line, 24, dark["text"], QPoint(left + 28, 695 + 42 * k))
    text("github.com/crisptech/Latheport", 24, dark["accent"], QPoint(left, 790))
    p.end()
    return img


APP: list = []  # the Qt application lives as long as the process: windows must go before it does


def one(kind: str, theme: str, src: Path, work: Path) -> None:
    """One picture, in a process of its own (as the app runs: one window per process)."""
    import gc
    APP.append(QApplication.instance() or QApplication(sys.argv[:1]))
    app = APP[0]
    try:
        _one(app, kind, theme, src, work)
    finally:
        gc.collect()  # the closed window and its jobs, while Qt is still there
        app.processEvents()


def _one(app, kind: str, theme: str, src: Path, work: Path) -> None:
    if kind == "extracting":
        extracting(app, theme, src, work).save(str(OUT / f"extracting_{theme}.png"))
    elif kind == "editing":
        promo(editing(app, theme, work)).save(str(OUT / "latheport.png"))
    elif kind == "markdown":
        markdown(app, theme, work).save(str(OUT / f"markdown_{theme}.png"))
    else:
        after_converting(app, theme, src, work).save(str(OUT / f"after_converting_{theme}.png"))


def main() -> int:
    import subprocess

    from tests.samples import Samples
    if len(sys.argv) > 1 and sys.argv[1] == "--one":
        one(sys.argv[2], sys.argv[3], Path(sys.argv[4]), Path(sys.argv[5]))
        return 0
    if len(sys.argv) > 1 and sys.argv[1] == "--promo":  # only the release's picture
        with tempfile.TemporaryDirectory(prefix="latheport-shots-") as tmp:
            subprocess.run([sys.executable, __file__, "--one", "editing", "dark", tmp, tmp], check=True)
        return 0
    if len(sys.argv) > 1 and sys.argv[1] == "--markdown":  # only the Markdown window's pictures
        with tempfile.TemporaryDirectory(prefix="latheport-shots-") as tmp:
            for theme in ("light", "dark"):
                subprocess.run([sys.executable, __file__, "--one", "markdown", theme, tmp, tmp], check=True)
        return 0
    with tempfile.TemporaryDirectory(prefix="latheport-shots-") as tmp:
        work = Path(tmp)
        archive = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None
        if archive is None:
            print("Making a 100 MB archive to unpack...")
            archive = big_archive(work)
        else:
            copy = work / "big archive.7z"  # its unpacked files land next to it: in the temporary folder
            shutil.copyfile(archive, copy)
            archive = copy
        model = Samples(work / "samples")("glb")
        bracket = model.with_name("bracket.glb")
        shutil.copyfile(model, bracket)
        for theme in ("light", "dark"):
            for kind, src in (("extracting", archive), ("after_converting", bracket)):
                subprocess.run([sys.executable, __file__, "--one", kind, theme, str(src), str(work)], check=True)
        subprocess.run([sys.executable, __file__, "--one", "editing", "dark", str(work), str(work)], check=True)
        for theme in ("light", "dark"):
            subprocess.run([sys.executable, __file__, "--one", "markdown", theme, str(work), str(work)], check=True)
    for p in sorted(OUT.glob("*.png")):
        img = QImage(str(p))
        print(f"{p.name}: {img.width()} x {img.height()}, {p.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
