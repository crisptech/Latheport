"""Picked colours, kept: every pick with its colour, where it was taken and when, in a small SQLite file
(%APPDATA%\\Latheport\\colours.sqlite; LATHEPORT_COLOURS points elsewhere, for tests or a portable setup). The
player writes its eyedropper's picks here too (another process: SQLite takes care of the two).

ChromaClick's saved picks (Documents\\ChromaClick\\picks.sqlite) can be copied in once, when asked: that file is
only ever opened read-only, and never changed."""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from pixport import colour

# where a pick came from
SCREEN, VIDEO, EDITOR, TYPED, INDEX, HARMONY, CHROMACLICK = ("screen", "video", "editor", "typed", "index",
                                                             "harmony", "chromaclick")


@dataclass(frozen=True)
class Pick:
    rgb: tuple[int, int, int]
    source: str = SCREEN
    x: int | None = None        # screen: the pixel on the whole desktop; video, editor: the pixel in the picture
    y: int | None = None
    monitor: int | None = None  # screen: Windows' number of the monitor, and the pixel on it
    mx: int | None = None
    my: int | None = None
    percent: int | None = None  # screen: that monitor's scaling
    place: str = ""             # video, editor: the file (and the time in the video)
    when: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    name: str = ""              # the nearest named colour
    id: int | None = None

    @property
    def hex(self) -> str:
        return colour.to_hex(self.rgb)

    @property
    def has_place(self) -> bool:
        return self.x is not None and self.y is not None

    def xy(self) -> str:
        """The pixel as it is copied: "x, y" (the desktop's for a screen pick, the picture's otherwise)."""
        return f"{self.x}, {self.y}" if self.has_place else ""

    def monitor_xy(self) -> str:
        return f"{self.mx}, {self.my}" if self.mx is not None and self.my is not None else ""

    def where_text(self) -> str:
        """Each coordinate labelled for what it is."""
        if self.source == SCREEN and self.has_place:
            text = f"Desktop {self.x}, {self.y}"
            if self.monitor is not None and self.mx is not None:
                text += f" · Monitor {self.monitor}: {self.mx}, {self.my}"
                if self.percent and self.percent != 100:
                    text += f" ({self.percent}%)"
            return text
        if self.source == CHROMACLICK and self.has_place:
            mon = f" · Monitor {self.monitor}" if self.monitor not in (None, -1) else ""
            return f"Desktop {self.x}, {self.y}{mon} (as ChromaClick saved it)"
        if self.source in (VIDEO, EDITOR) and self.has_place:
            return f"Pixel {self.x}, {self.y} in {self.place}" if self.place else f"Pixel {self.x}, {self.y}"
        return {TYPED: "Typed in", INDEX: "From the colour index", HARMONY: "From the harmonies"}.get(self.source, "")


def default_path() -> Path:
    if os.environ.get("LATHEPORT_COLOURS"):
        return Path(os.environ["LATHEPORT_COLOURS"])
    base = os.environ.get("APPDATA") if sys.platform == "win32" else os.environ.get("XDG_CONFIG_HOME")
    return Path(base or Path.home() / ".config") / "Latheport" / "colours.sqlite"


def chromaclick_path() -> Path:
    if os.environ.get("LATHEPORT_CHROMACLICK"):
        return Path(os.environ["LATHEPORT_CHROMACLICK"])
    return Path(os.path.expanduser("~")) / "Documents" / "ChromaClick" / "picks.sqlite"  # where ChromaClick kept it


COLUMNS = ("r", "g", "b", "source", "x", "y", "monitor", "mx", "my", "percent", "place", "ts", "name", "origin")


class History:
    """The picks, newest first. Every call opens the file briefly (the player's process may write in between)."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else default_path()
        self._lock = threading.Lock()
        self._made = False

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=5)
        if not self._made:
            con.execute("CREATE TABLE IF NOT EXISTS picks (id INTEGER PRIMARY KEY AUTOINCREMENT, r INTEGER NOT NULL, "
                        "g INTEGER NOT NULL, b INTEGER NOT NULL, source TEXT NOT NULL, x INTEGER, y INTEGER, "
                        "monitor INTEGER, mx INTEGER, my INTEGER, percent INTEGER, place TEXT, ts TEXT, name TEXT, "
                        "origin TEXT)")  # origin: the row it was copied from (ChromaClick's id), so it's copied once
            con.commit()
            self._made = True
        return con

    def add(self, pick: Pick) -> Pick:
        """Keeps a pick (with its nearest name worked out if it has none); returns it with its id."""
        if not pick.name:
            pick = replace(pick, name=nearest_name(pick.rgb))
        with self._lock, self._connect() as con:
            cur = con.execute(f"INSERT INTO picks ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                              (*pick.rgb, pick.source, pick.x, pick.y, pick.monitor, pick.mx, pick.my, pick.percent,
                               pick.place, pick.when, pick.name, None))
            new_id = cur.lastrowid
        con.close()
        return replace(pick, id=new_id)

    def all(self, query: str = "") -> list[Pick]:
        """Newest first; with a query, the picks whose name, code, numbers or place have it in them."""
        if not self.path.exists():
            return []
        with self._lock:
            con = self._connect()
            try:
                rows = con.execute(f"SELECT id, {', '.join(COLUMNS)} FROM picks ORDER BY id DESC").fetchall()
            finally:
                con.close()
        picks = [_pick(r) for r in rows]
        q = query.strip().casefold()
        if not q:
            return picks
        return [p for p in picks if q in _haystack(p)]

    def count(self) -> int:
        if not self.path.exists():
            return 0
        with self._lock:
            con = self._connect()
            try:
                return con.execute("SELECT COUNT(*) FROM picks").fetchone()[0]
            finally:
                con.close()

    def delete(self, pick_id: int) -> None:
        with self._lock, self._connect() as con:
            con.execute("DELETE FROM picks WHERE id = ?", (pick_id,))
        con.close()

    def clear(self) -> None:
        with self._lock, self._connect() as con:
            con.execute("DELETE FROM picks")
        con.close()

    def import_chromaclick(self, path: Path | None = None) -> int:
        """Copies ChromaClick's saved picks in (each only once, however often this runs), oldest first so they
        keep their order; returns how many were new. The file is opened read-only."""
        src = Path(path) if path is not None else chromaclick_path()
        uri = src.resolve().as_uri() + "?mode=ro"
        old = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            rows = old.execute("SELECT id, r, g, b, x, y, monitor, ts FROM picks ORDER BY id").fetchall()
        finally:
            old.close()
        with self._lock:
            con = self._connect()
            try:
                done = {o for (o,) in con.execute("SELECT origin FROM picks WHERE origin IS NOT NULL")}
                new = []
                for pid, r, g, b, x, y, mon, ts in rows:
                    origin = f"chromaclick:{pid}"
                    if origin in done:
                        continue
                    try:
                        rgb = colour.rgb_of((r, g, b))
                    except ValueError:
                        continue  # a damaged row: left behind
                    new.append((*rgb, CHROMACLICK, _int(x), _int(y), None if mon in (None, -1) else _int(mon), None,
                                None, None, "", str(ts or ""), nearest_name(rgb), origin))
                con.executemany(f"INSERT INTO picks ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                                new)
                con.commit()
            finally:
                con.close()
        return len(new)

    def imported_chromaclick(self) -> bool:
        if not self.path.exists():
            return False
        with self._lock:
            con = self._connect()
            try:
                return con.execute("SELECT 1 FROM picks WHERE origin LIKE 'chromaclick:%' LIMIT 1").fetchone() is not None
            finally:
                con.close()


def _int(v):
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


def _pick(row) -> Pick:
    pid, r, g, b, source, x, y, mon, mx, my, pct, place, ts, name, _origin = row
    return Pick((r, g, b), source, x, y, mon, mx, my, pct, place or "", ts or "", name or "", pid)


def _haystack(p: Pick) -> str:
    r, g, b = p.rgb
    return " | ".join([p.name, p.hex, p.hex[1:], f"{r}, {g}, {b}", f"{r} {g} {b}", f"{r},{g},{b}", p.where_text(),
                       p.place]).casefold()


def nearest_name(rgb) -> str:
    from pixport.colour import names
    return names.nearest(rgb).name
