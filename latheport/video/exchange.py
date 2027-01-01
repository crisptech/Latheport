"""Cut lists to and from other editors: `read` and `write` choose by the file's extension.

- .edl: CMX 3600 (exchange_edl.py): cuts, dissolves, wipes, constant speed, names, markers, files.
- .otio: OpenTimelineIO JSON (exchange_otio.py): the same, with gaps, disabled clips and a little more of our own.
- .xml: Final Cut Pro 7 XML, "xmeml" version 4 or 5 (exchange_xml.py), as Premiere Pro and DaVinci Resolve read and write it:
  also motion, opacity, sound level and their keyframes, links, nested sequences and the picture size.

Final Cut Pro X (.fcpxml) is not read or written: it describes a library of events and assets rather than one cut, and
the other three cover what it would be used for here.

Both directions give back a list of short sentences on what could not be carried over (colour settings in an EDL, say).
A file is untrusted: anything wrong in it is a ValueError with a short sentence, never a half-read project. What is read is
held to the same limits as a project file (files.py), so it can be saved afterwards.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

from . import exchange_edl, exchange_otio, exchange_xml
from . import sequence as seq
from .exchange_base import Notes, total_from
from .files import from_data, to_data, write_atomic
from .sequence import Project

EXTENSIONS = (".edl", ".otio", ".xml")
MAX_BYTES = 64 << 20
PROBED = 200  # files looked at at most
MAX_SECONDS = 10_000_000  # a file longer than this is taken as a wrong answer

Probe = Callable[[str], "tuple[float, int, int]"]


def _kind(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".fcpxml":
        raise ValueError("Final Cut Pro X files (.fcpxml) can't be read; export Final Cut Pro 7 XML or an EDL from it.")
    if ext not in EXTENSIONS:
        raise ValueError("A cut list is a .edl, .otio or .xml file.")
    return ext


def read(path: Path, probe: Probe | None = None) -> tuple[Project, list[str]]:
    """The cut list in a file as a project of one sequence (and the sequences inside it), and what could not be carried over
    or had to be guessed. `probe(path) -> (seconds, width, height)`, when given, is asked about the files that exist, for the
    length of each file and for the picture size where the cut list has none."""
    path = Path(path)
    ext = _kind(path)
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("This file is too big.")
    raw = path.read_bytes()
    notes = Notes()
    if ext == ".xml":
        if b"<fcpxml" in raw[:4096]:
            raise ValueError("Final Cut Pro X files (.fcpxml) can't be read; export Final Cut Pro 7 XML or an EDL from it.")
        project = exchange_xml.read(raw, notes)
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            if ext == ".otio":
                raise ValueError("This isn't a text file.") from None
            text = raw.decode("latin-1")
        project = exchange_edl.read(text, notes) if ext == ".edl" else exchange_otio.read(text, notes)
    if probe is not None:
        project = _probed(project, probe, notes)
    from_data(to_data(project, os.getcwd()), os.getcwd(), bump=False)  # it can be saved: the same limits as a project file
    return project, list(notes)


def _probed(project: Project, probe: Probe, notes: Notes) -> Project:
    """Fills in what the files can say: how long each is, and the picture size when the cut list gave none."""
    found: dict[str, tuple[float, int, int] | None] = {}
    for s in project.sequences:
        for _, c in s.clips():
            if c.kind == seq.FILE and c.source and c.source not in found and len(found) < PROBED:
                found[c.source] = _ask(probe, c.source)
    sizes = [v[1:] for v in found.values() if v and 0 < v[1] <= 32768 and 0 < v[2] <= 32768]
    out = []
    for s in project.sequences:
        if not notes.sized and sizes and (s.width, s.height) == (1920, 1080):
            s = replace(s, width=sizes[0][0], height=sizes[0][1])
        tracks = []
        for t in s.tracks:
            clips = []
            for c in t.clips:
                got = found.get(c.source) if c.kind == seq.FILE and not c.total else None
                if got and got[0] > 0 and not isinstance(c.speed, tuple):
                    speed = Fraction(c.speed)
                    c = replace(c, total=total_from(round(Fraction(got[0]) * s.rate), Fraction(c.start) * s.rate, speed, c.length))
                clips.append(c)
            tracks.append(replace(t, clips=tuple(clips)))
        out.append(replace(s, tracks=tuple(tracks)))
    return replace(project, sequences=tuple(out))


def _ask(probe: Probe, source: str) -> tuple[float, int, int] | None:
    if not os.path.isfile(source):
        return None
    try:
        seconds, width, height = probe(source)
        seconds, width, height = float(seconds), int(width), int(height)
        if not 0 <= seconds < MAX_SECONDS:
            return None
        return seconds, width, height
    except Exception:  # noqa: BLE001 - a file that can't be read just has no length
        return None


def write(project: Project, sequence_id: int, path: Path) -> list[str]:
    """Writes one sequence of the project as a cut list, all at once or not at all, and says what could not be carried over."""
    path = Path(path)
    ext = _kind(path)
    s = project.find(sequence_id)
    if s is None:
        raise ValueError("There is no such sequence.")
    notes = Notes()
    if ext == ".edl":
        text = exchange_edl.write(s, notes)
    elif ext == ".otio":
        text = exchange_otio.write(s, notes)
    else:
        text = exchange_xml.write(project, s, notes)
    write_atomic(path, text.encode("utf-8", "replace"))
    return list(notes)
