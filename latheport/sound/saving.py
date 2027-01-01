"""What the sound windows save as: WAV and FLAC written here, the rest by Convert's own routes from a 24-bit FLAC.

A file is written beside its place under another name and put there when it is whole, so a save that fails leaves
what was there."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import model


@dataclass(frozen=True)
class Kind:
    name: str
    ext: str
    bits: int = 0  # 0: the format's own

    @property
    def filter(self) -> str:
        return f"{self.name} (*.{self.ext})"


KINDS = (Kind("WAV, 16-bit", "wav", 16), Kind("WAV, 24-bit", "wav", 24), Kind("WAV, 32-bit", "wav", 32),
         Kind("WAV, 32-bit float", "wav", -32), Kind("FLAC, 16-bit", "flac", 16), Kind("FLAC, 24-bit", "flac", 24),
         Kind("MP3", "mp3"), Kind("M4A (AAC)", "m4a"), Kind("Opus", "opus"), Kind("Ogg Vorbis", "ogg"))
FILTERS = ";;".join(k.filter for k in KINDS)


def kind_of(out: str | os.PathLike[str], chosen: str = "", bits: int = 16) -> Kind:
    """The kind a file is saved as: the one `chosen` in the dialog when the name ends as it does, else by the name's
    ending, at `bits` or the nearest the format has. A name that ends otherwise is refused."""
    ext = Path(out).suffix.lower().lstrip(".")
    fits = [k for k in KINDS if k.ext == {"wave": "wav", "oga": "ogg"}.get(ext, ext)]
    if not fits:
        raise ValueError(f"a name that ends in .{ext or '?'} isn't one the sound editor writes")
    return (next((k for k in fits if k.filter == chosen), None) or next((k for k in fits if k.bits == bits), None)
            or max(fits, key=lambda k: k.bits))


def named(out: str, chosen: str) -> str:
    """The name typed, with the chosen kind's ending when it has none of the endings known."""
    if Path(out).suffix.lower().lstrip(".") in {k.ext for k in KINDS} | {"wave", "oga"}:
        return out
    return out + "." + next((k.ext for k in KINDS if k.filter == chosen), "wav")


def write(tl: model.Timeline, out: str | os.PathLike[str], kind: Kind, scratch: Path, rack: tuple = (),
          progress: Callable[[float], None] | None = None) -> None:
    """The timeline through the effects `rack` as a file of `kind`."""
    out = Path(out)
    fd, name = tempfile.mkstemp(f".{kind.ext}", ".saving-", out.parent)
    os.close(fd)
    part = Path(name)
    try:
        if kind.ext == "wav":
            model.save_wav(tl, part, kind.bits, progress, rack)
        elif kind.ext == "flac":
            from . import flac
            flac.save_flac(tl, part, kind.bits, progress, rack)
        else:
            _convert(tl, part, kind, scratch, rack, progress)
        os.replace(part, out)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _convert(tl: model.Timeline, part: Path, kind: Kind, scratch: Path, rack: tuple,
             progress: Callable[[float], None] | None) -> None:
    from .. import pipeline
    from . import flac
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="saving-", dir=scratch) as d:
        whole = Path(d) / "sound.flac"
        flac.save_flac(tl, whole, 24, (lambda f: progress(f * 0.5)) if progress else None, rack, level=0)
        made = pipeline.convert(whole, kind.ext, Path(d) / "made")
        with open(made, "rb") as a, open(part, "wb") as b:
            while block := a.read(1 << 20):
                b.write(block)
    if progress:
        progress(1.0)
