"""CMX 3600 edit decision lists: reading and writing one sequence (see exchange.py).

Laid out as public descriptions of CMX 3600 give it:

    TITLE: name
    FCM: DROP FRAME | NON-DROP FRAME
    001  REEL     V     C        src_in src_out rec_in rec_out        a cut
    002  REEL     V     D    012 src_in src_out rec_in rec_out        a dissolve of 12 frames
    003  REEL     V     W001 030 src_in src_out rec_in rec_out        a wipe, pattern 1, 30 frames
    M2   REEL     012.000                      00:00:10:00           a speed in frames a second, and the picture shown first
    * FROM CLIP NAME: name        comments after an event

Out points are the frame after the last one shown. A dissolve is two lines with one number: a cut line for the clip that goes
out (equal in and out, the point it has reached) and the D line for the clip that comes in, whose record in is where the
dissolve starts. So an EDL has transitions that start at the cut, and one that is centred on a cut is written starting
before it: the clip that comes in begins where the transition does.

This module's own conventions, which no other program is known to read, are all in comments:
- `* TIMELINE RATE: 24000/1001`: an EDL has no frame rate. Without it the rate is guessed from the timecodes.
- `* SOURCE FILE: path` is a clip's file; without it the reel name stands for the file.
- `* TO CLIP NAME:` names the clip that comes in at a dissolve (`* FROM CLIP NAME:` then names the one that goes out).
- `* CLIP DISABLED: TRUE` and `* WIPE ANGLE: 90`.
- `* LOC: 01:00:10:00 RED text` is a marker (as Resolve writes them), under the event it falls on.
- The record starts at 01:00:00:00, and an EDL whose first event is there or later is moved back to start at 0.
- Track codes: V, V2, V3 ... are video tracks and A, A2 ... sound tracks; anything else that starts with V is video, the
  rest sound. A speed below 0 (backwards) is a negative M2 and a source that is listed from its first to its last picture.
- Drop-frame timecode is written for 29.97 and 59.94 frames a second.
"""

from __future__ import annotations

import re
from dataclasses import replace
from fractions import Fraction

from . import sequence as seq
from .exchange_base import (
    CARRIED,
    COLOURS,
    DROP_RATES,
    KNOWN_RATES,
    TC_PATTERN,
    Notes,
    check_path,
    colour_name,
    first_seconds,
    frames_to_tc,
    hour,
    is_constant,
    lost,
    sequence_notes,
    speed_from,
    speed_of,
    tc_to_frames,
)
from .files import MAX_CLIPS, MAX_FRAMES
from .sequence import Clip, Join, Marker, Project, Sequence, Track

WHERE = "an EDL"
MAX_LINES = 1_000_000
_EVENT = re.compile(r"^(\d+)\s+(\S+)\s+(\S+)\s+([CDW])(\d*)\s+(?:(\d+)\s+)?(" + r"\s+".join([TC_PATTERN] * 4) + r")\s*$")
_M2 = re.compile(r"^M2\s+(\S+)\s+(-?\d+(?:\.\d+)?)\s+(" + TC_PATTERN + r")\s*$")
_COMMENT = re.compile(r"^\*\s*([A-Za-z ]+?)\s*:\s*(.*?)\s*$")
_LOC = re.compile(r"^(" + TC_PATTERN + r")\s+(\w+)\s*(.*)$")
_QUIET = ("AUD", "SPLIT", "EFFECTS NAME", "FCM", "TITLE")  # lines of a real EDL that carry nothing used here
def _line(text: str) -> str:
    return " ".join(text.split())


def _reel(path: str) -> str:
    stem = re.split(r"[\\/]", path)[-1].rsplit(".", 1)[0]
    return re.sub(r"[^A-Za-z0-9]", "", stem).upper()[:8] or "AX"


def _fps(x: float) -> str:
    s = f"{x:.9f}".rstrip("0")
    return s + "0" if s.endswith(".") else s


# ---- writing

def write(s: Sequence, notes: Notes) -> str:
    rate = s.rate
    drop = rate in DROP_RATES
    if rate not in KNOWN_RATES:
        notes.add("The frame rate was rounded to whole frames for timecode.")
    base = hour(rate, drop)

    def tc(n: int) -> str:
        return frames_to_tc(n, rate, drop)

    sequence_notes(s, notes, WHERE)
    if (s.width, s.height) != (1920, 1080) or s.sound_rate != 48000:
        notes.add("Picture size and sound rate are not part of an EDL.")
    events: list[tuple[int, int, list[str], list[str]]] = []  # record in and out, the lines, the comments
    number, counts = 0, {seq.VIDEO: 0, seq.SOUND: 0}
    for t in s.tracks:
        counts[t.kind] += 1
        n = counts[t.kind]
        code = ("V" if t.kind == seq.VIDEO else "A") + (str(n) if n > 1 else "")
        if t.hidden:
            notes.add("Tracks that are hidden or muted were left out.")
            continue
        if any(c.kind == seq.SEQUENCE for c in t.clips):
            notes.add("Nested sequences are not part of an EDL.")
        clips = [c for c in t.clips if c.kind in CARRIED]
        by_id = {c.id: c for c in clips}
        into = {j.right: j for j in t.joins if j.left in by_id and j.right in by_id}
        out_of = {j.left: j for j in t.joins if j.left in by_id and j.right in by_id}
        done: dict[int, tuple[str, int]] = {}  # a written clip's reel and the point in its file where it ended
        for c in clips:
            lost(c, notes, WHERE)
            if c.group:
                notes.add("Links between picture and sound are not part of an EDL.")
            if not is_constant(c):
                notes.add("A speed that changes over time is written as one speed.")
            speed = speed_of(c, rate)
            tin = into.get(c.id)
            tin = tin if tin and by_id[tin.left].end == c.at and tin.left in done else None
            tout = out_of.get(c.id)
            tout = tout if tout and by_id[tout.right].at == c.end else None
            for j in (tin, tout):
                if j and j.kind not in ("dissolve", "wipe"):
                    notes.add(f'The transition "{j.kind}" is written as a dissolve.')
            if tin and tin.before:
                notes.add("A transition that is centred on a cut is written as starting at its first frame.")
            before = tin.before if tin else 0
            length = c.length + before - (tout.before if tout else 0)
            f0 = round(first_seconds(c, rate) * rate - before * speed)
            n_src = max(1, round(length * abs(speed)))
            s_in, s_out = (f0, f0 + n_src) if speed >= 0 else (f0 + 1 - n_src, f0 + 1)
            rec_in = base + c.at - before
            if length <= 0 or s_in < 0:
                notes.add("A clip that starts before the start of its file, or has no length left, was left out.")
                continue
            reel = _reel(c.source)
            lines: list[str] = []
            names: list[str] = []
            try:
                if tin:
                    prev_reel, point = done[tin.left]
                    lines.append(f"{number + 1:03d}  {prev_reel:<8} {code:<5} {'C':<4} {'':<3} {tc(point)} {tc(point)} {tc(rec_in)} {tc(rec_in)}")
                    cols = f"{'W001' if tin.kind == 'wipe' else 'D':<4} {tin.before + tin.after:03d}"
                    if by_id[tin.left].name:
                        names.append(f"* FROM CLIP NAME: {_line(by_id[tin.left].name)}")
                    if c.name:
                        names.append(f"* TO CLIP NAME: {_line(c.name)}")
                    if tin.kind == "wipe":
                        names.append(f"* WIPE ANGLE: {tin.angle}")
                else:
                    cols = f"{'C':<4} {'':<3}"
                    if c.name:
                        names.append(f"* FROM CLIP NAME: {_line(c.name)}")
                lines.append(f"{number + 1:03d}  {reel:<8} {code:<5} {cols} {tc(s_in)} {tc(s_out)} {tc(rec_in)} {tc(rec_in + length)}")
                if speed != 1:
                    lines.append(f"M2   {reel:<8} {_fps(float(speed * rate))} {tc(f0)}")
            except ValueError as e:
                notes.add(str(e))
                continue
            number += 1
            done[c.id] = (reel, s_out if speed >= 0 else s_in)
            if c.source:
                names.append(f"* SOURCE FILE: {check_path(c.source)}")
            if c.off:
                names.append("* CLIP DISABLED: TRUE")
            events.append((rec_in, rec_in + length, lines, names))
    for m in s.markers:
        at = base + m.at
        home = next((e for e in events if e[0] <= at < e[1]), None)
        if home is None:
            notes.add("Markers that are not over a clip were left out.")
        else:
            home[3].append(f"* LOC: {tc(at)} {colour_name(m.colour):<7} {_line(m.text)}".rstrip())
    out = [f"TITLE: {_line(s.name)}", "FCM: DROP FRAME" if drop else "FCM: NON-DROP FRAME",
           f"* TIMELINE RATE: {rate.numerator}/{rate.denominator}", ""]
    for _, _, lines, names in events:
        out += lines + names
    return "\n".join(out) + "\n"


# ---- reading

def _guess_rate(text: str, drop: bool, notes: Notes) -> Fraction:
    most = max((int(m[-2:]) for m in re.findall(TC_PATTERN, text)), default=0)
    if drop:
        r = Fraction(60000, 1001) if most >= 30 else Fraction(30000, 1001)
    else:
        r = next((Fraction(x) for x in (24, 25, 30, 50, 60) if x > most), Fraction(60))
    notes.add(f"The frame rate isn't in the file, so {float(r):.5g} was assumed from its timecodes.")
    return r


def read(text: str, notes: Notes) -> Project:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if len(lines) > MAX_LINES:
        raise ValueError("This EDL has too many lines.")
    name, drop, file_rate = "", None, None
    recs: list[dict] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if len(line) > 4300:
            raise ValueError("A line of this EDL is too long.")
        up = line.upper()
        m = _EVENT.match(line)
        if up.startswith("TITLE:"):
            name = line[6:].strip()
        elif up.startswith("FCM:"):
            drop = up[4:].strip().startswith("DROP")
        elif m:
            if len(recs) >= MAX_CLIPS * 2:
                raise ValueError("This EDL has too many events.")
            recs.append({"num": m[1], "reel": m[2], "track": m[3], "type": m[4], "wipe": m[5], "dur": int(m[6]) if m[6] else None,
                         "tcs": re.findall(TC_PATTERN, m[7]), "c": {}, "loc": [], "m2": None})
        elif up.startswith("M2"):
            m2 = _M2.match(line)
            if not m2 or not recs:
                raise ValueError(f"This speed line isn't one: {line[:40]!r}")
            recs[-1]["m2"] = (float(m2[2]), m2[3])
        elif line.startswith("*"):
            c = _COMMENT.match(line)
            if not c:
                continue
            key = c[1].upper()
            if key == "TIMELINE RATE":
                r = re.match(r"^(\d{1,9})(?:/(\d{1,9}))?$", c[2])
                if r and int(r[2] or 1) and 1 <= Fraction(int(r[1]), int(r[2] or 1)) <= 1000:
                    file_rate = Fraction(int(r[1]), int(r[2] or 1))
            elif recs and key == "LOC":
                recs[-1]["loc"].append(c[2])
            elif recs:
                recs[-1]["c"][key] = c[2]
        elif up.startswith(_QUIET):
            continue
        else:
            raise ValueError(f"This line isn't part of an EDL: {line[:40]!r}")
    if drop is None:
        drop = any(";" in r["tcs"][0] for r in recs)
    rate = file_rate or _guess_rate(text, drop, notes)
    base = hour(rate, drop)
    per_track: dict[str, list[dict]] = {}
    i = 0
    while i < len(recs):
        r, nxt = recs[i], recs[i + 1] if i + 1 < len(recs) else None
        pair = (r["type"] == "C" and r["tcs"][0] == r["tcs"][1] and r["tcs"][2] == r["tcs"][3] and nxt is not None
                and nxt["num"] == r["num"] and nxt["type"] in "DW" and nxt["track"] == r["track"])
        frm = None
        if pair:
            frm, r = r, nxt
            i += 1
        elif r["type"] != "C":
            notes.add("A dissolve or wipe with no cut line before it was read as a cut.")
        i += 1
        src_in, src_out, rec_in, rec_out = (tc_to_frames(x, rate, drop) for x in r["tcs"])
        n_rec, n_src = rec_out - rec_in, src_out - src_in
        if n_rec <= 0 or n_src <= 0:
            raise ValueError(f"Event {r['num'][:9]} has no frames.")
        if max(src_out, rec_out) > MAX_FRAMES:
            raise ValueError("A time in this EDL is past the longest a project can be.")
        speed, first = Fraction(n_src, n_rec), src_in
        if r["m2"]:
            fps, at = r["m2"]
            speed, first = Fraction(speed_from(fps / float(rate))), tc_to_frames(at, rate, drop)
        if not r["m2"] and speed != 1:
            notes.add("A clip whose source and record lengths differ was read as a speed change.")
        trans = None
        if frm is not None:
            if r["dur"] is None:
                raise ValueError(f"Event {r['num'][:9]} is a dissolve with no length.")
            trans = ("wipe" if r["type"] == "W" else "dissolve", r["dur"], float(r["c"].get("WIPE ANGLE", 0) or 0)
                     if _isnum(r["c"].get("WIPE ANGLE", "0")) else 0.0, frm["c"].get("FROM CLIP NAME", ""))
        rec_c = r["c"]
        per_track.setdefault(r["track"], []).append(
            {"at": rec_in, "length": n_rec, "source": check_path(rec_c.get("SOURCE FILE") or r["reel"]),
             "start": float(Fraction(first) / rate), "speed": float(speed), "name": rec_c.get("TO CLIP NAME" if trans else "FROM CLIP NAME", ""),
             "off": rec_c.get("CLIP DISABLED", "").upper() == "TRUE", "trans": trans, "loc": r["loc"]})
    firsts = [min(e["at"] for e in v) for v in per_track.values()]
    offset = base if firsts and min(firsts) >= base else 0
    tracks: list[Track] = []
    for code, rows in sorted(per_track.items(), key=lambda kv: not kv[0].upper().startswith("V")):
        rows = sorted(rows, key=lambda e: e["at"])
        clips: list[Clip] = []
        joins: list[Join] = []
        for row in rows:
            if clips and row["at"] - offset < clips[-1].end:
                raise ValueError(f"Events on track {code[:9]} overlap or are out of order.")
            c = Clip(row["at"] - offset, row["length"], source=row["source"], start=row["start"], speed=row["speed"], name=row["name"],
                     off=row["off"])
            if row["trans"]:
                kind, dur, angle, from_name = row["trans"]
                if not clips or clips[-1].end != c.at:
                    notes.add("A dissolve or wipe with no clip just before it was read as a cut.")
                else:
                    if dur > c.length:
                        raise ValueError("A dissolve is longer than its clip.")
                    if not clips[-1].name:
                        clips[-1] = replace(clips[-1], name=from_name)
                    joins.append(Join(clips[-1].id, c.id, 0, dur, kind, angle))
            clips.append(c)
        tracks.append(Track(seq.VIDEO if code.upper().startswith("V") else seq.SOUND, code, tuple(clips), tuple(joins)))
    markers = []
    for rows in per_track.values():
        for row in rows:
            for loc in row["loc"]:
                m = _LOC.match(loc)
                if m and (at := tc_to_frames(m[1], rate, drop) - offset) >= 0:
                    markers.append(Marker(at, m[3], COLOURS.get(m[2].upper(), COLOURS["YELLOW"])))
    kw = {"name": name} if name else {}
    sequence = Sequence(rate=rate, tracks=tuple(tracks), markers=tuple(sorted(markers, key=lambda k: k.at)), **kw)
    return Project((sequence,), sequence.id)


def _isnum(x: str) -> bool:
    return bool(re.match(r"^-?\d{1,6}(\.\d{1,6})?$", x))
