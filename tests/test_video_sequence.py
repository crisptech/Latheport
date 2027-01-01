"""The video editor's model (latheport/video/sequence.py), checked against a brute-force picture of what is on every
frame of every track.

The oracle turns a sequence into {track index: {frame: (source, content frame)}} using nothing but the clips. Each edit
then has its expected map written here from the map of the state before (for example a cut changes nothing in the map,
a put overwrites exactly its own frames, a ripple trim of the end by n takes n frames out of every unlocked track where
they are empty). Random sequences (3 to 5 tracks, gaps, hidden content before and after, locked tracks, endless kinds,
groups, joins) are checked for the maps, the markers, the distances the trims report and a list of invariants. Plain
examples with numbers worked out by hand follow."""

from __future__ import annotations

import copy
import itertools
import math
import random
from collections import Counter
from dataclasses import FrozenInstanceError, replace
from fractions import Fraction

import pytest

from latheport.video import sequence as sq
from latheport.video.sequence import (
    ADJUST,
    COLOUR,
    ENDLESS,
    FILE,
    HOLD,
    LINEAR,
    SEQUENCE,
    SOUND,
    STILL,
    TITLE,
    VIDEO,
    CantDo,
    Clip,
    Join,
    Key,
    Marker,
    Project,
    Sequence,
    Track,
)

GROUPS = (10**9 + 1, 10**9 + 2, 10**9 + 3)
_names = itertools.count(1)


def fresh() -> str:
    return f"src{next(_names)}"


# ---- random sequences

def mk_clip(rng: random.Random, at: int, ln: int, q: int = 1, kind: str | None = None) -> Clip:
    r = rng.random()
    if kind is None:
        kind = FILE if r < 0.55 else SEQUENCE if r < 0.6 else rng.choice(ENDLESS)
    group = rng.choice((0, 0, 0, *GROUPS))
    speed = rng.choice((1.0, 1.0, -1.0)) if q > 1 else 1.0
    if kind in ENDLESS:
        skip, total = rng.choice((0, 0, 3 * q)), 0
    else:
        skip = rng.choice((0, 0, rng.randrange(1, 9) * q))
        total = skip + ln + rng.choice((0, 0, rng.randrange(1, 9) * q))
        if rng.random() < 0.08:
            total = 0
    return Clip(at, ln, kind, fresh(), skip=skip, total=total, group=group, speed=speed)


def make_seq(rng: random.Random, q: int = 1) -> Sequence:
    nv, ns = rng.choice(((2, 1), (2, 2), (3, 1)))
    tracks = []
    for n, kind in enumerate([VIDEO] * nv + [SOUND] * ns):
        cur = rng.choice((0, 0, rng.randrange(1, 8)))
        clips: list[Clip] = []
        for _ in range(rng.randrange(0, 6)):
            gap = 0 if clips and rng.random() < 0.5 else rng.randrange(1, 6)
            c = mk_clip(rng, cur + gap, rng.randrange(1, 9) * q, q)
            clips.append(c)
            cur = c.end
        joins = []
        for a, b in itertools.pairwise(clips):
            if a.end == b.at and rng.random() < 0.5:
                bef, aft = rng.randrange(0, a.length + 1), rng.randrange(0, b.length + 1)
                joins.append(Join(a.id, b.id, bef, aft or (1 if not bef else 0), rng.choice(("dissolve", "wipe"))))
        tracks.append(Track(kind, f"{kind[0].upper()}{n}", tuple(clips), tuple(joins), locked=rng.random() < 0.2))
    markers = tuple(Marker(rng.randrange(0, 70), f"m{i}") for i in range(rng.randrange(0, 4)))
    return Sequence("random", tracks=tuple(tracks), markers=markers)


# ---- the oracle

Maps = list[dict[int, tuple[str, int]]]


def track_map(t: Track) -> dict[int, tuple[str, int]]:
    out: dict[int, tuple[str, int]] = {}
    for c in t.clips:
        for f in range(c.at, c.end):
            assert f not in out, f"two clips on frame {f}"
            out[f] = (c.source, f - c.at + c.skip)
    return out


def oracle(s: Sequence) -> tuple[Maps, list[tuple[int, str, str]]]:
    return [track_map(t) for t in s.tracks], [(m.at, m.text, m.colour) for m in s.markers]


def m_without(m, a, b):
    return {f: v for f, v in m.items() if not a <= f < b}


def m_add(m, a, b, source, offset):
    """Frames a to b show `source` at content frame f + offset."""
    out = dict(m)
    for f in range(a, b):
        out[f] = (source, f + offset)
    return out


def x_open(maps, marks, s, at, by):
    """Everything from `at` on moves `by` later on every unlocked track; markers too."""
    out = [m if t.locked else {(f if f < at else f + by): v for f, v in m.items()} for t, m in zip(s.tracks, maps)]
    return out, [(a + by if a >= at else a, x, y) for a, x, y in marks]


def x_close(maps, marks, s, a, b):
    """What is after b moves up as far as frames b - n to b are empty on every unlocked track (n at most b - a)."""
    if b <= a:
        return maps, marks
    free = 0
    for n in range(b - a, 0, -1):
        if all(f not in m for t, m in zip(s.tracks, maps) if not t.locked for f in range(b - n, b)):
            free = n
            break
    if not free:
        return maps, marks
    out = [m if t.locked else {(f if f < b else f - free): v for f, v in m.items()} for t, m in zip(s.tracks, maps)]
    return out, [(x - free if x >= b else x, y, z) for x, y, z in marks if not b - free <= x < b]


def nearest(by: int, ok) -> int:
    """The distance asked for, or the closest one to 0 that is allowed."""
    d, step = by, (-1 if by > 0 else 1)
    while d and not ok(d):
        d += step
    return d


def diff_maps(got, exp):
    if len(got) != len(exp):
        return f"{len(got)} tracks, expected {len(exp)}"
    for i, (g, e) in enumerate(zip(got, exp)):
        if g != e:
            bad = sorted(f for f in g.keys() | e.keys() if g.get(f) != e.get(f))
            return f"track {i}: {len(bad)} frames differ, first {bad[0]}: got {g.get(bad[0])}, expected {e.get(bad[0])}"
    return None


# ---- invariants

def check_valid(s: Sequence, unique_joins: bool = True) -> None:
    ids = [s.id]
    for t in s.tracks:
        ids.append(t.id)
        for c in t.clips:
            assert c.length > 0, f"clip {c.id} has length {c.length}"
            assert c.at >= 0, f"clip {c.id} starts at {c.at}"
            if c.kind not in ENDLESS:
                assert c.skip >= 0, f"clip {c.id} shows content before 0 (skip {c.skip})"
                assert not c.total or c.skip + c.length <= c.total, f"clip {c.id} shows content past its end"
            ids.append(c.id)
        for a, b in itertools.pairwise(t.clips):
            assert a.end <= b.at, f"clips {a.id} and {b.id} overlap or are out of order"
        by_id = {c.id: c for c in t.clips}
        for j in t.joins:
            a, b = by_id.get(j.left), by_id.get(j.right)
            assert a is not None and b is not None, "a join over clips that are not on its track"
            assert a.end == b.at, "a join over a cut that does not touch"
            assert j.before >= 0 and j.after >= 0 and j.length > 0
            assert j.before <= a.length and j.after <= b.length, "a join longer than its clips"
        if unique_joins:
            assert len({j.left for j in t.joins}) == len(t.joins) == len({j.right for j in t.joins}), "a cut with two joins"
    assert len(set(ids)) == len(ids), "an id used twice"


def check_joins(s: Sequence, got: Sequence, exempt: frozenset[int] = frozenset(), exempt_left: frozenset[int] = frozenset(),
                may_add: bool = False) -> None:
    """A join stays over a cut while the same last picture of the one clip and the same first picture of the next are still there
    side by side (whatever pieces and ids they are in now), shortened to those pieces; no join comes out of nowhere."""
    for t, t2 in zip(s.tracks, got.tracks):
        old = {c.id: c for c in t.clips}
        for j in t.joins:
            a, b = old[j.left], old[j.right]
            if {a.id, b.id} & exempt or a.id in exempt_left:
                continue
            last, first = (a.source, a.skip + a.length - 1), (b.source, b.skip)
            for x, y in itertools.pairwise(t2.clips):
                if x.end == y.at and (x.source, x.skip + x.length - 1) == last and (y.source, y.skip) == first:
                    want = replace(j, left=x.id, right=y.id, before=min(j.before, x.length), after=min(j.after, y.length))
                    assert want in t2.joins, f"the join over the cut after clip {a.id} was lost or wrong: wanted {want}, have {t2.joins}"
        if not may_add:
            assert {j.right for j in t2.joins} <= {j.right for j in t.joins}, "a join came out of nowhere"


def verify(s, snap, res, joins="kept", exempt=frozenset(), unique_joins=True, exempt_left=frozenset()):
    _, got, maps, marks = res
    if snap is not None:
        assert s == snap, "the sequence given in was changed"
    if got is None:
        return
    check_valid(got, unique_joins)
    gm, gk = oracle(got)
    why = diff_maps(gm, maps)
    assert why is None, why
    assert gk == marks, f"markers {gk}, expected {marks}"
    assert [t.id for t in got.tracks] == [t.id for t in s.tracks]
    for t, t2 in zip(s.tracks, got.tracks):
        if t.locked:
            assert t2 == t, "a locked track was changed"
    if joins == "kept":
        check_joins(s, got, exempt, exempt_left)


def drive(runner, n=250, q=1, **kw):
    labels: Counter = Counter()
    for seed in range(n):
        rng = random.Random(f"{runner.__name__}:{seed}")
        s = make_seq(rng, q)
        snap = copy.deepcopy(s) if seed % 6 == 0 else None
        try:
            res = runner(rng, s)
            if res is None:
                labels["skipped"] += 1
                continue
            labels[res[0]] += 1
            ex = res[4] if len(res) > 4 else {}
            verify(s, snap, res[:4], **{**kw, **ex})
        except AssertionError as e:
            e.add_note(f"{runner.__name__}, seed {seed}")
            raise
    return labels


def pick(rng, s, any_track=False):
    """A clip to work on, mostly from a track that can be edited: (track index, clip)."""
    allc = [(i, c) for i, t in enumerate(s.tracks) for c in t.clips]
    free = [(i, c) for i, c in allc if not s.tracks[i].locked]
    if not allc:
        return None
    return rng.choice(free if free and (rng.random() < 0.85 and not any_track) else allc)


def cantdo(fn, *a, **kw):
    with pytest.raises(CantDo):
        fn(*a, **kw)
    return ("cantdo", None, None, None)


def with_track(s, i, t):
    return replace(s, tracks=tuple(t if k == i else x for k, x in enumerate(s.tracks)))


# ---- runners: each one makes a random call, writes the expected maps and returns (label, got, maps, markers)

def run_cleared(rng, s):
    free = [i for i, t in enumerate(s.tracks) if not t.locked]  # (cleared itself does not look at locks: the edits do)
    if not free:
        return None
    i = rng.choice(free)
    a = rng.randrange(0, 70)
    b = a + rng.randrange(1, 16)
    t = s.tracks[i]
    got_t = sq.cleared(t, a, b)
    maps, marks = oracle(s)
    maps[i] = m_without(maps[i], a, b)
    for c in t.clips:
        if c.at < a < c.end:  # what reaches into the cleared part keeps its id and its start
            assert got_t.find(c.id) is not None and got_t.find(c.id).at == c.at
        if c.at >= a and c.end <= b:
            assert got_t.find(c.id) is None
        if c.at < a and c.end > b:  # a clip cut in two: its join with the next clip goes with the right half
            right = got_t.at(b)
            assert right.id != c.id and len(got_t.clips) >= 2
            assert got_t.find(c.id).end == a
            for j in t.joins:
                if j.left == c.id:
                    assert replace(j, left=right.id, before=min(j.before, right.length)) in got_t.joins
    return "ok", with_track(s, i, got_t), maps, marks


def new_clips(rng, n, start, overlap=False):
    clips, cur = [], start
    for _ in range(n):
        ln = rng.randrange(1, 10)
        at = max(0, cur - (rng.randrange(1, 4) if overlap and rng.random() < 0.4 else 0) + rng.choice((0, 0, 2)))
        clips.append(Clip(at, ln, FILE, fresh(), total=ln + 3, group=rng.choice((0, *GROUPS))))
        cur = at + ln
    return clips


def put_into(m, clips):
    for c in clips:
        m = m_add(m_without(m, c.at, c.end), c.at, c.end, c.source, c.skip - c.at)
    return m


def run_put(rng, s):
    clips = new_clips(rng, rng.randrange(1, 4), rng.randrange(0, 50), overlap=True)
    r = rng.random()
    if r < 0.08:
        return cantdo(sq.put, s, -5, clips)
    i = rng.randrange(len(s.tracks))
    if s.tracks[i].locked:
        return cantdo(sq.put, s, s.tracks[i].id, clips)
    got = sq.put(s, s.tracks[i].id, clips)
    maps, marks = oracle(s)
    maps[i] = put_into(maps[i], clips)
    return "ok", got, maps, marks


def run_open_up(rng, s):
    at, by = rng.randrange(0, 70), rng.randrange(1, 12)
    maps, marks = x_open(*oracle(s), s, at, by)
    got = sq.open_up(s, at, by)
    for t, t2 in zip(s.tracks, got.tracks):
        if not t.locked:  # a clip that is cut keeps its id on the left half; all others keep theirs
            assert {c.id for c in t.clips} <= {c.id for c in t2.clips}
            assert len(t2.clips) == len(t.clips) + sum(c.at < at < c.end for c in t.clips)
            for c in t.clips:
                assert t2.find(c.id).at == (c.at if c.at < at else c.at + by)
    return "ok", got, maps, marks


def run_insert(rng, s):
    clips, cur = [], rng.randrange(0, 50)
    for c in new_clips(rng, rng.randrange(1, 4), cur):
        c = replace(c, at=cur + rng.choice((0, 0, 3)))
        clips.append(c)
        cur = c.end
    i = rng.randrange(len(s.tracks))
    if s.tracks[i].locked:
        return cantdo(sq.insert, s, s.tracks[i].id, clips)
    a = min(c.at for c in clips)
    maps, marks = x_open(*oracle(s), s, a, max(c.end for c in clips) - a)
    maps[i] = put_into(maps[i], clips)
    return "ok", sq.insert(s, s.tracks[i].id, clips), maps, marks


def run_cut(rng, s):
    frame = rng.randrange(0, 80)
    only: set[int] = set()
    if rng.random() < 0.4:
        only = {c.id for _, c in s.clips() if rng.random() < 0.5}
    got = sq.cut(s, frame, only)
    maps, marks = oracle(s)
    old_ids = {c.id for _, c in s.clips()}
    new_groups: dict[int, int] = {}
    for t, t2 in zip(s.tracks, got.tracks):
        c = t.at(frame)
        if t.locked or c is None or c.at == frame or (only and c.id not in only):
            assert t2 == t, "a track that is not cut was changed"
            continue
        left, right = t2.at(frame - 1), t2.at(frame)
        assert (left.id, left.at, left.end) == (c.id, c.at, frame)
        assert (right.at, right.end, right.skip) == (frame, c.end, c.skip + frame - c.at)
        assert right.id not in old_ids and len(t2.clips) == len(t.clips) + 1
        assert left.group == c.group
        if c.group:
            assert right.group != c.group and right.group not in {x.group for _, x in s.clips()}
            assert new_groups.setdefault(c.group, right.group) == right.group
        else:
            assert right.group == 0
        for j in t.joins:  # the cut after the clip belongs to its right half; the one before is shortened
            if j.left == c.id:
                assert replace(j, left=right.id, before=min(j.before, right.length)) in t2.joins
            if j.right == c.id:
                assert replace(j, after=min(j.after, left.length)) in t2.joins
    assert len(set(new_groups.values())) == len(new_groups)
    return "ok", got, maps, marks


def spans_of(s, gone):
    spans: list[list[int]] = []
    for a, b in sorted(gone):
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    return spans


def run_remove(rng, s):
    clips = [c for _, c in s.clips()]
    if not clips:
        return None
    ids = set(rng.sample([c.id for c in clips], min(len(clips), rng.randrange(1, 4))))
    if rng.random() < 0.2:
        ids.add(-77)
    if rng.random() < 0.3:
        ids = sq.together(s, ids)
    close = rng.random() < 0.6
    got = sq.remove(s, ids, close)
    maps, marks = oracle(s)
    gone = []
    for i, t in enumerate(s.tracks):
        for c in t.clips:
            if c.id in ids and not t.locked:
                maps[i] = m_without(maps[i], c.at, c.end)
                gone.append((c.at, c.end))
    if not gone:
        assert got == s
        return "nothing", got, maps, marks
    if close:
        for a, b in reversed(spans_of(s, gone)):
            maps, marks = x_close(maps, marks, s, a, b)
    return "close" if close else "ok", got, maps, marks


def run_close_gap(rng, s):
    a = rng.randrange(0, 60)
    b = a + rng.choice((-2, 0, 1, 3, 5, 8, 12, 20))
    maps, marks = x_close(*oracle(s), s, a, b)
    return "ok", sq.close_gap(s, a, b), maps, marks


def run_move(rng, s):
    clips = [c for t, c in s.clips() if not t.locked or rng.random() < 0.1]
    if not clips:
        return None
    ids = set(rng.sample([c.id for c in clips], min(len(clips), rng.randrange(1, 4))))
    if rng.random() < 0.3:
        ids = sq.together(s, ids)
    by, down, over = rng.randrange(-14, 15), rng.choice((-1, 0, 0, 0, 0, 1)), rng.random() < 0.8
    maps0, marks = oracle(s)
    picked = [(i, c) for i, t in enumerate(s.tracks) for c in t.clips if c.id in ids]
    expected = None  # None: CantDo
    if not any(s.tracks[i].locked for i, _ in picked):
        if not picked:
            assert sq.move(s, ids, by, down, over) == s
            return "nothing", s, maps0, marks
        k = max(by, -min(c.at for _, c in picked))
        rows = {kind: [i for i, t in enumerate(s.tracks) if t.kind == kind] for kind in (VIDEO, SOUND)}
        work = [dict(m) for m in maps0]
        for i, c in picked:
            work[i] = m_without(work[i], c.at, c.end)
        dest = []
        for i, c in picked:
            same = rows[s.tracks[i].kind]
            row = same.index(i) + down
            dest.append((same[row] if 0 <= row < len(same) else None, c))
        if all(d is not None and not s.tracks[d].locked for d, _ in dest):
            expected = work
            for d, c in dest:
                a, b = c.at + k, c.end + k
                if not over and any(f in expected[d] for f in range(a, b)):
                    expected = None
                    break
                expected[d] = m_add(m_without(expected[d], a, b) if over else expected[d], a, b, c.source, c.skip - c.at - k)
    if expected is None:
        return cantdo(sq.move, s, ids, by, down, over)
    got = sq.move(s, ids, by, down, over)
    for t in s.tracks:  # a join goes along if both its clips do, and is gone if only one of them moved
        for j in t.joins:
            if j.left in ids or j.right in ids:
                n = sum(x.left == j.left and x.right == j.right for t2 in got.tracks for x in t2.joins)
                assert (n > 0) == (j.left in ids and j.right in ids), f"join {j.left}/{j.right} found {n} times"
    return "ok", got, expected, marks, {"exempt": frozenset(ids), "unique_joins": False}


def clip_at(t, c):
    i = t.clips.index(c)
    return (t.clips[i - 1] if i else None), (t.clips[i + 1] if i + 1 < len(t.clips) else None)


def run_trim(rng, s):
    pc = pick(rng, s)
    if pc is None:
        return None
    i, c = pc
    t = s.tracks[i]
    left, ripple, by = rng.random() < 0.5, rng.random() < 0.5, rng.randrange(-14, 15)
    if t.locked:
        return cantdo(sq.trim, s, c.id, left, by, ripple)
    prev, nxt = clip_at(t, c)

    def ok(d):
        if left:
            if c.length - d < 1 or (c.kind not in ENDLESS and c.skip + d < 0):
                return False
            return ripple or c.at + d >= (prev.end if prev else 0)
        if c.length + d < 1 or (c.kind not in ENDLESS and c.total and c.skip + c.length + d > c.total):
            return False
        return ripple or not nxt or c.end + d <= nxt.at

    d = nearest(by, ok)
    got, dist = sq.trim(s, c.id, left, by, ripple)
    assert dist == d, f"trim reported {dist}, the real distance is {d}"
    maps, marks = oracle(s)
    off = c.skip - c.at
    if left and not ripple:
        maps[i] = m_add(m_without(maps[i], c.at, c.end), c.at + d, c.end, c.source, off)
    elif left:
        if d > 0:
            maps[i] = m_add(m_without(maps[i], c.at, c.end), c.at, c.end - d, c.source, off + d)
            maps, marks = x_close(maps, marks, s, c.end - d, c.end)
        elif d < 0:
            maps, marks = x_open(maps, marks, s, c.end, -d)
            maps[i] = m_add(m_without(maps[i], c.at, c.end), c.at, c.end - d, c.source, off + d)
    elif d > 0:
        if ripple:
            maps, marks = x_open(maps, marks, s, c.end, d)
        maps[i] = m_add(maps[i], c.end, c.end + d, c.source, off)
    elif d < 0:
        maps[i] = m_without(maps[i], c.end + d, c.end)
        if ripple:
            maps, marks = x_close(maps, marks, s, c.end + d, c.end)
    if d == 0 and not (left and ripple):  # (see test_a_ripple_trim_by_nothing_changes_nothing)
        assert got.tracks == s.tracks and got.markers == s.markers
    # a ripple trim loses the join after the clip: see test_a_ripple_edit_keeps_the_join_after_the_clip
    return ("ok" if d else "zero"), got, maps, marks, {"exempt_left": frozenset({c.id}) if ripple and d else frozenset()}


def run_roll(rng, s):
    pc = pick(rng, s)
    if pc is None:
        return None
    i, a = pc
    t = s.tracks[i]
    by = rng.randrange(-12, 13)
    _, b = clip_at(t, a)
    if t.locked or b is None or b.at != a.end:
        return cantdo(sq.roll, s, a.id, by)

    def ok(d):
        if a.length + d < 1 or b.length - d < 1:
            return False
        if a.kind not in ENDLESS and a.total and a.skip + a.length + d > a.total:
            return False
        return b.kind in ENDLESS or b.skip + d >= 0

    d = nearest(by, ok)
    got, dist = sq.roll(s, a.id, by)
    assert dist == d, f"roll reported {dist}, the real distance is {d}"
    maps, marks = oracle(s)
    for f in range(a.at, b.end):
        maps[i][f] = (a.source, f - a.at + a.skip) if f < a.end + d else (b.source, f - b.at + b.skip)
    return ("ok" if d else "zero"), got, maps, marks


def run_slip(rng, s):
    pc = pick(rng, s)
    if pc is None:
        return None
    i, c = pc
    by = rng.randrange(-12, 13)
    if s.tracks[i].locked:
        return cantdo(sq.slip, s, c.id, by)

    def ok(d):
        return c.kind in ENDLESS or (c.skip + d >= 0 and (not c.total or c.skip + c.length + d <= c.total))

    d = nearest(by, ok)
    got, dist = sq.slip(s, c.id, by)
    assert dist == d, f"slip reported {dist}, the real distance is {d}"
    maps, marks = oracle(s)
    maps[i] = m_add(maps[i], c.at, c.end, c.source, c.skip + d - c.at)
    return ("ok" if d else "zero"), got, maps, marks


def run_slide(rng, s):
    pc = pick(rng, s)
    if pc is None:
        return None
    i, c = pc
    t = s.tracks[i]
    by = rng.randrange(-12, 13)
    if t.locked:
        return cantdo(sq.slide, s, c.id, by)
    prev, nxt = clip_at(t, c)
    a = prev if prev and prev.end == c.at else None
    b = nxt if nxt and nxt.at == c.end else None

    def ok(d):
        if a:
            if a.length + d < 1 or (d > 0 and a.kind not in ENDLESS and a.total and a.skip + a.length + d > a.total):
                return False
        elif c.at + d < (prev.end if prev else 0):
            return False
        if b:
            if b.length - d < 1 or (d < 0 and b.kind not in ENDLESS and b.skip + d < 0):
                return False
        elif nxt and c.end + d > nxt.at:
            return False
        return True

    d = nearest(by, ok)
    got, dist = sq.slide(s, c.id, by)
    assert dist == d, f"slide reported {dist}, the real distance is {d}"
    maps, marks = oracle(s)
    m = maps[i]
    for x in (c, a, b):
        if x:
            m = m_without(m, x.at, x.end)
    m = m_add(m, c.at + d, c.end + d, c.source, c.skip - c.at - d)  # the clip takes its own content along
    if a:
        m = m_add(m, a.at, a.end + d, a.source, a.skip - a.at)
    if b:
        m = m_add(m, b.at + d, b.end, b.source, b.skip - b.at)
    maps[i] = m
    return ("ok" if d else "zero"), got, maps, marks


SPEEDS = (0.25, 0.5, 1.0, 2.0, 4.0, -0.25, -0.5, -1.0, -2.0, -4.0)


def run_set_speed(rng, s):
    pc = pick(rng, s)
    if pc is None:
        return None
    i, c = pc
    t = s.tracks[i]
    ripple = rng.random() < 0.5
    speed = rng.choice(SPEEDS)
    if t.locked:
        return cantdo(sq.set_speed, s, c.id, speed, ripple)
    flip = speed * c.speed < 0
    if flip and not c.total:  # nothing to turn round: stay on the clip's side
        speed, flip = math.copysign(speed, c.speed), False
    k = Fraction(abs(c.speed)) / Fraction(abs(speed))
    length, total = c.length * k, c.total * k
    skip = (c.total - c.skip - c.length) * k if flip else c.skip * k
    assert all(x.denominator == 1 for x in (length, total, skip))
    length, total, skip = int(length), int(total), int(skip)
    _, nxt = clip_at(t, c)
    if not ripple and nxt:
        length = min(length, nxt.at - c.at)
    got = sq.set_speed(s, c.id, speed, ripple)
    new = got.find(c.id)[1]
    assert (new.speed, new.length, new.skip, new.total, new.at) == (speed, length, skip, total, c.at)
    # the same pictures, played at the new speed (and the other way round when it turned)
    for j in range(new.length):
        was = c.at + (c.length - 1 - j / k if flip else j / k)
        assert new.source_time(new.at + j, s.rate) == pytest.approx(c.source_time(was, s.rate), abs=1e-9)
    maps, marks = oracle(s)
    if ripple and length > c.length:
        maps, marks = x_open(maps, marks, s, c.end, length - c.length)
    maps[i] = m_add(m_without(maps[i], c.at, c.end), c.at, c.at + length, c.source, skip - c.at)
    if ripple and length < c.length:
        maps, marks = x_close(maps, marks, s, c.at + length, c.end)
    lost = frozenset({c.id}) if ripple and length != c.length else frozenset()  # (see test_a_ripple_edit_keeps_the_join_after_the_clip)
    return "ok", got, maps, marks, {"exempt_left": lost}


def run_join(rng, s):
    pc = pick(rng, s)
    if pc is None:
        return None
    i, a = pc
    t = s.tracks[i]
    length, kind, angle = rng.choice((0, 1, 2, 3, 5, 30, 31, 60)), rng.choice(("dissolve", "wipe")), rng.choice((0.0, 45.0))
    _, b = clip_at(t, a)
    if t.locked or b is None or b.at != a.end:
        return cantdo(sq.join, s, a.id, kind, length, angle)
    n = length or 30
    new = Join(a.id, b.id, min(n // 2, a.length), min(n - n // 2, b.length), kind, angle)
    got = sq.join(s, a.id, kind, length, angle)
    expected = [x for x in t.joins if x.left != a.id] + [new]
    assert sorted(got.tracks[i].joins, key=lambda x: x.left) == sorted(expected, key=lambda x: x.left)
    maps, marks = oracle(s)
    return "ok", got, maps, marks, {"joins": "free"}


def run_unjoin(rng, s):
    joined = [(i, j) for i, t in enumerate(s.tracks) if not t.locked for j in t.joins]
    if not joined:
        return None
    i, j = rng.choice(joined)
    got = sq.unjoin(s, j.left)
    assert got.tracks[i].joins == tuple(x for x in s.tracks[i].joins if x.left != j.left)
    assert got.tracks[i].clips == s.tracks[i].clips
    maps, marks = oracle(s)
    return "ok", got, maps, marks, {"exempt": frozenset({j.left, j.right})}


def run_change(rng, s):
    clips = [c for _, c in s.clips()]
    if not clips:
        return None
    ids = {c.id for c in clips if rng.random() < 0.4}

    def how(c):
        return c.with_setting("opacity", 25.0)

    got = sq.change(s, ids, how)
    for t, t2 in zip(s.tracks, got.tracks):
        want = tuple(how(c) if c.id in ids and not t.locked else c for c in t.clips)
        assert t2.clips == want and t2.joins == t.joins
    maps, marks = oracle(s)
    return "ok", got, maps, marks


def run_tracks(rng, s):
    r = rng.random()
    maps, marks = oracle(s)
    if r < 0.4:
        kind = rng.choice((VIDEO, SOUND))
        got = sq.add_track(s, kind)
        same = [t for t in s.tracks if t.kind == kind]
        want = [t.id for t in s.tracks if t.kind == VIDEO] + ([None] if kind == VIDEO else []) + [t.id for t in s.tracks if t.kind == SOUND]
        want += [None] if kind == SOUND else []
        assert [t.id if t.id in want else None for t in got.tracks] == want
        new = next(t for t in got.tracks if t.id not in {x.id for x in s.tracks})
        assert (new.kind, new.name, new.clips, new.joins, new.locked) == (kind, f"{'Video' if kind == VIDEO else 'Sound'} {len(same) + 1}", (), (), False)
        k = got.tracks.index(new)
        maps.insert(k, {})
        got_ids = [t.id for t in got.tracks]
        assert got_ids == [t.id for t in got.tracks if t.kind == VIDEO] + [t.id for t in got.tracks if t.kind == SOUND]
        gm, gk = oracle(got)
        assert gm == maps and gk == marks
        check_valid(got)
        for t in s.tracks:
            assert got.track(t.id) == t
        return "add", None, None, None
    t = rng.choice(s.tracks)
    n = sum(x.kind == t.kind for x in s.tracks)
    if t.locked or n == 1:
        return cantdo(sq.remove_track, s, t.id)
    got = sq.remove_track(s, t.id)
    k = s.tracks.index(t)
    del maps[k]
    gm, gk = oracle(got)
    assert gm == maps and gk == marks and got.track(t.id) is None
    assert got.tracks == tuple(x for x in s.tracks if x.id != t.id)
    check_valid(got)
    return "remove", None, None, None


@pytest.mark.parametrize("runner, need", [
    (run_cleared, {"ok": 240}),
    (run_put, {"ok": 150, "cantdo": 8}),
    (run_open_up, {"ok": 240}),
    (run_insert, {"ok": 150, "cantdo": 8}),
    (run_cut, {"ok": 240}),
    (run_remove, {"ok": 70, "close": 70, "nothing": 3}),
    (run_close_gap, {"ok": 240}),
    (run_move, {"ok": 110, "cantdo": 15}),
    (run_trim, {"ok": 150, "zero": 5, "cantdo": 5}),
    (run_roll, {"ok": 40, "zero": 5, "cantdo": 40}),
    (run_slip, {"ok": 80, "zero": 5, "cantdo": 5}),
    (run_slide, {"ok": 80, "zero": 5, "cantdo": 5}),
    (run_join, {"ok": 40, "cantdo": 40}),
    (run_unjoin, {"ok": 40}),
    (run_change, {"ok": 150}),
    (run_tracks, {"add": 50, "remove": 30, "cantdo": 10}),
])
def test_random_edits_match_the_brute_force_map(runner, need):
    labels = drive(runner)
    for label, least in need.items():
        assert labels[label] >= least, f"{runner.__name__}: only {labels[label]} runs of kind {label} ({dict(labels)})"


def test_random_speed_changes_match_the_brute_force_map():
    labels = drive(run_set_speed, n=300, q=4)
    assert labels["ok"] >= 150 and labels["cantdo"] >= 10, dict(labels)


def test_a_walk_of_many_edits_keeps_every_invariant():
    """Edits one after the other on one sequence: after each, the invariants hold and locked tracks never change."""
    runners = [run_cleared, run_put, run_open_up, run_insert, run_cut, run_remove, run_close_gap, run_move, run_trim, run_roll, run_slip,
               run_slide, run_join, run_unjoin, run_change]
    done = 0
    for seed in range(60):
        rng = random.Random(f"walk{seed}")
        s = make_seq(rng)
        for step in range(12):
            runner = rng.choice(runners)
            res = runner(rng, s)
            if res is None or res[1] is None:
                continue
            ex = res[4] if len(res) > 4 else {}
            try:
                verify(s, None, res[:4], **ex)
            except AssertionError as e:
                e.add_note(f"walk {seed}, step {step}, {runner.__name__}")
                raise
            s, done = res[1], done + 1
            if runner is run_move:  # (see test_moving_two_joined_clips_keeps_one_join) go on without the doubled joins
                s = replace(s, tracks=tuple(replace(t, joins=tuple(dict.fromkeys(t.joins))) for t in s.tracks))
    assert done > 400


def test_the_value_types_are_frozen():
    s = sq.new_sequence()
    for obj, field_name in ((Clip(0, 5), "at"), (s.tracks[0], "name"), (s, "name"), (Project(), "active"), (Key(0, 1.0), "at"),
                            (Join(1, 2, 3, 4), "before"), (Marker(3), "at")):
        with pytest.raises(FrozenInstanceError):
            setattr(obj, field_name, 7)


def test_edits_leave_the_sequence_given_in_as_it_was():
    for seed in range(40):
        rng = random.Random(f"frozen{seed}")
        s = make_seq(rng)
        snap = copy.deepcopy(s)
        for runner in (run_cut, run_open_up, run_remove, run_close_gap, run_move, run_trim, run_roll, run_slip, run_slide, run_change):
            runner(rng, s)
            assert s == snap


# ---- distances: the real one, limited by content and neighbours, and 0 when nothing is possible

def two_clips(**kw):
    a = Clip(10, 10, FILE, "a", skip=4, total=30)       # 4 frames hidden before, 16 after
    b = Clip(20, 10, FILE, "b", skip=3, total=20, **kw)  # 3 hidden before, 7 after
    t = Track(VIDEO, "V1", (a, b))
    return Sequence("x", tracks=(t, Track(SOUND, "S1"))), a, b


def test_trimming_the_start_stops_at_the_hidden_content_and_at_the_neighbour():
    a = Clip(10, 10, FILE, "a", skip=4, total=30)
    p = Clip(2, 5, FILE, "p", total=5)  # ends at 7: room for 3 frames in front of a
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (p, a)),))
    assert sq.trim(s, a.id, True, -2)[1] == -2
    assert sq.trim(s, a.id, True, -50)[1] == -3  # the neighbour
    s2 = Sequence("x", tracks=(Track(VIDEO, "V1", (a,)),))
    assert sq.trim(s2, a.id, True, -50)[1] == -4  # the content hidden before
    assert sq.trim(s2, a.id, True, 50)[1] == 9  # one frame stays
    s3 = Sequence("x", tracks=(Track(VIDEO, "V1", (replace(a, skip=0),)),))
    assert sq.trim(s3, a.id, True, -5)[1] == 0  # nothing hidden before


def test_trimming_the_end_stops_at_the_hidden_content_and_at_the_neighbour():
    s, a, b = two_clips()
    assert sq.trim(s, b.id, False, 5)[1] == 5
    assert sq.trim(s, b.id, False, 50)[1] == 7  # 7 hidden after
    assert sq.trim(s, a.id, False, 5)[1] == 0  # b starts where a ends
    assert sq.trim(s, b.id, False, -50)[1] == -9
    c = Clip(25, 3, FILE, "c", total=3)
    s2 = Sequence("x", tracks=(Track(VIDEO, "V1", (Clip(10, 10, FILE, "a", total=40), c)),))
    assert sq.trim(s2, s2.tracks[0].clips[0].id, False, 50)[1] == 5  # the gap to c


def test_rolling_slipping_and_sliding_report_what_happened():
    s, a, b = two_clips()
    assert sq.roll(s, a.id, 5)[1] == 5
    assert sq.roll(s, a.id, 50)[1] == 9  # b keeps one frame
    assert sq.roll(s, a.id, -50)[1] == -3  # b has 3 frames hidden before
    assert sq.roll(s, a.id, -2)[1] == -2
    assert sq.slip(s, a.id, 100)[1] == 16
    assert sq.slip(s, a.id, -100)[1] == -4
    assert sq.slip(s, b.id, 3)[1] == 3
    assert sq.slide(s, a.id, -2)[1] == -2
    assert sq.slide(s, a.id, -50)[1] == -3  # b gets longer in front, and has 3 frames hidden there
    assert sq.slide(s, a.id, 50)[1] == 9  # b keeps one frame
    assert sq.slide(s, b.id, 5)[1] == 5
    assert sq.slide(s, b.id, 50)[1] == 16  # a grows by what it has hidden after
    assert sq.slide(s, b.id, -50)[1] == -9  # a keeps one frame


def test_nothing_possible_gives_zero():
    one = Clip(5, 1, FILE, "a", total=1)
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (one,)),))
    assert sq.trim(s, one.id, True, 3)[1] == 0 and sq.trim(s, one.id, False, -3)[1] == 0
    assert sq.trim(s, one.id, True, -2)[1] == 0 and sq.trim(s, one.id, False, 2)[1] == 0  # no hidden content
    assert sq.slip(s, one.id, 4)[1] == 0 and sq.slip(s, one.id, -4)[1] == 0
    assert sq.slide(s, one.id, -9)[1] == -5  # but it can still move to the start
    a, b = Clip(0, 1, FILE, "a", total=1), Clip(1, 1, FILE, "b", total=1)
    s2 = Sequence("x", tracks=(Track(VIDEO, "V1", (a, b)),))
    assert sq.roll(s2, a.id, 3)[1] == 0 and sq.roll(s2, a.id, -3)[1] == 0
    assert sq.slide(s2, a.id, 3)[1] == 0 and sq.slide(s2, b.id, -3)[1] == 0
    assert sq.slide(s2, b.id, 3)[1] == 0 and sq.slide(s2, a.id, -3)[1] == 0  # a has no content hidden after, b none before


# ---- hand worked examples

def test_value_at_before_between_and_after_the_keys():
    v = (Key(10, 20.0), Key(20, 120.0))
    assert sq.value_at(v, -5) == 20.0 and sq.value_at(v, 10) == 20.0
    assert sq.value_at(v, 12) == pytest.approx(40.0) and sq.value_at(v, 15) == pytest.approx(70.0)
    assert sq.value_at(v, 20) == 120.0 and sq.value_at(v, 99) == 120.0
    assert sq.value_at(7.5, 3) == 7.5
    w = (Key(0, 0.0), Key(10, 10.0), Key(20, 0.0))
    assert [sq.value_at(w, f) for f in (5, 10, 15, 17.5)] == pytest.approx([5, 10, 5, 2.5])
    assert sq.value_at((Key(4, 9.0),), 100) == 9.0


def test_value_at_hold_keeps_the_value_until_the_next_key():
    v = (Key(0, 1.0, HOLD), Key(10, 5.0, LINEAR), Key(20, 9.0))
    assert [sq.value_at(v, f) for f in (0, 5, 9.99, 10)] == [1.0, 1.0, 1.0, 5.0]
    assert sq.value_at(v, 15) == pytest.approx(7.0)
    assert sq.value_at((Key(0, 1.0, HOLD),), 50) == 1.0


def bezier_by_sampling(h, x, n=40000):
    """The curve (x(t), y(t)) from (0, 0) to (1, 1) with handles h, read off at x by walking along t."""
    x1, y1, x2, y2 = h
    pts = []
    for k in range(n + 1):
        t = k / n
        pts.append((3 * (1 - t) ** 2 * t * x1 + 3 * (1 - t) * t * t * x2 + t ** 3, 3 * (1 - t) ** 2 * t * y1 + 3 * (1 - t) * t * t * y2 + t ** 3))
    for (xa, ya), (xb, yb) in itertools.pairwise(pts):
        if xa <= x <= xb:
            return ya + (yb - ya) * ((x - xa) / (xb - xa) if xb > xa else 0)
    raise AssertionError("x not on the curve")


def test_the_named_eases_at_their_middle_and_quarters():
    def at(name, frac):
        return sq.value_at((Key(0, 0.0, name), Key(100, 1.0)), 100 * frac)

    assert at("ease", 0.5) == pytest.approx(0.5, abs=1e-6)
    assert at("ease", 0.25) == pytest.approx(0.1291619, abs=1e-5) and at("ease", 0.75) == pytest.approx(0.8708381, abs=1e-5)
    assert at("ease-in", 0.5) == pytest.approx(0.3153568, abs=1e-5)  # slow start: under the straight line
    assert at("ease-out", 0.5) == pytest.approx(0.6846432, abs=1e-5)
    assert at("ease-in", 0.25) == pytest.approx(0.0934647, abs=1e-5) and at("ease-out", 0.75) == pytest.approx(0.9065353, abs=1e-5)
    for name in sq.EASES:
        assert at(name, 0.0) == 0.0 and at(name, 1.0) == 1.0
        assert [at(name, x / 10) for x in range(11)] == sorted(at(name, x / 10) for x in range(11))
    # an ease between 20 and 30 frames, from 50 to 150
    v = (Key(20, 50.0, "ease"), Key(30, 150.0))
    assert sq.value_at(v, 25) == pytest.approx(100.0, abs=1e-4)


@pytest.mark.parametrize("h", [(0.1, 0.8, 0.9, 0.2), (0.25, 0.1, 0.25, 1.0), (0.7, 0.0, 0.3, 1.0), (0.0, 1.0, 1.0, 0.0), (0.2, 1.4, 0.8, -0.4)])
def test_a_custom_bezier_follows_its_parametric_curve(h):
    v = (Key(0, 10.0, h), Key(40, 50.0))
    for f in range(0, 41, 3):
        y = bezier_by_sampling(h, f / 40)
        assert sq.value_at(v, f) == pytest.approx(10.0 + 40.0 * y, abs=2e-4)


def test_with_key_and_without_key():
    assert sq.with_key(5.0, 10, 3.0) == (Key(10, 3.0, LINEAR),)
    v = (Key(0, 0.0, HOLD), Key(10, 1.0, "ease"))
    w = sq.with_key(v, 5, 0.5)
    assert w == (Key(0, 0.0, HOLD), Key(5, 0.5, LINEAR), Key(10, 1.0, "ease"))
    assert sq.with_key(v, 10, 9.0, "ease-in") == (Key(0, 0.0, HOLD), Key(10, 9.0, "ease"))  # the way on keeps
    assert sq.with_key(v, -3, 2.0)[0] == Key(-3, 2.0)
    assert sq.with_key(v, 20, 2.0, HOLD)[-1] == Key(20, 2.0, HOLD)
    assert sq.without_key(w, 5) == v
    assert sq.without_key(w, 6) == w  # no key there
    assert sq.without_key(v, 0) == (Key(10, 1.0, "ease"),)
    assert sq.without_key((Key(7, 3.5),), 7) == 3.5  # the last key goes: a plain number is left
    assert sq.without_key(4.0, 3) == 4.0


def test_source_time_with_a_constant_speed():
    rate = Fraction(30)
    c = Clip(10, 20, start=2.0, skip=5)
    assert c.source_time(10, rate) == pytest.approx(2.0 + 5 / 30) and c.source_time(40, rate) == pytest.approx(2.0 + 35 / 30)
    assert replace(c, speed=2.0).source_time(14, rate) == pytest.approx(2.0 + 9 * 2 / 30)
    assert replace(c, speed=-1.0).source_time(14, rate) == pytest.approx(2.0 - 9 / 30)
    assert replace(c, speed=0.5).source_time(12, rate) == pytest.approx(2.0 + 7 * 0.5 / 30)
    ntsc = Fraction(30000, 1001)
    assert c.source_time(110, ntsc) == pytest.approx(2.0 + 105 * 1001 / 30000)


def numeric_run(speed, c, steps=6000):
    """The integral of the speed over content frames 0 to c, by many small steps."""
    return sum(sq.value_at(speed, (k + 0.5) * c / steps) for k in range(steps)) * c / steps


def test_source_time_with_a_speed_that_changes_matches_the_integral():
    rate = Fraction(30)
    sp = (Key(10, 1.0), Key(20, 3.0))
    c = Clip(0, 100, start=2.0, speed=sp)
    # before the first key: speed 1. between: 1 + 0.2 (f - 10). after: speed 3
    for frame, played in ((5, 5.0), (10, 10.0), (15, 17.5), (20, 30.0), (25, 45.0)):
        assert c.source_time(frame, rate) == pytest.approx(2.0 + played / 30, abs=1e-9)
        assert numeric_run(sp, frame) == pytest.approx(played, abs=1e-3)
    # a start in the middle of the clip adds what was skipped
    assert replace(c, at=100, skip=15).source_time(105, rate) == pytest.approx(2.0 + 30.0 / 30)
    # eases and a backwards run against the numeric integral
    for keys in ((Key(0, 1.0, "ease"), Key(40, 4.0)), (Key(0, 2.0, (0.1, 0.9, 0.9, 0.1)), Key(30, 0.5)), (Key(0, -1.0), Key(20, -3.0, HOLD), Key(30, 1.0))):
        c = Clip(0, 100, start=0.0, speed=keys)
        for frame in (3, 11, 17, 25, 29, 37):
            assert c.source_time(frame, rate) * 30 == pytest.approx(numeric_run(keys, frame), abs=0.05), (keys, frame)
    assert Clip(0, 10, speed=(Key(0, 2.0), Key(10, 2.0))).source_time(7, rate) == pytest.approx(14 / 30)


def test_track_at_finds_the_clip_on_a_frame():
    a, b, c = Clip(10, 10, source="a"), Clip(20, 5, source="b"), Clip(30, 10, source="c")
    t = Track(VIDEO, "V1", (a, b, c))
    got = {f: (t.at(f).source if t.at(f) else None) for f in (-1, 0, 9, 10, 19, 20, 24, 25, 29, 30, 39, 40, 99)}
    assert got == {-1: None, 0: None, 9: None, 10: "a", 19: "a", 20: "b", 24: "b", 25: None, 29: None, 30: "c", 39: "c", 40: None, 99: None}
    assert Track().at(0) is None and t.end == 40 and Track().end == 0
    assert t.find(b.id) is b and t.find(-4) is None


def test_join_at_runs_over_the_cut_and_says_how_far():
    a, b = Clip(0, 10, source="a"), Clip(10, 10, source="b")
    j = Join(a.id, b.id, 4, 6)
    t = Track(VIDEO, "V1", (a, b), (j,))
    assert j.length == 10
    assert t.join_at(5) is None and t.join_at(16) is None
    got = t.join_at(6)
    assert got[:3] == (j, a, b) and got[3] == pytest.approx(0.05)
    assert t.join_at(10)[3] == pytest.approx(0.45)
    assert t.join_at(15)[3] == pytest.approx(0.95)
    assert Track(VIDEO, "V1", (a, b)).join_at(10) is None
    assert Track(VIDEO, "V1", (a,), (j,)).join_at(8) is None  # the other clip is gone
    only_before = Join(a.id, b.id, 2, 0)
    t2 = Track(VIDEO, "V1", (a, b), (only_before,))
    assert t2.join_at(7) is None and t2.join_at(8)[3] == pytest.approx(0.25) and t2.join_at(9)[3] == pytest.approx(0.75) and t2.join_at(10) is None


def speed_clip(**kw):
    base = {"at": 0, "length": 100, "kind": FILE, "source": "f", "skip": 0, "total": 100, "speed": 1.0}
    return Clip(**{**base, **kw})


def test_set_speed_twice_as_fast_halves_everything():
    c = speed_clip(at=100, length=30, skip=10, total=60, start=1.0)
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (c,)),))
    n = sq.set_speed(s, c.id, 2.0).tracks[0].clips[0]
    assert (n.at, n.length, n.skip, n.total, n.speed, n.start) == (100, 15, 5, 30, 2.0, 1.0)
    assert n.id == c.id
    # the same picture is on show: content 10 + 29 frames at 1x is the same second as 5 + 14.5 at 2x
    assert n.source_time(100, Fraction(30)) == c.source_time(100, Fraction(30))
    assert n.source_time(114, Fraction(30)) == pytest.approx(c.source_time(128, Fraction(30)))


def test_set_speed_half_speed_doubles_and_stops_at_the_next_clip():
    c = speed_clip(at=0, length=30, skip=10, total=60)
    nxt = Clip(50, 10, source="n")
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (c, nxt)),))
    n = sq.set_speed(s, c.id, 0.5).tracks[0].clips[0]
    assert (n.length, n.skip, n.total, n.speed) == (50, 20, 120, 0.5)  # 60 wanted, 50 fit
    free = Sequence("x", tracks=(Track(VIDEO, "V1", (c,)),))
    assert sq.set_speed(free, c.id, 0.5).tracks[0].clips[0].length == 60
    # a clip can not be longer than its content: 20 frames at 1x from skip 5 of total 25
    d = speed_clip(length=20, skip=5, total=25)
    s2 = Sequence("x", tracks=(Track(VIDEO, "V1", (d,)),))
    assert sq.set_speed(s2, d.id, 0.5).tracks[0].clips[0].length == 40


def test_set_speed_backwards_shows_the_last_picture_first():
    rate = Fraction(30)
    c = speed_clip(at=7, length=10, skip=4, total=20, start=0.0)
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (c,)),))
    first_before, last_before = c.source_time(7, rate), c.source_time(16, rate)
    n = sq.set_speed(s, c.id, -1.0).tracks[0].clips[0]
    assert (n.at, n.length, n.skip, n.total, n.speed) == (7, 10, 6, 20, -1.0)
    assert n.source_time(7, rate) == pytest.approx(last_before) and n.source_time(16, rate) == pytest.approx(first_before)
    # and back again gives the clip it was
    back = sq.set_speed(replace(s, tracks=(Track(VIDEO, "V1", (n,)),)), c.id, 1.0).tracks[0].clips[0]
    assert (back.length, back.skip, back.total, back.speed) == (10, 4, 20, 1.0)
    assert back.start == pytest.approx(c.start)
    # backwards and twice as fast
    m = sq.set_speed(s, c.id, -2.0).tracks[0].clips[0]
    assert (m.length, m.skip, m.total) == (5, 3, 10)
    assert m.source_time(7, rate) == pytest.approx(last_before) and m.source_time(11, rate) == pytest.approx(c.source_time(8, rate))


def test_set_speed_ripple_moves_what_comes_after():
    c = speed_clip(at=0, length=20, total=20)
    v2 = Clip(15, 10, source="other")
    nxt = Clip(30, 5, source="n")
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (c, nxt)), Track(VIDEO, "V2", (v2,))), markers=(Marker(40),))
    slower = sq.set_speed(s, c.id, 0.5, ripple=True)
    assert slower.tracks[0].clips[0].length == 40 and slower.tracks[0].clips[1].at == 50  # 20 later
    assert [(x.at, x.end) for x in slower.tracks[1].clips] == [(15, 20), (40, 45)]  # the clip on V2 is cut at 20 and its end moves
    assert slower.markers[0].at == 60
    faster = sq.set_speed(s, c.id, 2.0, ripple=True)
    assert faster.tracks[0].clips[0].length == 10
    assert faster.tracks[0].clips[1].at == 30  # V2 holds frames 15 to 25: only 5 can close
    nov2 = sq.set_speed(replace(s, tracks=s.tracks[:1]), c.id, 2.0, ripple=True)
    assert nov2.tracks[0].clips[1].at == 20 and nov2.markers[0].at == 30
    plain = sq.set_speed(s, c.id, 2.0)
    assert plain.tracks[0].clips[0].length == 10 and plain.tracks[0].clips[1].at == 30


def test_set_speed_keyframes_stay_on_their_content_when_the_speed_changes():
    c = speed_clip(length=100, total=100).with_setting("opacity", (Key(10, 0.0), Key(90, 100.0)))
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (c,)),))
    n = sq.set_speed(s, c.id, 2.0).tracks[0].clips[0]
    assert n.setting("opacity") == (Key(5, 0.0), Key(45, 100.0))
    assert n.length == 50 and n.value("opacity", 25) == pytest.approx(50.0)


def test_set_speed_refuses_what_it_can_not_do():
    c = speed_clip()
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (c,)), Track(VIDEO, "Titles", (), locked=True)))
    for bad in (0, 0.001, 150, -101, 0.0099):
        with pytest.raises(CantDo, match="1 % to 10000 %"):
            sq.set_speed(s, c.id, bad)
    assert sq.set_speed(s, c.id, 0.01).tracks[0].clips[0].speed == 0.01
    assert sq.set_speed(s, c.id, 100).tracks[0].clips[0].speed == 100.0
    keyed = replace(c, speed=(Key(0, 1.0), Key(10, 2.0)))
    with pytest.raises(CantDo, match="keyframes"):
        sq.set_speed(replace(s, tracks=(Track(VIDEO, "V1", (keyed,)),)), c.id, 2.0)
    with pytest.raises(CantDo, match="isn't there"):
        sq.set_speed(s, -1, 2.0)


def test_inside_follows_sequences_in_sequences():
    def seq(*sources):
        clips = tuple(Clip(i * 10, 10, SEQUENCE, str(src)) for i, src in enumerate(sources))
        return Sequence("s", tracks=(Track(VIDEO, "V1", clips),))

    a, b, c, d = seq(), seq(), seq(), seq()
    a = replace(seq(b.id, c.id), id=a.id)
    b = replace(seq(d.id), id=b.id)
    p = Project((a, b, c, d))
    assert sq.inside(p, a.id) == {b.id, c.id, d.id}
    assert sq.inside(p, b.id) == {d.id} and sq.inside(p, c.id) == set() and sq.inside(p, 999) == set()
    # a clip that is not a sequence does not count
    plain = Sequence("s", tracks=(Track(VIDEO, "V1", (Clip(0, 5, FILE, str(b.id)),)),))
    assert sq.inside(Project((plain, b)), plain.id) == set()
    # circles end: A has B, B has A; and a sequence with itself
    x, y = seq(), seq()
    x, y = replace(seq(y.id), id=x.id), replace(seq(x.id), id=y.id)
    assert sq.inside(Project((x, y)), x.id) == {x.id, y.id}
    me = seq()
    me = replace(seq(me.id), id=me.id)
    assert sq.inside(Project((me,)), me.id) == {me.id}
    # three deep, with a circle at the bottom
    p1, p2, p3 = seq(), seq(), seq()
    p1, p2, p3 = replace(seq(p2.id), id=p1.id), replace(seq(p3.id), id=p2.id), replace(seq(p2.id), id=p3.id)
    assert sq.inside(Project((p1, p2, p3)), p1.id) == {p2.id, p3.id}


def test_the_messages_say_what_is_not_possible():
    a, b = Clip(0, 10, source="a", total=10), Clip(10, 10, source="b", total=10)
    locked = Track(VIDEO, "Titles", (Clip(30, 5, source="l"),), locked=True)
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (a, b)), Track(VIDEO, "V2"), locked, Track(SOUND, "S1"), Track(SOUND)))

    def msg(fn, *args, **kw):
        with pytest.raises(CantDo) as e:
            fn(*args, **kw)
        return str(e.value)

    assert msg(sq.put, s, -1, [Clip(0, 5)]) == "There is no such track."
    assert msg(sq.put, s, locked.id, [Clip(0, 5)]) == "Titles is locked."
    nameless = Track(VIDEO, "", (), locked=True)
    assert msg(sq.put, Sequence("x", tracks=(nameless,)), nameless.id, [Clip(0, 5)]) == "This track is locked."
    assert msg(sq.insert, s, locked.id, [Clip(0, 5)]) == "Titles is locked."
    assert msg(sq.move, s, [locked.clips[0].id], 1) == "A locked track can't be changed."
    assert msg(sq.move, s, [a.id], 1, -1) == "There is no track there."
    assert msg(sq.move, s, [a.id], 1, 5) == "There is no track there."
    assert msg(sq.move, s, [a.id], 5, 0, False) == "There is already something there."
    assert msg(sq.trim, s, -3, True, 1) == "That clip isn't there any more."
    assert msg(sq.trim, s, locked.clips[0].id, True, 1) == "Titles is locked."
    assert msg(sq.roll, s, b.id, 1) == "There is no cut there."
    assert msg(sq.roll, s, -3, 1) == "That clip isn't there any more."
    assert msg(sq.slip, s, -3, 1) == "That clip isn't there any more."
    assert msg(sq.slide, s, locked.clips[0].id, 1) == "Titles is locked."
    assert msg(sq.set_speed, s, a.id, 0) == "A speed is 1 % to 10000 %."
    assert msg(sq.join, s, b.id) == "A transition goes between two clips that touch."
    assert msg(sq.join, s, locked.clips[0].id) == "Titles is locked."
    assert msg(sq.remove_track, s, locked.id) == "Titles is locked."
    assert msg(sq.remove_track, s, -9) == "There is no such track."
    two = Sequence("x", tracks=(Track(VIDEO, "V1"), Track(SOUND, "S1")))
    assert msg(sq.remove_track, two, two.tracks[0].id) == "This is the only video track."
    assert msg(sq.remove_track, two, two.tracks[1].id) == "This is the only sound track."
    assert issubclass(CantDo, ValueError)


def test_clip_helpers():
    c = Clip(10, 20, FILE, "f", skip=4, total=40)
    assert (c.end, c.before, c.beyond) == (30, 4, 16)
    assert Clip(0, 5, STILL).before == Clip(0, 5, TITLE).before == 1 << 40
    assert Clip(0, 5, COLOUR).beyond == Clip(0, 5, ADJUST).beyond == Clip(0, 5, FILE).beyond == 1 << 40  # a file of unknown length
    p = c.part(15, 25)
    assert (p.at, p.length, p.skip, p.id) == (15, 10, 9, c.id)
    q = c.part(10, 30)
    assert q == c
    # settings: default, clamps, and keys counted in content frames
    assert c.setting("opacity") == 100.0 and c.value("opacity", 99) == 100.0
    d = c.with_setting("opacity", 150)
    assert d.setting("opacity") == 100.0 and d.settings == ()  # clamped to 100, which is the default
    e = c.with_setting("opacity", 40).with_setting("x", -30000)
    assert e.settings == (("opacity", 40.0), ("x", -20000.0))
    assert e.with_setting("opacity", 100.0).settings == (("x", -20000.0),)
    k = c.with_setting("level", (Key(0, -80.0), Key(10, 6.0)))
    assert k.setting("level") == (Key(0, -60.0), Key(10, 6.0))
    assert k.value("level", 10) == pytest.approx(-60.0 + 66.0 * 0.4)  # frame 10 of the sequence is content frame 4
    assert k.value("level", 14) == pytest.approx(-60.0 + 66.0 * 0.8)
    # data
    t = Clip(0, 5, TITLE).with_data(text="Hi", size=3)
    assert t.data == (("size", 3), ("text", "Hi")) and t.get("text") == "Hi" and t.get("nothing", 7) == 7
    assert t.with_data(size=None).data == (("text", "Hi"),)


def test_new_sequence_add_and_remove_tracks():
    s = sq.new_sequence("Film", 1280, 720, Fraction(25))
    assert [(t.kind, t.name) for t in s.tracks] == [(VIDEO, "Video 1"), (VIDEO, "Video 2"), (SOUND, "Sound 1"), (SOUND, "Sound 2")]
    assert (s.name, s.width, s.height, s.rate) == ("Film", 1280, 720, Fraction(25))
    s = sq.add_track(s, VIDEO)
    assert [t.name for t in s.tracks] == ["Video 1", "Video 2", "Video 3", "Sound 1", "Sound 2"]
    s = sq.add_track(s, SOUND)
    assert [t.name for t in s.tracks][-2:] == ["Sound 2", "Sound 3"]
    assert sq.remove_track(s, s.tracks[1].id).tracks[1].name == "Video 3"
    assert len({t.id for t in s.tracks}) == 6


def test_sequence_numbers_and_snapping_points():
    s = sq.new_sequence(rate=Fraction(25))
    a, b = Clip(5, 10, source="a"), Clip(20, 4, source="b")
    s = sq.put(sq.put(s, s.tracks[0].id, [a]), s.tracks[2].id, [b])
    s = replace(s, markers=(Marker(40), Marker(12)))
    assert s.end == 24 and sq.cuts(s) == [0, 5, 12, 15, 20, 24, 40]
    assert s.seconds(50) == 2.0 and s.frame(2.0) == 50 and s.frame(0.04) == 1 and s.frame(0.019) == 0
    assert replace(s, rate=Fraction(30000, 1001)).frame(1.0) == 30
    assert sq.new_sequence().end == 0 and sq.cuts(sq.new_sequence()) == [0]
    assert s.find(a.id)[1].id == a.id and s.find(-3) is None and s.track(s.tracks[1].id) is s.tracks[1] and s.track(-1) is None
    assert [c.id for _, c in s.clips()] == [a.id, b.id]


def test_project_finds_and_replaces_sequences():
    a, b = sq.new_sequence("A"), sq.new_sequence("B")
    p = Project((a, b), active=b.id)
    assert p.sequence is b and Project((a, b), active=-5).sequence is a and p.find(a.id) is a and p.find(-1) is None
    renamed = replace(b, name="B2")
    assert p.with_sequence(renamed).sequences == (a, renamed)
    c = sq.new_sequence("C")
    assert p.with_sequence(c).sequences == (a, b, c)


def test_ids_stay_above_the_ones_a_project_brought():
    sq.ids_after(10**6)
    assert sq.new_id() > 10**6 and Clip(0, 1).id > 10**6 and Track().id > 10**6
    a, b = sq.new_id(), sq.new_id()
    assert b > a


def test_together_adds_the_group():
    g = Clip(0, 5, source="v", group=77)
    h = Clip(0, 5, source="s", group=77)
    other = Clip(5, 5, source="o", group=78)
    loose, loose2 = Clip(10, 5, source="l"), Clip(15, 5, source="m")
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (g, other, loose, loose2)), Track(SOUND, "S1", (h,))))
    assert sq.together(s, [g.id]) == {g.id, h.id}
    assert sq.together(s, [h.id, other.id]) == {g.id, h.id, other.id}
    assert sq.together(s, [loose.id]) == {loose.id}  # group 0 is no group
    assert sq.together(s, [-4]) == {-4} and sq.together(s, []) == set()


# ---- exact small examples of the edits, with numbers worked out by hand

def one_track(*clips, **kw):
    return Sequence("x", tracks=(Track(VIDEO, "V1", tuple(clips)), *kw.get("more", ())), markers=kw.get("markers", ()))


def spans(s, k=0):
    return [(c.at, c.end) for c in s.tracks[k].clips]


def test_put_overwrites_only_its_own_frames_and_cuts_what_it_lands_in():
    a, b = Clip(0, 20, source="a", total=40), Clip(30, 10, source="b", total=10)
    s = one_track(a, b)
    n = Clip(10, 25, source="n")
    got = sq.put(s, s.tracks[0].id, [n])
    assert spans(got) == [(0, 10), (10, 35), (35, 40)]
    left, mid, right = got.tracks[0].clips
    assert (left.id, left.skip, left.length, mid.source, mid.skip) == (a.id, 0, 10, "n", 0)
    assert (right.id, right.skip, right.source) == (b.id, 5, "b")  # b loses its first 5 frames and stays the same clip
    # a put in the middle of one clip makes two with different ids
    one = one_track(a)
    inside = sq.put(one, one.tracks[0].id, [Clip(5, 5, source="n")])
    l, m, r = inside.tracks[0].clips
    assert (l.id, l.at, l.length) == (a.id, 0, 5) and (r.at, r.length, r.skip) == (10, 10, 10) and r.id not in (a.id, m.id, l.id)


def test_cut_splits_in_two_with_the_right_content_and_joins_move_to_the_right_half():
    a = Clip(10, 20, source="a", skip=3, total=40, group=5)
    b = Clip(30, 10, source="b", total=10)
    j = Join(a.id, b.id, 6, 4)
    s = one_track(a, b)
    s = replace(s, tracks=(replace(s.tracks[0], joins=(j,)),))
    got = sq.cut(s, 18)
    l, r, _ = got.tracks[0].clips
    assert (l.at, l.length, l.skip, l.id) == (10, 8, 3, a.id)
    assert (r.at, r.length, r.skip, r.source) == (18, 12, 11, "a") and r.id != a.id
    assert l.group == 5 and r.group not in (0, 5)
    assert got.tracks[0].joins == (Join(r.id, b.id, 6, 4),)
    assert sq.cut(s, 10) == replace(s) and sq.cut(s, 30) == s and sq.cut(s, 99) == s  # on a cut or on nothing


def test_open_up_and_insert_make_room_on_every_unlocked_track():
    v1 = Track(VIDEO, "V1", (Clip(0, 20, source="a", total=20), Clip(25, 5, source="b", total=5)))
    s1 = Track(SOUND, "S1", (Clip(10, 10, source="c", total=10),))
    lock = Track(VIDEO, "V2", (Clip(12, 10, source="d", total=10),), locked=True)
    s = Sequence("x", tracks=(v1, lock, s1), markers=(Marker(5), Marker(10), Marker(26)))
    got = sq.open_up(s, 10, 7)
    assert spans(got, 0) == [(0, 10), (17, 27), (32, 37)]
    assert spans(got, 1) == [(12, 22)] and spans(got, 2) == [(17, 27)]
    assert [m.at for m in got.markers] == [5, 17, 33]
    first, second = got.tracks[0].clips[:2]
    assert (first.skip, second.skip) == (0, 10)
    ins = sq.insert(s, v1.id, [Clip(10, 4, source="n"), Clip(14, 6, source="o")])
    assert spans(ins, 0) == [(0, 10), (10, 14), (14, 20), (20, 30), (35, 40)]
    assert spans(ins, 2) == [(20, 30)]


def test_remove_with_close_gap_moves_things_up_only_as_far_as_every_track_allows():
    a, b, c = Clip(0, 10, source="a"), Clip(10, 10, source="b"), Clip(20, 10, source="c")
    s2 = Track(SOUND, "S1", (Clip(0, 5, source="x"), Clip(25, 5, source="y")))
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (a, b, c)), Track(VIDEO, "V2"), s2), markers=(Marker(12), Marker(25)))
    plain = sq.remove(s, [b.id])
    assert spans(plain, 0) == [(0, 10), (20, 30)] and [m.at for m in plain.markers] == [12, 25]
    closed = sq.remove(s, [b.id], close=True)
    assert spans(closed, 0) == [(0, 10), (10, 20)]
    assert spans(closed, 2) == [(0, 5), (15, 20)]
    assert [m.at for m in closed.markers] == [15]  # the one inside the closed part goes with it
    # the sound track has a clip over the gap's end: only the free part closes
    blocked = replace(s, tracks=(s.tracks[0], s.tracks[1], Track(SOUND, "S1", (Clip(12, 5, source="x"),))))
    partly = sq.remove(blocked, [b.id], close=True)
    assert spans(partly, 0) == [(0, 10), (17, 27)]  # empty on every track from 17 to 20: 3 frames
    stuck = replace(s, tracks=(s.tracks[0], s.tracks[1], Track(SOUND, "S1", (Clip(5, 20, source="x"),))))
    assert spans(sq.remove(stuck, [b.id], close=True), 0) == [(0, 10), (20, 30)]
    # two touching clips are closed together, a locked track keeps its place and does not stop it
    lock = Track(VIDEO, "V2", (Clip(12, 3, source="l"),), locked=True)
    both = sq.remove(replace(s, tracks=(s.tracks[0], lock, s.tracks[2])), [a.id, b.id], close=True)
    assert spans(both, 0) == [(5, 15)] and spans(both, 1) == [(12, 15)]  # the sound track has a clip on 0 to 5: 15 frames can close
    assert sq.remove(s, [-1], close=True) is s and sq.remove(s, []) is s
    locked_all = replace(s, tracks=(replace(s.tracks[0], locked=True), *s.tracks[1:]))
    assert sq.remove(locked_all, [b.id], close=True) == locked_all


def test_close_gap_by_hand():
    s = one_track(Clip(0, 5, source="a"), Clip(15, 5, source="b"), Clip(30, 5, source="c"), markers=(Marker(8), Marker(20)))
    got = sq.close_gap(s, 5, 15)
    assert spans(got) == [(0, 5), (5, 10), (20, 25)] and [m.at for m in got.markers] == [10]
    other = Track(SOUND, "S1", (Clip(0, 8, source="x"),))
    two = replace(s, tracks=(*s.tracks, other))
    assert spans(sq.close_gap(two, 5, 15)) == [(0, 5), (8, 13), (23, 28)]  # 7 frames from 8 to 15 are empty on both tracks
    assert sq.close_gap(s, 5, 5) is s and sq.close_gap(s, 9, 5) is s
    reaching = sq.close_gap(s, 2, 15)  # the first clip reaches into it up to 5: 10 frames are empty
    assert spans(reaching) == [(0, 5), (5, 10), (20, 25)] and [m.at for m in reaching.markers] == [10]
    covered = one_track(Clip(0, 20, source="a"), Clip(25, 5, source="b"))
    assert sq.close_gap(covered, 5, 15) is covered  # a clip over all of it: nothing is empty


def test_move_by_hand():
    a, b = Clip(5, 10, source="a"), Clip(20, 5, source="b")
    c = Clip(8, 4, source="c")
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (a, b)), Track(VIDEO, "V2", (c,)), Track(SOUND, "S1")))
    over = sq.move(s, [a.id], 8)  # lands on 13-23: b loses its first 3 frames
    assert spans(over) == [(13, 23), (23, 25)] and over.tracks[0].clips[1].skip == 3 and over.tracks[0].clips[1].id == b.id
    assert over.tracks[0].clips[0].skip == 0 and over.tracks[0].clips[0].id == a.id
    before = sq.move(s, [a.id], -50)
    assert spans(before) == [(0, 10), (20, 25)]  # stopped at the start
    down = sq.move(s, [a.id], 0, 1)
    assert spans(down, 0) == [(20, 25)] and spans(down, 1) == [(5, 15)]  # a clip on V2 at 8 to 12 was overwritten
    with pytest.raises(CantDo):
        sq.move(s, [a.id], 0, 1, over=False)
    with pytest.raises(CantDo):
        sq.move(s, [a.id], 0, 2)
    both = sq.move(s, [a.id, c.id], 30)
    assert spans(both, 0) == [(20, 25), (35, 45)] and spans(both, 1) == [(38, 42)]
    assert sq.move(s, [-1], 4) is s


def test_trim_by_hand_with_and_without_ripple():
    a = Clip(10, 20, source="a", skip=5, total=40)
    t2 = Track(SOUND, "S1", (Clip(0, 18, source="x"), Clip(40, 5, source="y")))
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (a, Clip(40, 10, source="b", total=10))), t2), markers=(Marker(35),))
    got, d = sq.trim(s, a.id, True, 4)
    assert d == 4 and spans(got) == [(14, 30), (40, 50)] and got.tracks[0].clips[0].skip == 9
    got, d = sq.trim(s, a.id, True, 4, ripple=True)
    assert d == 4 and spans(got, 0) == [(10, 26), (36, 46)]  # it starts where it started, what follows is 4 earlier
    assert spans(got, 1) == [(0, 18), (36, 41)] and [m.at for m in got.markers] == [31]
    got, d = sq.trim(s, a.id, True, -3, ripple=True)
    assert d == -3 and spans(got, 0) == [(10, 33), (43, 53)] and got.tracks[0].clips[0].skip == 2
    assert spans(got, 1) == [(0, 18), (43, 48)]
    got, d = sq.trim(s, a.id, False, -6, ripple=True)
    assert d == -6 and spans(got, 0) == [(10, 24), (34, 44)] and spans(got, 1) == [(0, 18), (34, 39)]
    got, d = sq.trim(s, a.id, False, 9, ripple=True)
    assert d == 9 and spans(got, 0) == [(10, 39), (49, 59)] and got.tracks[0].clips[0].skip == 5
    got, d = sq.trim(s, a.id, False, 9)
    assert d == 9 and spans(got, 0) == [(10, 39), (40, 50)]
    got, d = sq.trim(s, a.id, False, 20)
    assert d == 10  # up to b


def test_roll_slip_slide_by_hand():
    a = Clip(0, 10, source="a", skip=2, total=30)
    b = Clip(10, 10, source="b", skip=6, total=30)
    c = Clip(20, 10, source="c", skip=5, total=15)
    s = one_track(a, b, c)
    got, d = sq.roll(s, a.id, 4)
    l, m, r = got.tracks[0].clips
    assert d == 4 and (l.length, m.at, m.length, m.skip, r.at) == (14, 14, 6, 10, 20)
    got, d = sq.roll(s, a.id, -4)
    l, m, r = got.tracks[0].clips
    assert d == -4 and (l.length, m.at, m.length, m.skip) == (6, 6, 14, 2)
    got, d = sq.slip(s, b.id, -6)
    assert d == -6 and got.tracks[0].clips[1].skip == 0 and spans(got) == spans(s)
    got, d = sq.slip(s, b.id, 14)
    assert d == 14 and got.tracks[0].clips[1].skip == 20  # 30 - 10 frames shown
    got, d = sq.slip(s, b.id, 15)
    assert d == 14
    got, d = sq.slide(s, b.id, 3)  # a grows by 3 (it has 18 frames after), c shrinks
    assert d == 3 and spans(got) == [(0, 13), (13, 23), (23, 30)] and got.tracks[0].clips[2].skip == 8
    assert got.tracks[0].clips[1].skip == 6  # the clip takes its own content along
    got, d = sq.slide(s, b.id, -3)  # a shrinks, c grows in front (it has 5 frames hidden there)
    assert d == -3 and spans(got) == [(0, 7), (7, 17), (17, 30)] and got.tracks[0].clips[2].skip == 2
    assert sq.slide(s, b.id, -9)[1] == -5 and sq.slide(s, b.id, 50)[1] == 9


def test_slide_next_to_gaps():
    a = Clip(10, 10, source="a", skip=0, total=40)
    b = Clip(20, 10, source="b", total=10)
    g = Clip(40, 5, source="g", total=5)
    s = one_track(a, b, g)
    # b has a on its left, and a gap of 10 frames to g on its right: it can go right by 10, a grows
    got, d = sq.slide(s, b.id, 25)
    assert d == 10 and spans(got) == [(10, 30), (30, 40), (40, 45)]
    # g has b ending 10 frames before it: it can go left only as far as b's end, and right without limit
    got, d = sq.slide(s, g.id, -25)
    assert d == -10 and spans(got) == [(10, 20), (20, 30), (30, 35)]
    got, d = sq.slide(s, g.id, 25)
    assert d == 25 and spans(got)[-1] == (65, 70)
    # nothing is in front of a, but b would have to grow in front and has no content hidden there
    got, d = sq.slide(s, a.id, -25)
    assert d == 0
    free = one_track(Clip(10, 5, source="x"), Clip(30, 5, source="y"))
    got, d = sq.slide(free, free.tracks[0].clips[0].id, 40)
    assert d == 15 and spans(got) == [(25, 30), (30, 35)]
    got, d = sq.slide(free, free.tracks[0].clips[1].id, -40)
    assert d == -15 and spans(got) == [(10, 15), (15, 20)]
    got, d = sq.slide(free, free.tracks[0].clips[0].id, -40)
    assert d == -10 and spans(got)[0] == (0, 5)


def test_join_and_unjoin_by_hand():
    a, b, c = Clip(0, 10, source="a"), Clip(10, 2, source="b"), Clip(20, 5, source="c")
    s = one_track(a, b, c)
    j = sq.join(s, a.id)
    assert j.tracks[0].joins == (Join(a.id, b.id, 10, 2),)  # one second is 30 frames: 15 each, limited by the clips
    k = sq.join(s, a.id, "wipe", 6, 90.0)
    assert k.tracks[0].joins == (Join(a.id, b.id, 3, 2, "wipe", 90.0),)  # b has 2 frames
    again = sq.join(k, a.id, "dissolve", 4)
    assert again.tracks[0].joins == (Join(a.id, b.id, 2, 2),)  # replaces the one over this cut
    assert sq.join(s, a.id, length=1).tracks[0].joins == (Join(a.id, b.id, 0, 1),)
    with pytest.raises(CantDo):
        sq.join(s, b.id)  # a gap follows
    assert sq.unjoin(k, a.id).tracks[0].joins == () and sq.unjoin(k, b.id) == k
    two = sq.join(sq.join(replace(s, tracks=(replace(s.tracks[0], clips=(a, b, replace(c, at=12))),)), a.id, length=4), b.id, length=6)
    assert [(x.left, x.before, x.after) for x in two.tracks[0].joins] == [(a.id, 2, 2), (b.id, 2, 3)]
    hid = sq.cut(two, 5)  # the join keeps to the cut it is over: it is shortened to what is left of the first clip
    right = hid.tracks[0].clips[1]
    assert (right.at, right.id != a.id) == (5, True)
    assert [(x.left, x.before, x.after) for x in hid.tracks[0].joins] == [(right.id, 2, 2), (b.id, 2, 3)]


# ---- what once went wrong, each with the smallest example

def test_moving_two_joined_clips_keeps_one_join():
    a, b = Clip(0, 5, source="a", total=5), Clip(5, 5, source="b", total=5)
    t = Track(VIDEO, "V1", (a, b), (Join(a.id, b.id, 2, 2),))
    s = Sequence("x", tracks=(t, Track(SOUND, "S1")))
    got = sq.move(s, [a.id, b.id], 3)
    assert spans(got) == [(3, 8), (8, 13)]
    assert got.tracks[0].joins == (Join(a.id, b.id, 2, 2),)


def test_a_ripple_trim_by_nothing_changes_nothing():
    a = Clip(0, 10, source="a", total=20)
    x = Clip(5, 15, source="x", total=15)
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (a,)), Track(VIDEO, "V2", (x,))))
    got, d = sq.trim(s, a.id, True, 0, ripple=True)
    assert d == 0
    assert got.tracks == s.tracks


def test_opening_up_by_nothing_changes_nothing():
    x = Clip(5, 15, source="x", total=15)
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (x,)),))
    assert sq.open_up(s, 10, 0).tracks == s.tracks


def test_set_speed_never_turns_a_clip_with_an_end_into_one_without():
    c = Clip(0, 3, FILE, "f", total=3)
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (c,)),))
    n = sq.set_speed(s, c.id, 4.0).tracks[0].clips[0]
    assert n.total >= 1 and n.length == 1


def test_set_speed_backwards_keeps_keyframes_on_their_pictures():
    rate = Fraction(30)
    c = Clip(0, 100, FILE, "f", total=100).with_setting("opacity", (Key(0, 0.0), Key(99, 100.0)))
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (c,)),))
    n = sq.set_speed(s, c.id, -1.0).tracks[0].clips[0]
    # the picture that was on frame 20 (content frame 20) is now on frame 79 (content 99 - 20), with the same opacity
    assert n.source_time(79, rate) == pytest.approx(c.source_time(20, rate))
    assert n.value("opacity", 79) == pytest.approx(c.value("opacity", 20))


def test_unjoin_leaves_a_locked_track_alone():
    a, b = Clip(0, 5, source="a"), Clip(5, 5, source="b")
    t = Track(VIDEO, "V1", (a, b), (Join(a.id, b.id, 2, 2),), locked=True)
    s = Sequence("x", tracks=(t,))
    assert sq.unjoin(s, a.id).tracks[0] == t


def ripple_pair():
    a = Clip(0, 10, FILE, "a", skip=5, total=40)
    b = Clip(10, 10, FILE, "b", total=10)
    t = Track(VIDEO, "V1", (a, b), (Join(a.id, b.id, 3, 3),))
    return Sequence("x", tracks=(t,)), a, b


@pytest.mark.parametrize("how", ["end shorter", "end longer", "start shorter", "start longer", "faster", "slower"])
def test_a_ripple_edit_keeps_the_join_after_the_clip(how):
    s, a, b = ripple_pair()
    got = {
        "end shorter": lambda: sq.trim(s, a.id, False, -3, ripple=True)[0],
        "end longer": lambda: sq.trim(s, a.id, False, 4, ripple=True)[0],
        "start shorter": lambda: sq.trim(s, a.id, True, 2, ripple=True)[0],
        "start longer": lambda: sq.trim(s, a.id, True, -3, ripple=True)[0],
        "faster": lambda: sq.set_speed(s, a.id, 2.0, ripple=True),
        "slower": lambda: sq.set_speed(s, a.id, 0.5, ripple=True),
    }[how]()
    first, second = got.tracks[0].clips
    assert first.end == second.at  # (the pair does stay together)
    assert got.tracks[0].joins == (Join(a.id, b.id, 3, 3),)


# ---- more small cases, each aimed at a corner

def test_source_time_between_whole_frames_follows_the_changing_speed():
    rate = Fraction(30)
    sp = (Key(10, 1.0), Key(20, 3.0))
    c = Clip(0, 100, speed=sp)
    # 12.5 content frames in: 10 + 2.5 frames at a speed going from 1 to 1.5: 13.125 (a whole-frame table gives 13.15)
    assert c.source_time(12.5, rate) * 30 == pytest.approx(13.125, abs=0.03)
    assert c.source_time(12.5, rate) * 30 > c.source_time(12, rate) * 30 + 0.5
    assert c.source_time(17.25, rate) * 30 == pytest.approx(numeric_run(sp, 17.25), abs=0.03)
    assert c.source_time(3.5, rate) * 30 == pytest.approx(3.5)  # before the first key: speed 1
    assert c.source_time(22.5, rate) * 30 == pytest.approx(30.0 + 2.5 * 3.0)


def test_a_clip_with_no_length_is_not_kept_and_cuts_nothing_on_an_empty_track():
    t = Track(VIDEO, "V1")
    s = Sequence("x", tracks=(t,))
    assert sq.put(s, t.id, [Clip(3, 0, source="z")]).tracks[0].clips == ()
    assert sq.put(s, t.id, [Clip(3, 2, source="y"), Clip(8, 0, source="z")]).tracks[0].clips[0].source == "y"
    assert len(sq.put(s, t.id, [Clip(3, 2, source="y"), Clip(8, 0, source="z")]).tracks[0].clips) == 1


def test_a_join_of_no_length_is_taken_out_when_the_track_is_tidied():
    a, b = Clip(0, 5, source="a"), Clip(5, 5, source="b")
    t = Track(VIDEO, "V1", (a, b), (Join(a.id, b.id, 0, 0),))
    s = Sequence("x", tracks=(t,))
    assert sq.open_up(s, 50, 3).tracks[0].joins == ()
    ok = replace(t, joins=(Join(a.id, b.id, 0, 2),))
    assert sq.open_up(replace(s, tracks=(ok,)), 50, 3).tracks[0].joins == (Join(a.id, b.id, 0, 2),)


def test_set_speed_keeps_at_least_one_frame_and_stays_inside_the_content():
    still = Clip(0, 2, STILL, "s")
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (still,)),))
    assert sq.set_speed(s, still.id, 100.0).tracks[0].clips[0].length == 1  # 0.02 frames rounded: one stays
    # 10 content frames, one shown from frame 9: at 4x there are 2 (2.5 floored), and the clip can start at 1 at the most
    c = Clip(0, 1, FILE, "f", skip=9, total=10)
    n = sq.set_speed(Sequence("x", tracks=(Track(VIDEO, "V1", (c,)),)), c.id, 4.0).tracks[0].clips[0]
    assert (n.skip, n.length, n.total) == (1, 1, 2)
    # 5 frames from frame 5 of 10, at 3x: total 3 (3.33 floored), skip 2 (1.67 rounded) and so one frame left
    d = Clip(0, 5, FILE, "f", skip=5, total=10)
    n = sq.set_speed(Sequence("x", tracks=(Track(VIDEO, "V1", (d,)),)), d.id, 3.0).tracks[0].clips[0]
    assert (n.skip, n.length, n.total) == (2, 1, 3)
    # a clip of unknown length takes whatever the speed asks
    e = Clip(0, 6, FILE, "f", skip=3, total=0)
    n = sq.set_speed(Sequence("x", tracks=(Track(VIDEO, "V1", (e,)),)), e.id, 3.0).tracks[0].clips[0]
    assert (n.skip, n.length, n.total) == (1, 2, 0)


def test_join_without_a_length_is_one_second_at_the_sequence_rate():
    for rate, before, after in ((Fraction(30), 15, 15), (Fraction(25), 12, 13), (Fraction(24), 12, 12), (Fraction(60), 30, 30)):
        a, b = Clip(0, 100, source="a"), Clip(100, 100, source="b")
        s = Sequence("x", rate=rate, tracks=(Track(VIDEO, "V1", (a, b)),))
        assert sq.join(s, a.id).tracks[0].joins == (Join(a.id, b.id, before, after),)
    ntsc = Sequence("x", rate=Fraction(30000, 1001), tracks=(Track(VIDEO, "V1", (a, b)),))
    assert sq.join(ntsc, a.id).tracks[0].joins == (Join(a.id, b.id, 15, 15),)


def test_inside_ignores_clips_that_are_not_sequences_whatever_their_source():
    def clip(kind, src):
        return Clip(0, 5, kind, src)

    s = Sequence("s", tracks=(Track(VIDEO, "V1", (clip(TITLE, ""), Clip(5, 5, STILL, ""), Clip(10, 5, COLOUR, "red"), Clip(15, 5, ADJUST, ""))),))
    assert sq.inside(Project((s,)), s.id) == set()


def test_a_ripple_trim_of_the_end_by_nothing_changes_nothing():
    a = Clip(0, 10, source="a", total=20)
    x = Clip(5, 15, source="x", total=15)
    s = Sequence("x", tracks=(Track(VIDEO, "V1", (a,)), Track(VIDEO, "V2", (x,))), markers=(Marker(3),))
    got, d = sq.trim(s, a.id, False, 0, ripple=True)
    assert d == 0 and got == s


def test_a_speed_with_one_key_is_a_constant_speed():
    c = Clip(0, 50, speed=(Key(5, 2.0),), start=1.0)
    assert c.source_time(10, Fraction(30)) == pytest.approx(1.0 + 20 / 30)
    assert c.source_time(2, Fraction(30)) == pytest.approx(1.0 + 4 / 30)
