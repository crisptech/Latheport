"""Edits of several clips at once, as the timeline's hand makes them: a picture and its sound, or whatever is selected, move
by the same number of frames, as far as every one of them can."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import replace
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Any

from . import sequence as seq


def with_track(s: seq.Sequence, tid: int, **what: Any) -> seq.Sequence:
    return replace(s, tracks=tuple(replace(t, **what) if t.id == tid else t for t in s.tracks))


def moved(s: seq.Sequence, ids: set[int], by: int, down: int = 0, kind: str = seq.VIDEO, insert: bool = False) -> seq.Sequence:
    """Moves clips `by` frames; those of one kind also `down` so many tracks. `insert`: what is there makes room."""
    mine = {c.id for t, c in s.clips() if c.id in ids and t.kind == kind} if down else set()
    if not insert:
        if down and ids - mine:
            by = max(by, -min(c.at for _, c in s.clips() if c.id in ids))  # both moves stop where the first clip gets to 0
            s = seq.move(s, ids - mine, by)
            return seq.move(s, mine, by, down)
        return seq.move(s, ids, by, down)
    picked: dict[int, list[seq.Clip]] = {}
    tracks = {k: [t.id for t in s.tracks if t.kind == k] for k in (seq.VIDEO, seq.SOUND)}
    for t, c in s.clips():
        if c.id in ids:
            if t.locked:
                raise seq.CantDo("A locked track can't be changed.")
            row = tracks[t.kind].index(t.id) + (down if c.id in mine else 0)
            if not 0 <= row < len(tracks[t.kind]):
                raise seq.CantDo("There is no track there.")
            picked.setdefault(tracks[t.kind][row], []).append(c)
    if not picked:
        return s
    joins = [j for t in s.tracks for j in t.joins if j.left in ids and j.right in ids]
    first = min(c.at for cs in picked.values() for c in cs)
    last = max(c.end for cs in picked.values() for c in cs)
    by = max(by, -first)
    s = seq.open_up(seq.remove(s, ids), first + by, last - first)
    for tid, cs in picked.items():
        s = seq.put(s, tid, [replace(c, at=c.at + by) for c in cs])
        for j in joins:
            t = s.track(tid)
            if t.find(j.left):
                s = with_track(s, tid, joins=(*t.joins, j))
    return s


def trimmed(s: seq.Sequence, own: Iterable[int], cid: int, left: bool, by: int, ripple: bool = False) -> seq.Sequence:
    """Trims a clip and those of `own` that begin (or end) where it does. `ripple`: what comes after moves along, once for all."""
    c = (s.find(cid) or seq._none())[1]
    same = [k.id for _, k in s.clips() if k.id in set(own) | {cid} and (k.at == c.at if left else k.end == c.end)]
    by = min((seq.trim(s, i, left, by, ripple)[1] for i in same), key=abs)
    if by == 0:
        return s
    faded = {i: f for i in same if (f := seq.fades(*s.find(i))) and any(f)}
    if not ripple:
        for i in same:
            s = seq.trim(s, i, left, by)[0]
        return _faded(s, faded)
    was = {t.id: t for t in s.tracks}
    longer, n = (by < 0 if left else by > 0), abs(by)
    if longer:
        s = seq.open_up(s, c.end, n)
    for i in same:
        t, k = s.find(i)
        if left:
            new = replace(k.part(k.at + by, k.end), at=k.at)
        else:
            new = k.part(k.at, k.end + by)
        s = with_track(s, t.id, clips=tuple(new if x.id == i else x for x in t.clips))
    if not longer:
        s = seq.close_gap(s, c.end - n, c.end)
    for t in s.tracks:
        if was[t.id].joins and not t.locked:
            s = seq._joined(s, was[t.id])
    return _faded(s, faded)


def _faded(s: seq.Sequence, how: dict[int, tuple[int, int]]) -> seq.Sequence:
    """The fades clips had, at the ends they have now."""
    for i, (first, last) in how.items():
        t, _ = s.find(i)
        name, none = seq._fading(t)
        s = seq.change(s, [i], lambda c: c.with_setting(name, next(k.value for k in c.setting(name) if k.value != none)))  # noqa: B023 - used at once
        s = seq.fade(s, i, first, last)
    return s


def rolled(s: seq.Sequence, own: Iterable[int], cut: int, by: int) -> seq.Sequence:
    """Moves the cut at a frame on the tracks of these clips."""
    own = set(own)
    lefts = [a.id for t in s.tracks if any(c.id in own for c in t.clips)
             for a, b in zip(t.clips, t.clips[1:], strict=False) if a.end == b.at == cut]
    if not lefts:
        raise seq.CantDo("There is no cut there.")
    return each(s, lefts, seq.roll, by)


def each(s: seq.Sequence, ids: Iterable[int], edit: Callable, by: int) -> seq.Sequence:
    """slip, slide or roll for each of them, by what all of them allow."""
    ids = list(ids)
    by = min((edit(s, i, by)[1] for i in ids), key=abs, default=0)
    for i in ids:
        s = edit(s, i, by)[0]
    return s


def side_by_side(s: seq.Sequence, tid: int, video: list[seq.Clip], sound: list[seq.Clip]) -> seq.Sequence:
    """Puts a picture and its sound on tracks of the same number: those of the track asked for, or the first that aren't locked."""
    t = s.track(tid)
    kinds = {k: [x for x in s.tracks if x.kind == k] for k in (seq.VIDEO, seq.SOUND)}
    if t is None or t.locked:
        row = next((k for k, x in enumerate(kinds[seq.VIDEO if video else seq.SOUND]) if not x.locked), 0)
    else:
        row = kinds[t.kind].index(t)
    for kind, clips in ((seq.VIDEO, video), (seq.SOUND, sound)):
        if not clips:
            continue
        while sum(x.kind == kind for x in s.tracks) <= row:
            s = seq.add_track(s, kind)
        s = seq.put(s, [x for x in s.tracks if x.kind == kind][row].id, clips)
    return s


def sped(s: seq.Sequence, ids: Iterable[int], speed: float) -> seq.Sequence:
    """Another speed for clips, with what comes after them moved along once for those that begin and end together."""
    ids = list(ids)
    where: dict[tuple[int, int], list[int]] = {}
    for i in ids:
        t, c = s.find(i) or seq._none()
        seq._editable(s, t.id)
        where.setdefault((c.at, c.end), []).append(i)
    was = {t.id: t for t in s.tracks}
    for (a, b), same in sorted(where.items(), reverse=True):
        alone = {i: seq.set_speed(seq.Sequence(rate=s.rate, tracks=(seq.Track(clips=(s.find(i)[1],)),)), i, speed).tracks[0].clips[0] for i in same}
        n = max(c.length for c in alone.values())
        if n > b - a:
            s = seq.open_up(s, b, n - (b - a))
        for i, c in alone.items():
            t, old = s.find(i)
            s = seq._swap(s, t, old, c)
        if n < b - a:
            s = seq.close_gap(s, a + n, b)
    for t in s.tracks:
        if was[t.id].joins and not t.locked:
            s = seq._joined(s, was[t.id])
    return s


def cut_at(s: seq.Sequence, ids: Iterable[int], frames: Iterable[int]) -> seq.Sequence:
    """Cuts these clips, and what is grouped with them, at every one of the frames."""
    only = seq.together(s, ids)
    if not only:  # no clips, where `seq.cut` would take it for all of them
        return s
    for f in sorted(frames, reverse=True):  # from the end: the left half keeps its number
        s = seq.cut(s, f, only)
    return s


def without(s: seq.Sequence, spans: Iterable[tuple[int, int]]) -> seq.Sequence:
    """Takes these stretches out of every track that isn't locked, and closes the gaps. A title, colour or picture that goes
    on after one stays one clip."""
    old = {c.id for _, c in s.clips()}
    for a, b in sorted(spans, reverse=True):
        if a >= b:
            continue
        s = seq.cut(seq.cut(s, b), a)
        inside = {c.id for t, c in s.clips() if not t.locked and c.at >= a and c.end <= b}
        s = seq._put(s, *(seq._tidy(t, (c for c in t.clips if c.id not in inside)) for t in s.tracks if not t.locked))
        s = seq.close_gap(s, a, b)
    return seq._put(s, *(_mended(t, old) for t in s.tracks if not t.locked))


def _mended(t: seq.Track, old: set[int]) -> seq.Track:
    """The track with the halves of a still clip joined again: the right one has a new number."""
    out: list[seq.Clip] = []
    joins = list(t.joins)
    for c in t.clips:
        was = out[-1] if out else None
        if was and c.id not in old and c.at == was.end and c.kind not in (seq.FILE, seq.SEQUENCE) and not any(isinstance(v, tuple) for _, v in c.settings) and \
                (c.kind, c.source, c.data, c.settings, c.off) == (was.kind, was.source, was.data, was.settings, was.off):
            out[-1] = replace(was, length=was.length + c.length)
            joins = [replace(j, left=was.id) if j.left == c.id else j for j in joins]
        else:
            out.append(c)
    return seq._tidy(t, out, joins) if len(out) < len(t.clips) else t


def nested(p: seq.Project, s: seq.Sequence, ids: set[int], name: str) -> tuple[seq.Project, set[int]]:
    """Makes a sequence of clips and puts it in their place, its picture on the lowest of their video tracks and its sound on
    the first of their sound tracks. Gives the project and the new clips' ids."""
    picked = [(t, c) for t, c in s.clips() if c.id in ids]
    if not picked:
        raise seq.CantDo("Choose the clips first.")
    if any(t.locked for t, _ in picked):
        raise seq.CantDo("A locked track can't be changed.")
    a, b = min(c.at for _, c in picked), max(c.end for _, c in picked)
    inner = replace(seq.Sequence(name, s.width, s.height, s.rate, sound_rate=s.sound_rate), tracks=tuple(
        replace(t, id=seq.new_id(), clips=tuple(replace(c, at=c.at - a) for c in t.clips if c.id in ids), locked=False, solo=False,
                joins=tuple(j for j in t.joins if j.left in ids and j.right in ids)) for t in s.tracks if any(u.id == t.id for u, _ in picked)))
    for kind in (seq.VIDEO, seq.SOUND):
        if not any(t.kind == kind for t in inner.tracks):
            inner = seq.add_track(inner, kind)
    out, new, group = seq.remove(s, ids), set(), seq.new_id()
    for kind in (seq.VIDEO, seq.SOUND):
        t = next((t for t in s.tracks if t.kind == kind and any(u.id == t.id for u, _ in picked)), None)
        if t is None:
            continue
        free = [x for x in out.track(t.id).clips if x.at < b and x.end > a]
        c = seq.Clip(a, b - a, seq.SEQUENCE, str(inner.id), total=b - a, name=name, group=group)
        if free:  # something that isn't chosen lies between: it stays, on this track, and the new clip goes on one of its own
            out = seq.add_track(out, kind)
            t = [x for x in out.tracks if x.kind == kind][-1]
        out = seq.put(out, t.id, [c])
        new.add(c.id)
    return replace(p.with_sequence(out), sequences=(*(out if x.id == out.id else x for x in p.sequences), inner)), new


def cameras(p: seq.Project, s: seq.Sequence, shots: list[tuple[Any, float]], name: str) -> tuple[seq.Project, seq.Clip, seq.Clip | None]:
    """Files that show one event as one sequence, a track each: `shots` are (what the file is, the second it began). Gives
    the project, and the clips that show the first camera and play the first sound there is."""
    first = min(t for _, t in shots)
    inner = replace(seq.Sequence(name, s.width, s.height, s.rate, sound_rate=s.sound_rate), tracks=())
    tracks: list[seq.Track] = []
    for k, (a, t) in enumerate(shots):
        t -= first
        at = math.ceil(t * s.rate - Fraction(1, 1000))
        start = max(0.0, float(at / s.rate) - t)  # less than a frame: the sound fits to the sample
        n = max(1, int((Fraction(a.seconds) - Fraction(start)) * s.rate + Fraction(1, 20)))
        c = seq.Clip(at, n, seq.FILE, a.path, start=start, total=n, name=Path(a.path).name, group=seq.new_id())
        for kind, there in ((seq.VIDEO, a.width), (seq.SOUND, a.sounds)):
            if there:
                tracks.append(seq.Track(kind, f"{'Camera' if kind == seq.VIDEO else 'Sound'} {k + 1}", (replace(c, id=seq.new_id()),)))
    inner = replace(inner, tracks=tuple(sorted(tracks, key=lambda t: t.kind != seq.VIDEO)))
    video, sound = (next((t for t in inner.tracks if t.kind == kind), None) for kind in (seq.VIDEO, seq.SOUND))
    n = inner.end
    one = seq.Clip(0, n, seq.SEQUENCE, str(inner.id), total=n, name=name, group=seq.new_id())
    return (replace(p, sequences=(*p.sequences, inner)), _shows(one, video) if video else one,
            replace(one, id=seq.new_id()).with_data(camera=sound.id) if sound else None)


def _shows(c: seq.Clip, cam: seq.Track) -> seq.Clip:
    return replace(c.with_data(camera=cam.id), name=cam.name)


def switched(p: seq.Project, s: seq.Sequence, frame: int, k: int) -> seq.Sequence:
    """From this frame on, up to the next cut, the clip with several cameras shows the k-th (from 0). The sound goes on."""
    for t in reversed([t for t in s.tracks if t.kind == seq.VIDEO and not t.hidden]):
        c = t.at(frame)
        there = angles(p, c)
        if not there:
            continue
        if k >= len(there):
            raise seq.CantDo(f"There are only {len(there)} cameras.")
        if c.get("camera") == there[k].id:
            return s
        if c.at < frame:
            s = seq.cut(s, frame, {c.id})
        return seq.change(s, [s.track(t.id).at(frame).id], partial(_shows, cam=there[k]))
    raise seq.CantDo("There is no clip with several cameras here.")


def angles(p: seq.Project, c: seq.Clip | None) -> list[seq.Track]:
    """The cameras a clip can show."""
    inner = p.find(int(c.source)) if c is not None and c.kind == seq.SEQUENCE and c.get("camera") else None
    return [t for t in inner.tracks if t.kind == seq.VIDEO] if inner else []


def side_by_side_view(p: seq.Project, s: seq.Sequence, frame: int) -> tuple[seq.Sequence, list[seq.Track]]:
    """The sequence with every camera of the clip at a frame shown at once, in a grid; and the cameras."""
    for t in reversed([t for t in s.tracks if t.kind == seq.VIDEO and not t.hidden]):
        c = t.at(frame)
        there = angles(p, c)
        if there:
            side = math.ceil(math.sqrt(len(there)))
            tracks = []
            for k, cam in enumerate(there):
                x = replace(c.part(max(0, c.at - c.skip), c.at - c.skip + c.total), id=-1 - k, settings=(), blend="normal", look="", curves=(), key=None, mask="", data=(("camera", cam.id),))
                for n, v in (("scale", 100 / side * 0.985), ("x", ((k % side + 0.5) / side - 0.5) * s.width), ("y", ((k // side + 0.5) / side - 0.5) * s.height)):
                    x = x.with_setting(n, v)
                tracks.append(seq.Track(seq.VIDEO, cam.name, (x,), id=-100 - k))
            return replace(s, tracks=(*tracks, *(t for t in s.tracks if t.kind == seq.SOUND))), there
    return s, []


def dressed(c: seq.Clip, like: seq.Clip) -> seq.Clip:
    """The clip with another's settings. Keys keep their distance from the clip's first frame."""
    def moved(v: seq.Value) -> seq.Value:
        return tuple(replace(k, at=k.at - like.skip + c.skip) for k in v) if isinstance(v, tuple) else v
    return replace(c, settings=tuple((n, moved(v)) for n, v in like.settings), blend=like.blend, look=like.look, curves=like.curves, key=like.key,
                   mask=like.mask, mask_turned=like.mask_turned).with_data(only=like.get("only"))


def relinked(p: seq.Project, where: dict[str, str]) -> seq.Project:
    """The project with other files in the place of some."""
    def one(c: seq.Clip) -> seq.Clip:
        return replace(c, source=where[c.source]) if c.kind in (seq.FILE, seq.STILL) and c.source in where else c
    return replace(p, files=tuple(dict.fromkeys(where.get(f, f) for f in p.files)), sequences=tuple(
        replace(s, tracks=tuple(replace(t, clips=tuple(one(c) for c in t.clips)) for t in s.tracks)) for s in p.sequences))


def at_rate(s: seq.Sequence, rate: Any) -> seq.Sequence:
    """The same sequence at another rate: every cut, key and marker at the nearest frame to where it was in time."""
    if rate == s.rate:
        return s
    k = rate / s.rate

    def f(n: int) -> int:
        return round(n * k)

    def keys(v: seq.Value) -> seq.Value:
        return tuple({f(x.at): replace(x, at=f(x.at)) for x in v}.values()) if isinstance(v, tuple) else v

    def one(c: seq.Clip) -> seq.Clip:
        a, b = f(c.at), max(f(c.end), f(c.at) + 1)
        total = max(int(c.total * k), 1) if c.total else 0
        skip = f(c.skip)
        if total:
            skip = max(0, min(skip, total - (b - a)))
            b = min(b, a + total)
        return replace(c, at=a, length=b - a, skip=skip, total=total, speed=keys(c.speed), settings=tuple((n, keys(v)) for n, v in c.settings))

    def track(t: seq.Track) -> seq.Track:
        out: list[seq.Clip] = []
        for c in map(one, t.clips):
            if out and c.at < out[-1].end:  # very short ones at a lower rate
                if c.end <= out[-1].end:
                    continue
                c = c.part(out[-1].end, c.end)
            out.append(c)
        return seq._tidy(t, out, [replace(j, before=f(j.before), after=f(j.after)) for j in t.joins])
    return replace(s, rate=rate, tracks=tuple(track(t) for t in s.tracks), markers=tuple(replace(m, at=f(m.at)) for m in s.markers))
