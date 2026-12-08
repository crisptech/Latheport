"""Excel sheet names: the ones a workbook refuses, made readable and kept apart.

A workbook refuses `/ \\ ? * [ ] :` in a sheet's name, holds 31 characters at most, and can't hold
two names that differ only in case. A data key carrying those characters ("Q1/Q2") still has to
become a sheet: the refused characters become "_", a name already in use is numbered ("Q1_Q2 (2)"),
and one note says which keys changed, so nothing is renamed without a word.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..registry import note

REFUSED = frozenset('\\/*?:[]')
WIDEST = 31  # Excel's limit; a longer name is cut


def _readable(name: object) -> str:
    title = "".join("_" if ch in REFUSED else ch for ch in str(name)).strip()
    return title.strip("'") or "Sheet"  # Excel refuses a blank name, or one that starts or ends with '


def sheet_names(keys: Iterable[object]) -> list[str]:
    """A valid, unused sheet name for each key, in order, and one note naming the keys that changed."""
    taken: set[str] = set()
    names: list[str] = []
    changed: list[str] = []
    for key in keys:
        base = _readable(key)
        title = base[:WIDEST]
        n = 2
        while title.casefold() in taken:  # Excel compares sheet names without case
            suffix = f" ({n})"
            title = base[:WIDEST - len(suffix)].rstrip() + suffix
            n += 1
        taken.add(title.casefold())
        names.append(title)
        if title != str(key):
            changed.append(f"'{key}' as '{title}'")
    if changed:
        note("Sheet names Excel can't hold were changed: " + ", ".join(changed))
    return names
