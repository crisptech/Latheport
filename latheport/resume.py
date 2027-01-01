"""Where each long video or song was left, so opening it again starts there.

Kept in Latheport's settings as one text value (player/resume), newest first, one line per file:
"position|duration|size|path". At most KEEP files and MAX_CHARS characters; the oldest go first. A file shorter
than MIN_LENGTH, or left in its last END_SHARE, isn't kept (and a kept one is dropped). A file whose size has
changed since is a different file: it starts from the beginning.

No Qt and no json here: quickplay reads it straight from the registry before Qt is loaded."""

from __future__ import annotations

import os

KEY = "player/resume"
MIN_LENGTH = 180.0   # seconds: shorter files always start at the beginning
END_SHARE = 0.95     # past this share of the file, it starts at the beginning next time
MIN_POSITION = 1.0   # seconds: less than this isn't worth starting from
KEEP = 200
MAX_CHARS = 64_000


def file_key(path: str | os.PathLike) -> str:
    text = os.fspath(path)
    if text[:8].lower().startswith(("http://", "https://")):
        return text.strip()  # a web address: as it is (its size is unknown here, -1, the same each time)
    return os.path.normcase(os.path.abspath(text))


def _size(path: str | os.PathLike) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return -1


def entries(text: str | None) -> list[tuple[float, float, int, str]]:
    out = []
    for line in (text or "").split("\n"):
        parts = line.split("|", 3)
        if len(parts) != 4:
            continue
        try:
            out.append((float(parts[0]), float(parts[1]), int(parts[2]), parts[3]))
        except ValueError:
            continue
    return out


def _text(items: list[tuple[float, float, int, str]]) -> str:
    lines: list[str] = []
    total = 0
    for pos, dur, size, key in items[:KEEP]:
        line = f"{pos:.6f}|{dur:.3f}|{size}|{key}"
        if total + len(line) + 1 > MAX_CHARS:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def worth_keeping(position: float, duration: float) -> bool:
    return duration >= MIN_LENGTH and MIN_POSITION <= position < END_SHARE * duration


def find(text: str | None, path: str | os.PathLike) -> float:
    """Where to start this file: the kept position, or 0."""
    key = file_key(path)
    for pos, dur, size, k in entries(text):
        if k == key:
            if size == _size(path) and worth_keeping(pos, dur):
                return pos
            return 0.0
    return 0.0


def remember(text: str | None, path: str | os.PathLike, position: float, duration: float) -> str:
    """The text with this file's place kept (newest first), or dropped when it isn't worth keeping."""
    key = file_key(path)
    items = [e for e in entries(text) if e[3] != key]
    if worth_keeping(position, duration):
        items.insert(0, (position, duration, _size(path), key))
    return _text(items)
