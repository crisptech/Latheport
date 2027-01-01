"""Racks kept by name: a few that come with Latheport, and the user's own, in Latheport's settings as JSON
(`sound/racks`: name → rack.to_data). Convert offers them by name too (options: Effects), so the names are there
without loading the effects."""

from __future__ import annotations

import contextlib
import functools
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .rack import Rack

KEY = "sound/racks"
OURS = ("Clear voice", "Quiet pauses", "Louder, no peaks", "Small room", "Hall")


def store() -> Any:
    """Latheport's settings."""
    from PySide6.QtCore import QSettings
    return QSettings("Latheport", "Latheport")


@functools.cache
def ours() -> dict[str, Rack]:
    from . import effects as ef
    from . import eq
    from . import rack as fx

    def tone(*gains: float) -> fx.EQ:
        return fx.EQ(tuple(eq.Band(b.kind, b.freq, g, b.q) for b, g in zip(fx.EQ().bands, gains, strict=True)))
    return dict(zip(OURS, (
        (tone(-6.0, -1.5, 2.5, 1.5), ef.DeEss(threshold_db=-32.0),
         fx.Compress(threshold_db=-24.0, ratio=3.0, makeup_db=4.0), fx.Limit()),
        (ef.Gate(threshold_db=-45.0, range_db=-24.0, hold_ms=150.0, release_ms=250.0),),
        (fx.Compress(threshold_db=-20.0, ratio=2.5, attack_ms=20.0, release_ms=200.0, makeup_db=5.0), fx.Limit()),
        (ef.Reverb(decay_s=0.5, level_db=-16.0, damping=70.0, before_ms=5.0),),
        (ef.Reverb(decay_s=2.8, level_db=-15.0, damping=55.0, before_ms=30.0),)), strict=True))


def _rows(settings: Any) -> dict:
    try:
        kept = json.loads(str(settings.value(KEY) or "{}"))
    except ValueError:
        kept = None
    return kept if isinstance(kept, dict) else {}


def names(settings: Any) -> list[str]:
    """Every rack's name, Latheport's first."""
    return [*OURS, *(n for n in _rows(settings) if n not in OURS)]


def read(settings: Any) -> dict[str, Rack]:
    """The user's racks by name. One that can't be read (made by a newer Latheport) is left out."""
    from . import effects  # noqa: F401 - its kinds
    from . import rack as fx
    out: dict[str, Rack] = {}
    for name, rows in _rows(settings).items():
        with contextlib.suppress(KeyError, TypeError, AttributeError, ValueError):
            out[name] = fx.from_data(rows)
    return out


def find(name: str, settings: Any) -> Rack | None:
    return ours().get(name) or read(settings).get(name)


def keep(settings: Any, name: str, rack: Rack) -> None:
    """Keeps the effects that are on, under `name` (in place of one with that name)."""
    from . import rack as fx
    rows = _rows(settings)
    rows[name] = fx.to_data(tuple(f for f in rack if f.on))
    settings.setValue(KEY, json.dumps(rows, ensure_ascii=False))


def forget(settings: Any, name: str) -> None:
    rows = _rows(settings)
    rows.pop(name, None)
    settings.setValue(KEY, json.dumps(rows, ensure_ascii=False))
