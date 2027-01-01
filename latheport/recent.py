"""Recently opened files and web addresses, newest first, for the notification area's Recent menu: what was played in
the player and what was opened in the main window. Kept in the settings as "recent/files" (a JSON list of paths and
addresses, at most KEEP; Clear the list clears both); files that are gone are left out when the list is read, never
deleted from disk or looked for elsewhere. An address is kept as it was given, without a user name and password
(user:password@ is taken out: a camera's password is never saved). A disc is kept with the title or playlist that
was playing (its path as reelport opens it, discs.py)."""

from __future__ import annotations

import json
from pathlib import Path

KEY = "recent/files"
KEEP = 10


def _read(settings) -> list[str]:
    try:
        got = json.loads(settings.value(KEY, "[]") or "[]")
    except (TypeError, ValueError):
        return []
    return [p for p in got if isinstance(p, str) and p] if isinstance(got, list) else []


def _text(p) -> str:
    """A path as kept; an address without any user name and password in it (a camera's are never saved); a disc's
    path (its title or playlist with it) as reelport opens it."""
    from .discs import looks_like
    from .quickplay import is_url, split_credentials
    if is_url(p):
        return split_credentials(p)[0]
    return str(p) if looks_like(p) else str(Path(p))


def add(settings, *paths) -> None:
    """Put these paths and addresses first (the first given ends up on top), without repeats, keeping KEEP."""
    have = _read(settings)
    new = [_text(p) for p in paths if p]
    keys = {p.lower() for p in new}
    kept = new[:KEEP] + [p for p in have if p.lower() not in keys]
    settings.setValue(KEY, json.dumps(kept[:KEEP]))


def items(settings) -> list:
    """The recent files that are still there, the recent addresses (playlist.Address) and discs (discs.Disc, with the
    title or playlist that was playing) whose folder or image is still there, newest first."""
    from .discs import Disc, looks_like
    from .playlist import Address
    from .quickplay import is_url
    out = []
    for p in _read(settings):
        if is_url(p):
            out.append(Address(p))
            continue
        if looks_like(p):
            d = Disc(p)
            if d.exists():
                out.append(d)
            continue
        try:
            if Path(p).is_file():
                out.append(Path(p))
        except OSError:
            continue
    return out


def clear(settings) -> None:
    settings.remove(KEY)
