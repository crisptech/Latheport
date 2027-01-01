"""The timeline's edits (latheport/video/edits.py): changes to a sequence as pure functions.

Each function is checked twice. Hand-worked examples first (the numbers are worked out in the comments). Then a few hundred
seeded random sequences, each edit checked against a slow reference written here that knows nothing of the model's edits:
it turns a sequence into {track id: {frame: what is shown}} from the clips alone (source, and the source's second worked
out from the clip's start, skip and speed), writes down what that map has to be after the edit, and compares frame by
frame. Whatever the input: no two clips of a track overlap, a locked track is left alone, grouped clips stay in step, the
input is not changed, and an edit that can't be done raises seq.CantDo and gives back nothing."""

from __future__ import annotations

import copy
import itertools
import math
import random
from dataclasses import replace
from fractions import Fraction
from types import SimpleNamespace

import pytest

from latheport.video import edits
from latheport.video import sequence as seq
from latheport.video.sequence import SOUND, VIDEO, Clip, Track

BASE = 10**6  # ids given by hand are above every id new_id() has made
seq.ids_after(BASE + 5000)
RATE = Fraction(30)
SEEDS = range(250)


# ---------------------------------------------------------------- the reference


def content(c: Clip, f: int, rate: Fraction = RATE):
    """What a clip shows at a frame: its source, and the source's second (worked out in exact numbers)."""
    t = Fraction(c.start) + Fraction(f - c.at + c.skip) * Fraction(c.speed) / rate
    if c.kind in seq.ENDLESS:  # a title, colour or picture is the same wherever in its endless length
        t = 0
    return c.kind, c.source, c.stream, c.data, round(float(t), 6)


def items_of(s: seq.Sequence):
    """(track id, first frame, end frame, the clip whose picture it is, shift): at frame f the clip's own f - shift shows."""
    return [(t.id, c.at, c.end, c, 0) for t, c in s.clips()]


def build(items, rate=RATE):
    out: dict[int, dict[int, object]] = {}
    for tid, a, b, c, shift in items:
        d = out.setdefault(tid, {})
        for f in range(a, b):
            d[f] = content(c, f - shift, rate)
    return {k: v for k, v in out.items() if v}


def frames(s: seq.Sequence):
    return build(items_of(s), s.rate)


def shifted(items, at, by, unlocked, skip=()):
    """Everything from frame `at` on, on unlocked tracks (but not the clips in `skip`), by so many frames; a clip across
    `at` is cut there."""
    out = []
    for it in items:
        tid, a, b, c, sh = it
        if tid not in unlocked or c.id in skip or b <= at:
            out.append(it)
        elif a >= at:
            out.append((tid, a + by, b + by, c, sh + by))
        else:
            out += [(tid, a, at, c, sh), (tid, at + by, b + by, c, sh + by)]
    return out


def second(c: Clip, f: int) -> float:
    """The second of its source a clip shows at the start of a frame."""
    return float(Fraction(c.start) + Fraction(f - c.at + c.skip) * Fraction(c.speed) / RATE)


def free_gap(items, unlocked, end, n):
    """How many of the n frames before `end` are empty on every unlocked track, counting back from `end`."""
    taken = {f for tid, a, b, _, _ in items if tid in unlocked for f in range(a, b)}
    free = 0
    for k in range(1, n + 1):
        if end - k in taken:
            break
        free = k
    return free


def unlocked_ids(s):
    return {t.id for t in s.tracks if not t.locked}


def marks(s):
    return [(m.at, m.text) for m in s.markers]


# ---------------------------------------------------------------- random sequences


def gen(rng: random.Random, locks: bool = True, joins: bool = True) -> seq.Sequence:
    """2 to 4 video and 1 to 2 sound tracks. Clips on one track with gaps (or touching), files with hidden content before
    and after, titles and colours without end, speeds, markers, transitions, a video clip with its sound as a group (same
    place, same length) and locked tracks."""
    n = itertools.count(1)
    nv, ns = rng.choice((1, 2, 2, 3)), rng.choice((1, 2))
    tracks = [Track(VIDEO, f"V{i + 1}") for i in range(nv)] + [Track(SOUND, f"S{i + 1}") for i in range(ns)]
    clips: dict[int, list[Clip]] = {t.id: [] for t in tracks}
    free = {t.id: [] for t in tracks}  # (at, end) taken

    def put(t: Track, c: Clip) -> bool:
        if any(c.at < b and a < c.end for a, b in free[t.id]):
            return False
        free[t.id].append((c.at, c.end))
        clips[t.id].append(c)
        return True

    for t in tracks[:nv]:
        at = rng.choice((0, 0, 3, 9))
        for _ in range(rng.randint(0, 5)):
            ln = rng.randint(2, 30)
            if rng.random() < 0.72:
                skip = rng.choice((0, 0, 3, 10))
                c = Clip(at, ln, seq.FILE, f"f{next(n)}", skip=skip, start=rng.choice((0.0, 1.0, 2.5)), total=skip + ln + rng.choice((0, 0, 4, 20)),
                         speed=rng.choice((1.0, 1.0, 2.0, 0.5, -1.0)))
                if rng.random() < 0.5 and ns:
                    s_t = tracks[nv + rng.randrange(ns)]
                    g = seq.new_id()
                    twin = replace(c, id=seq.new_id(), group=g, speed=1.0 if c.speed < 0 else c.speed)
                    c = replace(c, group=g, speed=twin.speed)
                    if put(s_t, twin):
                        put(t, c)
                    else:
                        put(t, replace(c, group=0))
                else:
                    put(t, c)
            else:
                put(t, Clip(at, ln, rng.choice((seq.TITLE, seq.COLOUR, seq.STILL)), "", skip=rng.choice((0, 0, 4)), data=(("n", next(n)),)))
            at += ln + rng.choice((0, 0, 0, 1, 5, 12))
    for t in tracks[nv:]:
        at = rng.choice((0, 0, 5))
        for _ in range(rng.randint(0, 3)):
            ln = rng.randint(2, 30)
            put(t, Clip(at, ln, seq.FILE, f"a{next(n)}", total=ln + rng.choice((0, 8)), stream=rng.choice((0, 1))))
            at += ln + rng.choice((0, 0, 4, 9))
    built = tuple(replace(t, clips=tuple(sorted(clips[t.id], key=lambda c: c.at))) for t in tracks)
    s = seq.Sequence("random", 1920, 1080, RATE, built, tuple(seq.Marker(rng.randint(0, 120), f"m{i}") for i in range(rng.randint(0, 3))))
    if joins:
        for t, c in list(s.clips()):
            after = s.track(t.id).at(c.end)
            if after is not None and rng.random() < 0.35:
                s = seq.join(s, c.id, rng.choice(("dissolve", "wipe")), rng.randint(2, 8))
    if locks:
        s = replace(s, tracks=tuple(replace(t, locked=rng.random() < 0.18) for t in s.tracks))
    return s


def valid(s: seq.Sequence) -> None:
    ids = []
    for t in s.tracks:
        for a, b in itertools.pairwise(t.clips):
            assert a.end <= b.at, f"{t.name}: {a.at}-{a.end} over {b.at}-{b.end}"
        for c in t.clips:
            assert c.length > 0 and c.at >= 0, (t.name, c.at, c.length)
            ids.append(c.id)
        for j in t.joins:
            left, right = t.find(j.left), t.find(j.right)
            assert left and right and left.end == right.at and j.length > 0 and j.before <= left.length and j.after <= right.length, j
    assert len(ids) == len(set(ids)), "a clip number twice"
    assert len({t.id for t in s.tracks}) == len(s.tracks)


def groups_in_step(s: seq.Sequence, only=None) -> None:
    """Clips of one group (made here with the same place and length) are still in the same place, of the same length."""
    where: dict[int, set] = {}
    for _, c in s.clips():
        if c.group and (only is None or c.group in only):
            where.setdefault(c.group, set()).add((c.at, c.length))
    assert all(len(v) == 1 for v in where.values()), where


def pick(rng, s, n=1, unlocked_only=False):
    cs = [c for t, c in s.clips() if not (unlocked_only and t.locked)]
    return rng.sample(cs, min(n, len(cs))) if cs else []


def with_group(s, ids):
    return seq.together(s, ids)


def same_tracks(a: seq.Sequence, b: seq.Sequence, tids) -> bool:
    return all(a.track(i) == b.track(i) for i in tids)


def run(seed, s, blocked, fn, *args):
    """The result of an edit, or None when it said CantDo (which must then be right, and leave `s` as it was)."""
    before = copy.deepcopy(s)
    try:
        out = fn(s, *args)
    except seq.CantDo:
        assert blocked, f"seed {seed}: refused, but nothing is wrong"
        assert s == before
        return None
    assert not blocked, f"seed {seed}: should have refused"
    assert s == before, f"seed {seed}: the input changed"
    valid(out)
    return out


def hand(*tracks, markers=(), rate=RATE):
    return seq.Sequence("hand", 1920, 1080, rate, tuple(tracks), tuple(markers))


def clip(at, ln, source="f", **kw):
    return Clip(at, ln, seq.FILE, source, total=kw.pop("total", ln), **kw)


def spans(t: Track):
    return [(c.at, c.end) for c in t.clips]


# ---------------------------------------------------------------- moved


def test_moved_by_hand():
    a, b = clip(10, 20, "pic"), clip(40, 20, "other")
    s = hand(Track(VIDEO, "V", (a, b)), Track(SOUND, "S", (replace(a, id=BASE + 1, source="snd"),)))
    out = edits.moved(s, {a.id}, 5)
    assert spans(out.tracks[0]) == [(15, 35), (40, 60)] and spans(out.tracks[1]) == [(10, 30)]  # the sound stays: not asked for
    out = edits.moved(s, {a.id}, -50)  # can't go before the start
    assert spans(out.tracks[0]) == [(0, 20), (40, 60)]
    out = edits.moved(s, {a.id}, 35)  # over the next one: it is cut where the moved one begins (45)
    assert [(c.source, c.at, c.end) for c in out.tracks[0].clips] == [("other", 40, 45), ("pic", 45, 65)]
    assert out.tracks[0].clips[0].length == 5 and out.tracks[0].clips[1].skip == 0


def test_moved_with_its_group_and_down_a_track():
    pic, snd = clip(10, 20, "p", group=BASE + 2), clip(10, 20, "s", group=BASE + 2)
    s = hand(Track(VIDEO, "V1", (pic,)), Track(VIDEO, "V2"), Track(SOUND, "S1", (snd,)), Track(SOUND, "S2"))
    out = edits.moved(s, {pic.id, snd.id}, 7, 1, VIDEO)  # the picture a track on, the sound only in time
    assert spans(out.tracks[0]) == [] and spans(out.tracks[1]) == [(17, 37)] and spans(out.tracks[2]) == [(17, 37)] and spans(out.tracks[3]) == []
    out = edits.moved(s, {pic.id, snd.id}, 0, 1, SOUND)
    assert spans(out.tracks[0]) == [(10, 30)] and spans(out.tracks[3]) == [(10, 30)] and spans(out.tracks[2]) == []
    with pytest.raises(seq.CantDo):
        edits.moved(s, {pic.id}, 0, 2, VIDEO)  # no third video track
    with pytest.raises(seq.CantDo):
        edits.moved(s, {pic.id}, 0, -1, VIDEO)
    s2 = replace(s, tracks=(s.tracks[0], replace(s.tracks[1], locked=True), *s.tracks[2:]))
    with pytest.raises(seq.CantDo):
        edits.moved(s2, {pic.id}, 0, 1, VIDEO)  # onto a locked track
    with pytest.raises(seq.CantDo):
        edits.moved(replace(s, tracks=(replace(s.tracks[0], locked=True), *s.tracks[1:])), {pic.id}, 3)


def test_moved_makes_room_when_asked():
    a, b, snd = clip(10, 20, "a"), clip(40, 20, "b"), clip(0, 100, "snd")
    s = hand(Track(VIDEO, "V", (a, b)), Track(SOUND, "S", (snd,)), markers=[seq.Marker(55), seq.Marker(45), seq.Marker(5)])
    out = edits.moved(s, {a.id}, 40, insert=True)  # a, 20 frames long, goes to 50: what is there moves 20 later, on every track
    assert [(c.source, c.at, c.end) for c in out.tracks[0].clips] == [("b", 40, 50), ("a", 50, 70), ("b", 70, 80)]
    assert [(c.at, c.end, c.skip) for c in out.tracks[1].clips] == [(0, 50, 0), (70, 120, 50)]
    assert [m.at for m in out.markers] == [75, 45, 5]  # the ones from 50 on move
    assert out.tracks[0].clips[2].skip == 10  # the right half of b shows what comes after the cut
    out = edits.moved(s, {a.id}, -99, insert=True)  # to the start: all of it, from 0 on, moves 20 later
    assert [(c.source, c.at, c.end) for c in out.tracks[0].clips] == [("a", 0, 20), ("b", 60, 80)]
    assert [(c.at, c.end) for c in out.tracks[1].clips] == [(20, 120)]


def test_moved_insert_over_a_locked_track_leaves_it_alone():
    a, snd = clip(10, 20, "a"), clip(0, 100, "snd")
    s = hand(Track(VIDEO, "V", (a,)), Track(SOUND, "S", (snd,), locked=True))
    out = edits.moved(s, {a.id}, 30, insert=True)
    assert out.tracks[1] == s.tracks[1] and spans(out.tracks[0]) == [(40, 60)]
    with pytest.raises(seq.CantDo):
        edits.moved(s, {snd.id}, 5, insert=True)


def test_moved_keeps_the_transitions_between_clips_that_move_together():
    a, b = clip(0, 20, "a"), clip(20, 20, "b")
    s = seq.join(hand(Track(VIDEO, "V", (a, b)), Track(VIDEO, "W")), a.id, length=8)
    for insert in (False, True):
        out = edits.moved(s, {a.id, b.id}, 50, 1, VIDEO, insert)
        assert spans(out.tracks[1]) == [(50, 70), (70, 90)] and [(j.left, j.right, j.before, j.after) for j in out.tracks[1].joins] == [(a.id, b.id, 4, 4)]


def test_moved_down_clamps_all_clips_together():
    """The clips of the other kind are moved in a call of their own: both have to go by the same number of frames."""
    pic, snd = clip(20, 10, "p", group=BASE + 3), clip(5, 10, "s", group=BASE + 3)
    s = hand(Track(VIDEO, "V1", (pic,)), Track(VIDEO, "V2"), Track(SOUND, "S1", (snd,)))
    out = edits.moved(s, {pic.id, snd.id}, -15, 1, VIDEO)
    assert out.tracks[1].clips[0].at - 20 == out.tracks[2].clips[0].at - 5


def test_moved_nothing_with_room_is_nothing():
    s = hand(Track(VIDEO, "V", (clip(0, 5),)))
    assert edits.moved(s, set(), 5, insert=True) == s


def moved_expected(s, ids, by, down, kind, insert):
    picked = [(t, c) for t, c in s.clips() if c.id in ids]
    rows = {k: [t.id for t in s.tracks if t.kind == k] for k in (VIDEO, SOUND)}
    first, last = min(c.at for _, c in picked), max(c.end for _, c in picked)
    eff = max(by, -first)
    mine = {c.id for t, c in picked if t.kind == kind} if down else set()
    over, blocked = [], False
    for t, c in picked:
        row = rows[t.kind].index(t.id) + (down if c.id in mine else 0)
        if t.locked or not 0 <= row < len(rows[t.kind]) or s.track(rows[t.kind][row]).locked:
            blocked = True
            continue
        over.append((rows[t.kind][row], c.at + eff, c.end + eff, c, eff))
    base = [it for it in items_of(s) if it[3].id not in ids]
    if insert:
        base = shifted(base, first + eff, last - first, unlocked_ids(s))
    return blocked, eff, build(base + over), over


@pytest.mark.parametrize("insert", [False, True])
def test_moved_random(insert):
    for seed in SEEDS:
        rng = random.Random(seed * 2 + insert)
        s = gen(rng)
        some = pick(rng, s, rng.choice((1, 1, 2)))
        if not some:
            continue
        ids = with_group(s, [c.id for c in some])
        by, down, kind = rng.randint(-40, 60), rng.choice((0, 0, 1, -1)), rng.choice((VIDEO, SOUND))
        first = min(c.at for _, c in s.clips() if c.id in ids)
        if down and not insert and by < -first:
            by = -first
        blocked, _, want, over = moved_expected(s, ids, by, down, kind, insert)
        out = run(seed, s, blocked, edits.moved, ids, by, down, kind, insert)
        if out is None:
            continue
        assert frames(out) == want, f"seed {seed}"
        locked = {t.id for t in s.tracks if t.locked}
        assert same_tracks(s, out, locked), f"seed {seed}: a locked track changed"
        touched = {tid for tid, *_ in over} | {t.id for t, c in s.clips() if c.id in ids}
        if not insert:
            assert same_tracks(s, out, {t.id for t in s.tracks} - touched), f"seed {seed}"
        groups_in_step(out, {c.group for _, c in s.clips() if c.id in ids and c.group})


def test_moved_inserting_moves_the_markers_with_what_is_there():
    for seed in range(60):
        rng = random.Random(seed)
        s = gen(rng, locks=False)
        some = pick(rng, s)
        if not some:
            continue
        ids = with_group(s, [some[0].id])
        by = rng.randint(-30, 50)
        picked = [c for _, c in s.clips() if c.id in ids]
        first, last = min(c.at for c in picked), max(c.end for c in picked)
        p = first + max(by, -first)
        out = edits.moved(s, ids, by, insert=True)
        assert [m.at for m in out.markers] == [m.at + (last - first) if m.at >= p else m.at for m in s.markers], f"seed {seed}"


# ---------------------------------------------------------------- trimmed, rolled, each


def clamp_trim(s, k, left, by, ripple):
    t = next(t for t, x in s.clips() if x.id == k.id)
    i = t.clips.index(k)
    if left:
        low = -k.before
        if not ripple:
            low = max(low, (t.clips[i - 1].end if i else 0) - k.at)
        return min(max(by, low), k.length - 1)
    high = k.beyond
    if not ripple and i + 1 < len(t.clips):
        high = min(high, t.clips[i + 1].at - k.end)
    return max(min(by, high), 1 - k.length)


def trim_expected(s, own, cid, left, by, ripple):
    c = s.find(cid)[1]
    same = [k for _, k in s.clips() if k.id in set(own) | {cid} and (k.at == c.at if left else k.end == c.end)]
    where = {k.id: t for t, k in s.clips()}
    if any(where[k.id].locked for k in same):
        return True, 0, None, None
    eff = min((clamp_trim(s, k, left, by, ripple) for k in same), key=abs)
    if eff == 0:
        return False, 0, frames(s), None
    base = [it for it in items_of(s) if it[3].id not in {k.id for k in same}]
    if not ripple:
        new = [(where[k.id].id, k.at + eff, k.end, k, 0) if left else (where[k.id].id, k.at, k.end + eff, k, 0) for k in same]
        return False, eff, build(base + new), None
    delta = -eff if left else eff
    new = [(where[k.id].id, k.at, k.end + delta, k, -eff if left else 0) for k in same]
    n = abs(delta)
    unlocked = unlocked_ids(s)
    if delta > 0:
        shift = delta
    else:
        shift = -free_gap(base + new, unlocked, c.end, n)
    out = (shifted(base, c.end, shift, unlocked) if shift else base) + new
    return False, eff, build(out), (c.end, shift)


@pytest.mark.parametrize("ripple", [False, True])
def test_trimmed_random(ripple):
    for seed in SEEDS:
        rng = random.Random(seed * 2 + ripple)
        s = gen(rng)
        some = pick(rng, s, 1)
        if not some:
            continue
        c = some[0]
        own = with_group(s, [c.id]) | ({x.id for x in pick(rng, s, 2)} if rng.random() < 0.5 else set())
        left, by = rng.random() < 0.5, rng.randint(-35, 35)
        blocked, eff, want, extra = trim_expected(s, own, c.id, left, by, ripple)
        out = run(seed, s, blocked, edits.trimmed, own, c.id, left, by, ripple)
        if out is None:
            continue
        assert frames(out) == want, f"seed {seed}: {left=} {by=} {eff=}"
        if eff == 0:
            assert out is s
        locked = {t.id for t in s.tracks if t.locked}
        assert same_tracks(s, out, locked), f"seed {seed}"
        if extra:  # markers move as the clips after the edit did
            end, shift = extra
            if shift:
                gone = range(end + shift, end) if shift < 0 else range(0)
                assert marks(out) == [(m.at + (shift if m.at >= end else 0), m.text) for m in s.markers if m.at not in gone], f"seed {seed}"
        if any(x.group for x in (c,)) and {x.id for _, x in s.clips() if x.group == c.group} <= own:
            groups_in_step(out, {c.group})


def fadey(at, ln, fi, fo, source="f"):
    c = clip(at, ln, source, skip=5, total=ln + 20)
    return c


def test_trimmed_by_hand():
    a, b = clip(10, 30, "a", skip=10, total=60), clip(50, 20, "b")
    s = hand(Track(VIDEO, "V", (a, b)))
    out = edits.trimmed(s, set(), a.id, True, 7)  # front 7 frames later: starts at 17, shows what was 17 before
    assert spans(out.tracks[0]) == [(17, 40), (50, 70)] and out.tracks[0].clips[0].skip == 17
    out = edits.trimmed(s, set(), a.id, True, -30)  # only 10 frames of content hidden before it, and the sequence starts at 0
    assert spans(out.tracks[0])[0] == (0, 40) and out.tracks[0].clips[0].skip == 0
    out = edits.trimmed(s, set(), a.id, False, 99)  # up to b (10 frames); there is also content for 20
    assert spans(out.tracks[0]) == [(10, 50), (50, 70)]
    out = edits.trimmed(s, set(), a.id, False, -99)  # at least one frame stays
    assert spans(out.tracks[0])[0] == (10, 11)
    assert edits.trimmed(s, set(), a.id, False, 0) is s
    out = edits.trimmed(s, set(), a.id, False, 99, ripple=True)  # 20 frames of hidden content after; b moves 20 later
    assert spans(out.tracks[0]) == [(10, 60), (70, 90)]
    out = edits.trimmed(s, set(), a.id, False, -10, ripple=True)  # 10 frames shorter: b moves 10 earlier
    assert spans(out.tracks[0]) == [(10, 30), (40, 60)] and out.end == 60
    out = edits.trimmed(s, set(), a.id, True, 10, ripple=True)  # front trimmed, the clip stays where it is, b moves up
    assert spans(out.tracks[0]) == [(10, 30), (40, 60)] and out.tracks[0].clips[0].skip == 20
    out = edits.trimmed(s, set(), a.id, True, -10, ripple=True)  # 10 more frames in front; b moves later
    assert spans(out.tracks[0]) == [(10, 50), (60, 80)] and out.tracks[0].clips[0].skip == 0


def test_trimmed_takes_those_that_begin_or_end_together_and_only_as_far_as_all_can_go():
    pic, snd = clip(10, 30, "p", group=BASE + 10, total=40), clip(10, 30, "s", group=BASE + 10, total=34)
    other = clip(10, 30, "o")  # begins there too but isn't asked for
    s = hand(Track(VIDEO, "V", (pic,)), Track(VIDEO, "W", (other,)), Track(SOUND, "S", (snd,)))
    out = edits.trimmed(s, {pic.id, snd.id}, pic.id, False, 20)  # the sound has 4 frames of content, the picture 10
    assert spans(out.tracks[0]) == spans(out.tracks[2]) == [(10, 44)] and spans(out.tracks[1]) == [(10, 40)]
    out = edits.trimmed(s, {pic.id, snd.id}, pic.id, False, 20, True)
    assert spans(out.tracks[0]) == spans(out.tracks[2]) == [(10, 44)]
    out = edits.trimmed(s, {pic.id, snd.id}, pic.id, True, 5)
    assert spans(out.tracks[0]) == spans(out.tracks[2]) == [(15, 40)]
    out = edits.trimmed(s, {pic.id, snd.id, other.id}, pic.id, True, 5)  # the other begins where the picture does: it goes along
    assert spans(out.tracks[1]) == [(15, 40)]
    out = edits.trimmed(s, {pic.id}, pic.id, False, 3)  # its sound isn't named: it stays
    assert spans(out.tracks[0]) == [(10, 43)] and spans(out.tracks[2]) == [(10, 40)]


def test_trimmed_locked_track_is_refused_whole():
    a = clip(10, 20, "a", group=BASE + 11)
    b = clip(10, 20, "b", group=BASE + 11)
    s = hand(Track(VIDEO, "V", (a,)), Track(SOUND, "S", (b,), locked=True))
    for ripple in (False, True):
        with pytest.raises(seq.CantDo):
            edits.trimmed(s, {a.id, b.id}, a.id, True, 3, ripple)


def test_trimmed_a_clip_that_is_gone_is_cant_do():
    s = hand(Track(VIDEO, "V", (clip(0, 10),)))
    with pytest.raises(seq.CantDo):
        edits.trimmed(s, set(), BASE + 4999, True, 3)


def test_trimmed_keeps_the_fades_at_their_length():
    c = clip(10, 40, "a", skip=0, total=100)
    s = seq.fade(hand(Track(VIDEO, "V", (c,))), c.id, 6, 9)
    for left, by, ripple in ((True, 8, False), (False, -5, False), (False, 20, False), (True, -3, True), (False, 7, True)):
        out = edits.trimmed(s, set(), c.id, left, by, ripple)
        t = out.tracks[0]
        assert seq.fades(t, t.clips[0]) == (6, 9), (left, by, ripple)


def test_trimmed_ripple_keeps_transitions_where_clips_touch_again():
    a, b, c = clip(0, 20, "a", total=50), clip(20, 20, "b"), clip(40, 20, "c")
    s = seq.join(hand(Track(VIDEO, "V", (a, b, c))), b.id, length=8)
    out = edits.trimmed(s, set(), a.id, False, -5, ripple=True)
    t = out.tracks[0]
    assert spans(t) == [(0, 15), (15, 35), (35, 55)] and [(j.left, j.right) for j in t.joins] == [(b.id, c.id)]


def test_trimmed_ripple_blocked_by_another_track_closes_only_as_far_as_there_is_room():
    a, other = clip(10, 40, "a"), clip(30, 15, "o")  # `o` is in the last 20 frames of a (30 to 45)
    after = clip(60, 10, "z")
    s = hand(Track(VIDEO, "V", (a, after)), Track(VIDEO, "W", (other,)))
    out = edits.trimmed(s, set(), a.id, False, -30, ripple=True)  # shorter by 30: 50 down to 20; room only from 45 to 50
    assert spans(out.tracks[0]) == [(10, 20), (55, 65)] and spans(out.tracks[1]) == [(30, 45)]


@pytest.mark.parametrize("seed", range(6))
def test_each_slip_slide_by_hand_and_random(seed):
    rng = random.Random(seed)
    for k in range(40):
        s = gen(rng)
        some = pick(rng, s, 1, unlocked_only=True)
        if not some:
            continue
        c = some[0]
        ids = [x.id for x in (with_group(s, [c.id]) and [x for _, x in s.clips() if x.id in with_group(s, [c.id])])]
        locked_in = any(t.locked for t, x in s.clips() if x.id in ids)
        by = rng.randint(-25, 25)
        where = {x.id: t for t, x in s.clips()}
        clamps = []
        for i in ids:
            x = next(y for _, y in s.clips() if y.id == i)
            clamps.append(min(max(by, -x.before), x.beyond))
        eff = min(clamps, key=abs)
        base = [it for it in items_of(s) if it[3].id not in ids]
        new = [(where[i].id, x.at, x.end, x, -eff) for i in ids for x in [next(y for _, y in s.clips() if y.id == i)]]
        out = run(seed, s, locked_in, edits.each, ids, seq.slip, by)
        if out is not None:
            assert frames(out) == build(base + new), f"seed {seed}.{k}"
        # slide: whatever distance it settles on, everything asked for goes by it, and every frame that is shown is still shown
        out = None
        try:
            out = edits.each(s, ids, seq.slide, by)
        except seq.CantDo:
            assert locked_in, f"seed {seed}.{k}"
            continue
        if out is not None:
            valid(out)
            moved_by = {out.find(i)[1].at - next(y for _, y in s.clips() if y.id == i).at for i in ids}
            assert len(moved_by) == 1
            e = moved_by.pop()
            assert abs(e) <= abs(by) and e * by >= 0, f"seed {seed}.{k}"
            for i in ids:
                x = next(y for _, y in s.clips() if y.id == i)
                n = out.find(i)[1]
                assert [content(n, f) for f in range(n.at, n.end)] == [content(x, f - e) for f in range(n.at, n.end)] and n.length == x.length, f"seed {seed}.{k}"


def test_slip_and_slide_by_hand():
    a, b, c = clip(0, 20, "a", total=30), clip(20, 20, "b", skip=10, total=60), clip(40, 20, "c", total=35)
    s = hand(Track(VIDEO, "V", (a, b, c)))
    out = edits.each(s, [b.id], seq.slip, 4)  # later content in the same place
    assert spans(out.tracks[0]) == [(0, 20), (20, 40), (40, 60)] and out.tracks[0].clips[1].skip == 14
    out = edits.each(s, [b.id], seq.slip, -99)  # 10 frames of content before it
    assert out.tracks[0].clips[1].skip == 0
    out = edits.each(s, [b.id], seq.slip, 99)  # 60 - 10 - 20 after
    assert out.tracks[0].clips[1].skip == 40
    out = edits.each(s, [b.id], seq.slide, 5)  # a gets 5 longer (it has 10 hidden frames after), c 5 shorter
    assert spans(out.tracks[0]) == [(0, 25), (25, 45), (45, 60)] and out.tracks[0].clips[2].skip == 5
    out = edits.each(s, [b.id], seq.slide, 50)  # c has 20 frames, one stays; a has 10 hidden: 10
    assert spans(out.tracks[0]) == [(0, 30), (30, 50), (50, 60)]
    out = edits.each(s, [b.id], seq.slide, -9)  # a: 20 - 1 = 19 at most; c has 5 hidden frames in front of it? 35 total, skip 0: none
    assert spans(out.tracks[0]) == [(0, 20), (20, 40), (40, 60)]  # c can't get longer to the left
    with pytest.raises(seq.CantDo):
        edits.each(replace(s, tracks=(replace(s.tracks[0], locked=True),)), [b.id], seq.slip, 1)
    # two clips asked for: both by what the one with less room allows
    p, q = clip(0, 10, "p", total=15), clip(0, 10, "q", total=30)
    s2 = hand(Track(VIDEO, "V", (p,)), Track(VIDEO, "W", (q,)))
    out = edits.each(s2, [p.id, q.id], seq.slip, 9)
    assert out.tracks[0].clips[0].skip == out.tracks[1].clips[0].skip == 5


def test_each_of_nothing_is_nothing():
    s = hand(Track(VIDEO, "V", (clip(0, 5),)))
    assert edits.each(s, [], seq.slip, 3) == s


def test_rolled_by_hand():
    a, b = clip(0, 20, "a", total=30), clip(20, 20, "b", skip=6, total=40)
    s = hand(Track(VIDEO, "V", (a, b)))
    out = edits.rolled(s, {a.id}, 20, 5)
    assert spans(out.tracks[0]) == [(0, 25), (25, 40)] and out.tracks[0].clips[1].skip == 11
    out = edits.rolled(s, {b.id}, 20, -4)  # given by the clip that begins there
    assert spans(out.tracks[0]) == [(0, 16), (16, 40)] and out.tracks[0].clips[1].skip == 2
    out = edits.rolled(s, {a.id}, 20, 50)  # a has 10 frames after its end
    assert spans(out.tracks[0]) == [(0, 30), (30, 40)]
    out = edits.rolled(s, {a.id}, 20, -50)  # b has 6 before: a clip can't be longer than it has content
    assert spans(out.tracks[0]) == [(0, 14), (14, 40)]
    with pytest.raises(seq.CantDo):
        edits.rolled(s, {a.id}, 19, 1)  # no cut at 19
    with pytest.raises(seq.CantDo):
        edits.rolled(s, {b.id}, 40, 1)
    with pytest.raises(seq.CantDo):
        edits.rolled(s, set(), 20, 1)
    with pytest.raises(seq.CantDo):
        edits.rolled(replace(s, tracks=(replace(s.tracks[0], locked=True),)), {a.id}, 20, 1)


def test_rolled_all_the_cuts_of_the_clips_asked_for_by_what_all_allow():
    a1, b1 = clip(0, 20, "a1", total=40), clip(20, 20, "b1", skip=10, total=40)
    a2, b2 = clip(0, 20, "a2", total=22, group=BASE + 20), clip(20, 20, "b2", skip=10, total=40, group=BASE + 21)
    s = hand(Track(VIDEO, "V", (a1, b1)), Track(SOUND, "S", (a2, b2)), Track(SOUND, "T", (clip(0, 20, "x", total=20), clip(25, 5, "y"))))
    out = edits.rolled(s, {a1.id, a2.id}, 20, 8)  # a2 has only 2 frames after its end; the third track has a gap there and isn't asked for
    assert spans(out.tracks[0]) == spans(out.tracks[1]) == [(0, 22), (22, 40)]
    assert spans(out.tracks[2]) == [(0, 20), (25, 30)]


@pytest.mark.parametrize("seed", range(5))
def test_rolled_random(seed):
    rng = random.Random(seed)
    for k in range(50):
        s = gen(rng)
        cuts = [(t, a, b) for t in s.tracks for a, b in itertools.pairwise(t.clips) if a.end == b.at]
        if not cuts:
            continue
        a = rng.choice(cuts)[1]
        own = with_group(s, [a.id])
        cut, by = a.end, rng.randint(-25, 25)
        pairs = [(x, y) for u in s.tracks if any(c.id in own for c in u.clips) for x, y in itertools.pairwise(u.clips) if x.end == y.at == cut]
        blocked = any(u.locked for u in s.tracks if any(c.id in own for c in u.clips) and any(x.end == y.at == cut for x, y in itertools.pairwise(u.clips)))
        eff = min((min(max(by, 1 - x.length, -y.before), x.beyond, y.length - 1) for x, y in pairs), key=abs)
        where = {c.id: u for u, c in s.clips()}
        ids = {x.id for x, _ in pairs} | {y.id for _, y in pairs}
        new = [(where[x.id].id, x.at, x.end + eff, x, 0) for x, _ in pairs] + [(where[y.id].id, y.at + eff, y.end, y, 0) for _, y in pairs]
        out = run(seed, s, blocked, edits.rolled, own, cut, by)
        if out is not None:
            assert frames(out) == build([it for it in items_of(s) if it[3].id not in ids] + new), f"seed {seed}.{k}"


# ---------------------------------------------------------------- side_by_side


def test_side_by_side_by_hand():
    s = seq.new_sequence()  # V1 V2 S1 S2
    v, a = clip(10, 20, "v", group=BASE + 30), clip(10, 20, "a", group=BASE + 30)
    out = edits.side_by_side(s, s.tracks[1].id, [v], [a])  # asked for V2: the sound goes on S2
    assert [spans(t) for t in out.tracks] == [[], [(10, 30)], [], [(10, 30)]]
    out = edits.side_by_side(s, s.tracks[2].id, [v], [a])  # a sound track: the picture on the same row
    assert [spans(t) for t in out.tracks] == [[(10, 30)], [], [(10, 30)], []]
    out = edits.side_by_side(s, 0, [v], [a])  # no track asked for: the first
    assert [spans(t) for t in out.tracks] == [[(10, 30)], [], [(10, 30)], []]
    locked = replace(s, tracks=(replace(s.tracks[0], locked=True), *s.tracks[1:]))
    out = edits.side_by_side(locked, locked.tracks[0].id, [v], [a])  # asked for a locked one: the first that isn't
    assert [spans(t) for t in out.tracks] == [[], [(10, 30)], [], [(10, 30)]]
    out = edits.side_by_side(s, s.tracks[0].id, [], [a])  # only sound: no video track touched
    assert [spans(t) for t in out.tracks] == [[], [], [(10, 30)], []]
    out = edits.side_by_side(s, s.tracks[0].id, [v], [])
    assert [spans(t) for t in out.tracks] == [[(10, 30)], [], [], []]


def test_side_by_side_adds_the_tracks_the_row_needs():
    s = hand(Track(VIDEO, "Video 1"), Track(SOUND, "Sound 1"), Track(SOUND, "Sound 2"), Track(SOUND, "Sound 3"))
    v, a = clip(0, 10, "v"), clip(0, 10, "a")
    out = edits.side_by_side(s, s.tracks[3].id, [v], [a])  # the third sound track: the picture needs a third video track
    assert [(t.kind, t.name, spans(t)) for t in out.tracks] == [
        (VIDEO, "Video 1", []), (VIDEO, "Video 2", []), (VIDEO, "Video 3", [(0, 10)]),
        (SOUND, "Sound 1", []), (SOUND, "Sound 2", []), (SOUND, "Sound 3", [(0, 10)])]
    assert [t.id for t in out.tracks if t.kind == SOUND] == [t.id for t in s.tracks[1:]]
    out = edits.side_by_side(s, s.tracks[0].id, [], [a])  # only sound, on row 0: no video track is added
    assert sum(t.kind == VIDEO for t in out.tracks) == 1


def test_side_by_side_over_what_is_there_and_locked():
    s = hand(Track(VIDEO, "V", (clip(0, 30, "old"),)), Track(SOUND, "S", (clip(0, 30, "olds"),)))
    v, a = clip(10, 10, "v"), clip(10, 10, "a")
    out = edits.side_by_side(s, s.tracks[0].id, [v], [a])
    assert [(c.source, c.at, c.end) for c in out.tracks[0].clips] == [("old", 0, 10), ("v", 10, 20), ("old", 20, 30)]
    assert [(c.source, c.at, c.end) for c in out.tracks[1].clips] == [("olds", 0, 10), ("a", 10, 20), ("olds", 20, 30)]
    only = replace(s, tracks=(replace(s.tracks[0], locked=True), s.tracks[1]))
    with pytest.raises(seq.CantDo):  # nothing is free: the first, which is locked
        edits.side_by_side(only, only.tracks[0].id, [v], [a])


@pytest.mark.parametrize("seed", range(5))
def test_side_by_side_random(seed):
    rng = random.Random(seed)
    for k in range(50):
        s = gen(rng)
        tid = rng.choice([0, *(t.id for t in s.tracks)])
        v = [clip(a, 8, f"v{k}.{a}") for a in rng.sample((0, 12, 30), rng.randint(0, 2))]
        a = [clip(x.at, 8, f"a{k}.{x.at}") for x in v]
        if rng.random() < 0.3:
            a = a[:1]
        if not v and not a:
            continue
        kinds = {kd: [t for t in s.tracks if t.kind == kd] for kd in (VIDEO, SOUND)}
        t = s.track(tid)
        if t is None or t.locked:
            row = next((i for i, x in enumerate(kinds[VIDEO if v else SOUND]) if not x.locked), 0)
        else:
            row = kinds[t.kind].index(t)
        counts = {kd: max(len(kinds[kd]), row + 1) if (v if kd == VIDEO else a) else len(kinds[kd]) for kd in kinds}
        dest = {kd: (kinds[kd][row] if row < len(kinds[kd]) else None) for kd in kinds}
        blocked = any(dest[kd] is not None and dest[kd].locked for kd, cl in ((VIDEO, v), (SOUND, a)) if cl)
        out = run(seed, s, blocked, edits.side_by_side, tid, v, a)
        if out is None:
            continue
        assert {kd: sum(x.kind == kd for x in out.tracks) for kd in kinds} == counts, f"seed {seed}.{k}"
        assert [x.kind for x in out.tracks] == sorted((x.kind for x in out.tracks), key=lambda q: q != VIDEO)
        olds = {x.id for x in s.tracks}
        mine = [x for x in out.tracks if x.id in olds]
        assert [x.id for x in mine] == [x.id for x in s.tracks]
        want = [it for it in items_of(s)]
        outk = {kd: [x for x in out.tracks if x.kind == kd] for kd in kinds}
        for kd, cl in ((VIDEO, v), (SOUND, a)):
            for c in cl:
                want.append((outk[kd][row].id, c.at, c.end, c, 0))
        for x in out.tracks:
            if x.id not in olds:
                assert x.clips == () or x in (outk[VIDEO][row], outk[SOUND][row] if len(outk[SOUND]) > row else x)
        assert {tid2: m for tid2, m in frames(out).items() if tid2 in olds} == {tid2: m for tid2, m in build(want).items() if tid2 in olds}, f"seed {seed}.{k}"
        new_frames = {tid2: m for tid2, m in frames(out).items() if tid2 not in olds}
        assert new_frames == {tid2: m for tid2, m in build(want).items() if tid2 not in olds}
        assert same_tracks(s, out, [x.id for x in s.tracks if x.locked])


# ---------------------------------------------------------------- sped


def test_sped_by_hand():
    a, b = clip(10, 20, "a", total=40), clip(30, 10, "b")  # a plays 20 frames of the 40
    s = hand(Track(VIDEO, "V", (a, b)), Track(SOUND, "S", (clip(10, 20, "as", total=40, group=0), clip(30, 30, "tail")), ), markers=[seq.Marker(35), seq.Marker(5)])
    c = replace(a, group=BASE + 40)
    s = hand(Track(VIDEO, "V", (c, b)), Track(SOUND, "S", (replace(clip(10, 20, "as", total=40), group=BASE + 40), clip(30, 30, "tail"))), markers=[seq.Marker(35), seq.Marker(5)])
    out = edits.sped(s, [c.id, s.tracks[1].clips[0].id], 2.0)  # twice as fast: 10 frames, the rest 10 earlier
    assert spans(out.tracks[0]) == [(10, 20), (20, 30)] and spans(out.tracks[1]) == [(10, 20), (20, 50)]
    assert [m.at for m in out.markers] == [25, 5]
    assert out.tracks[0].clips[0].speed == 2.0 and out.tracks[0].clips[0].total == 20 and out.tracks[0].clips[0].skip == 0
    out = edits.sped(s, [c.id, s.tracks[1].clips[0].id], 0.5)  # half: 40 frames, the rest 20 later
    assert spans(out.tracks[0]) == [(10, 50), (50, 60)] and spans(out.tracks[1]) == [(10, 50), (50, 80)]
    assert [m.at for m in out.markers] == [55, 5]
    out = edits.sped(s, [c.id], 2.0)  # the sound isn't asked for: the other track has no room to close, nothing after the sound moves
    assert spans(out.tracks[0]) == [(10, 20), (30, 40)]  # the sound, 10 to 30, is in the way: nothing closes
    with pytest.raises(seq.CantDo):
        edits.sped(s, [c.id], 0.0)
    with pytest.raises(seq.CantDo):
        edits.sped(s, [c.id], 1000)
    with pytest.raises(seq.CantDo):
        edits.sped(replace(s, tracks=(replace(s.tracks[0], clips=(replace(c, speed=(seq.Key(0, 1.0), seq.Key(5, 2.0))), b)), s.tracks[1])), [c.id], 2.0)
    assert edits.sped(s, [], 3.0) == s


def test_sped_backwards_plays_the_last_picture_first():
    a = Clip(0, 30, seq.FILE, "a", start=1.0, total=30)  # source seconds 1.0 to 2.0 at 30 a second
    s = hand(Track(VIDEO, "V", (a,)))
    out = edits.sped(s, [a.id], -1.0)
    c = out.tracks[0].clips[0]
    assert (c.at, c.length, c.speed, c.total) == (0, 30, -1.0, 30)
    assert [round(c.source_time(f, RATE), 6) for f in (0, 29)] == [round(1 + 29 / 30, 6), 1.0]
    assert [content(c, f)[-1] for f in (0, 1, 29)] == [round(1 + 29 / 30, 6), round(1 + 28 / 30, 6), 1.0]
    twice = edits.sped(out, [c.id], 1.0)  # and forwards again: the same as it was
    assert frames(twice) == frames(s)
    fast = edits.sped(s, [a.id], -2.0)
    f = fast.tracks[0].clips[0]
    assert f.length == 15 and content(f, 0)[-1] == round(1 + 29 / 30, 6) and abs(content(f, 14)[-1] - (1 + 1 / 30)) < 1e-6


def test_sped_two_stretches_each_moves_what_follows_once():
    a, b, c = clip(0, 10, "a", total=20), clip(10, 10, "b", total=20), clip(25, 10, "c")
    s = hand(Track(VIDEO, "V", (a, b, c)), Track(SOUND, "S", (clip(0, 10, "a2", total=20), clip(10, 10, "b2", total=20), clip(25, 10, "c2"))))
    out = edits.sped(s, [a.id, b.id, s.tracks[1].clips[0].id, s.tracks[1].clips[1].id], 0.5)  # each twice as long: 20, 20; c 20 frames later
    assert spans(out.tracks[0]) == spans(out.tracks[1]) == [(0, 20), (20, 40), (45, 55)]


def test_sped_shorter_stretches_close_up_from_the_end_without_confusing_the_ones_before():
    a, b, c = clip(0, 10, "a", total=20), clip(10, 10, "b", total=20), clip(25, 10, "c")
    snd = [clip(0, 10, "a2", total=20), clip(10, 10, "b2", total=20), clip(25, 10, "c2")]
    s = hand(Track(VIDEO, "V", (a, b, c)), Track(SOUND, "S", tuple(snd)))
    out = edits.sped(s, [a.id, b.id, snd[0].id, snd[1].id], 2.0)  # 5 frames each: c comes up by 10
    assert spans(out.tracks[0]) == spans(out.tracks[1]) == [(0, 5), (5, 10), (15, 25)]
    # one of two that begin and end together limits nothing: the longer sets what comes after
    p, q = clip(0, 10, "p", total=10), clip(0, 10, "q", total=100)
    after = clip(10, 10, "z")
    s = hand(Track(VIDEO, "V", (p, after)), Track(VIDEO, "W", (q,)))
    out = edits.sped(s, [p.id, q.id], 0.5)  # both twice as long: what follows comes along
    assert spans(out.tracks[0]) == [(0, 20), (20, 30)] and spans(out.tracks[1]) == [(0, 20)]


def test_sped_stretches_far_apart_are_worked_from_the_last_one_so_the_first_never_shifts_the_next():
    a, b, c = clip(0, 10, "a", total=40), clip(20, 10, "b", total=40), clip(40, 10, "c")
    s = hand(Track(VIDEO, "V", (a, b, c)))
    out = edits.sped(s, [a.id, b.id], 0.5)  # both twice as long
    assert spans(out.tracks[0]) == [(0, 20), (30, 50), (60, 70)] and [k.id for k in out.tracks[0].clips] == [a.id, b.id, c.id]
    out = edits.sped(s, [a.id, b.id], 2.0)  # both half as long
    assert spans(out.tracks[0]) == [(0, 5), (15, 20), (30, 40)]


def test_sped_keeps_transitions_where_clips_touch_again():
    a, b = clip(0, 20, "a", total=40), clip(20, 20, "b")
    s = seq.join(hand(Track(VIDEO, "V", (a, b))), a.id, length=8)
    out = edits.sped(s, [a.id], 2.0)
    assert spans(out.tracks[0]) == [(0, 10), (10, 30)] and [(j.left, j.right) for j in out.tracks[0].joins] == [(a.id, b.id)]


def test_sped_leaves_a_locked_track_alone():
    a = clip(0, 20, "a", total=40)
    s = hand(Track(VIDEO, "V", (a,), locked=True))
    with pytest.raises(seq.CantDo):
        edits.sped(s, [a.id], 2.0)


def test_sped_a_clip_that_is_gone_is_cant_do():
    with pytest.raises(seq.CantDo):
        edits.sped(hand(Track(VIDEO, "V", (clip(0, 5),))), [BASE + 4998], 2.0)


@pytest.mark.parametrize("seed", range(5))
def test_sped_random(seed):
    rng = random.Random(seed)
    for k in range(50):
        s = gen(rng)
        some = [c for t, c in s.clips() if not t.locked and c.kind == seq.FILE and not isinstance(c.speed, tuple)]
        if not some:
            continue
        c = rng.choice(some)
        ids = [x.id for t, x in s.clips() if not t.locked and (x.at, x.end) == (c.at, c.end)]
        speed = rng.choice((0.5, 2.0, 3.0, 1.0, -1.0, -2.0, 0.25, 1.5, 100.0, 0.001, 150))
        bad = not 0.01 <= abs(speed) <= 100
        out = run(seed, s, bad, edits.sped, ids, speed)
        if out is None:
            continue
        olds = {i: x for _, x in s.clips() for i in [x.id] if i in ids}
        news = {i: out.find(i)[1] for i in ids}
        a, b = c.at, c.end
        n = max(x.length for x in news.values())
        assert all(x.at == a and x.speed == float(speed) for x in news.values())
        for i, x in news.items():
            o = olds[i]
            k_ = abs(o.speed / speed)
            if o.total:
                assert x.total == max(1, math.floor(o.total * k_ + 1e-9)), (seed, k)
            if not o.total and o.speed * speed < 0:
                continue  # a clip without end has no last picture to begin with
            # the content it covers is what it covered (within the frames the rounding of the length and the start are worth)
            tol = (abs(o.speed) + 2 * abs(speed)) / 30 * 1.01 + 1e-6
            x_lo, x_hi = sorted((second(x, x.at), second(x, x.end)))
            o_lo, o_hi = sorted((second(o, o.at), second(o, o.end)))
            assert abs(x_lo - o_lo) <= tol, (seed, k, "start")
            assert abs(x_hi - o_hi) <= tol, (seed, k, "end")
        delta = n - (b - a)
        base = [it for it in items_of(s) if it[3].id not in ids]
        new = [(out.find(i)[0].id, x.at, x.end, x, 0) for i, x in news.items()]
        un = unlocked_ids(s)
        shift = delta if delta > 0 else -free_gap(base + new, un, b, -delta)
        want_others = (shifted(base, b, shift, un) if shift else base)
        got = frames(out)
        want = build(want_others)
        for tid, m in want.items():
            for f, v in m.items():
                assert got.get(tid, {}).get(f) == v, (seed, k, tid, f)
        assert marks(out) == [(m.at, m.text) for m in out.markers]
        assert same_tracks(s, out, [t.id for t in s.tracks if t.locked])
        valid(out)


# ---------------------------------------------------------------- cut_at, without


def test_cut_at_by_hand():
    pic, snd = clip(10, 40, "p", group=BASE + 50), clip(10, 40, "s", group=BASE + 50)
    other = clip(0, 100, "o")
    s = hand(Track(VIDEO, "V", (pic,)), Track(VIDEO, "W", (other,)), Track(SOUND, "S", (snd,)))
    out = edits.cut_at(s, [pic.id], [30, 20, 20, 5, 50, 10, 99])  # the sound goes with it; 5, 10, 50, 99 aren't inside
    assert spans(out.tracks[0]) == spans(out.tracks[2]) == [(10, 20), (20, 30), (30, 50)] and spans(out.tracks[1]) == [(0, 100)]
    assert out.tracks[0].clips[0].id == pic.id and out.tracks[2].clips[0].id == snd.id  # the first piece keeps the number
    assert [c.skip for c in out.tracks[0].clips] == [0, 10, 20]
    g = [c.group for c in out.tracks[0].clips]
    assert g[0] == pic.group and len(set(g)) == 3 and [c.group for c in out.tracks[2].clips] == g
    assert edits.cut_at(s, [pic.id], []) == s
    locked = replace(s, tracks=(*s.tracks[:2], replace(s.tracks[2], locked=True)))
    out = edits.cut_at(locked, [pic.id], [30])  # the locked one is left whole
    assert spans(out.tracks[0]) == [(10, 30), (30, 50)] and out.tracks[2] == locked.tracks[2]


@pytest.mark.parametrize("seed", range(5))
def test_cut_at_random(seed):
    rng = random.Random(seed)
    for k in range(50):
        s = gen(rng)
        some = pick(rng, s, rng.choice((1, 2)))
        if not some:
            continue
        ids = [c.id for c in some]
        fs = [rng.randint(0, 100) for _ in range(rng.randint(0, 4))]
        out = run(seed, s, False, edits.cut_at, ids, fs)
        assert frames(out) == frames(s), f"seed {seed}.{k}: what is shown changed"
        closure = seq.together(s, ids)
        for t in s.tracks:
            want = []
            for c in t.clips:
                cuts = sorted({f for f in fs if c.at < f < c.end}) if c.id in closure and not t.locked else []
                edge = [c.at, *cuts, c.end]
                want += list(itertools.pairwise(edge))
            assert spans(out.track(t.id)) == want, f"seed {seed}.{k}"
        assert same_tracks(s, out, [t.id for t in s.tracks if t.locked])
        assert len({c.id for _, c in out.clips()}) == sum(len(t.clips) for t in out.tracks)
        whole = {g for g in {c.group for _, c in s.clips() if c.group} if not any(t.locked for t, c in s.clips() if c.group == g)}
        groups_in_step(out, whole)
        for t, c in s.clips():  # the first piece is the clip
            if c.id in closure:
                assert out.find(c.id)[1].at == c.at and out.find(c.id)[0].id == t.id


def test_cut_at_no_clips_cuts_nothing():
    s = hand(Track(VIDEO, "V", (clip(10, 40, "p"),)))
    assert edits.cut_at(s, [], [30]) == s


def test_without_by_hand():
    a, b = clip(0, 100, "a"), clip(40, 30, "b")
    title = Clip(0, 100, seq.TITLE, "", data=(("text", "hi"),))
    s = hand(Track(VIDEO, "V", (a,)), Track(VIDEO, "W", (b,)), Track(VIDEO, "T", (title,)), markers=[seq.Marker(10), seq.Marker(35), seq.Marker(60)])
    out = edits.without(s, [(30, 50)])  # 20 frames out of every track, what is after moves up
    assert [(c.source, c.at, c.end, c.skip) for c in out.tracks[0].clips] == [("a", 0, 30, 0), ("a", 30, 80, 50)]
    assert [(c.source, c.at, c.end, c.skip) for c in out.tracks[1].clips] == [("b", 30, 50, 10)]
    assert [(c.at, c.end) for c in out.tracks[2].clips] == [(0, 80)]  # the title goes on as one clip, with its own number
    assert out.tracks[2].clips[0].id == title.id
    assert [m.at for m in out.markers] == [10, 40]  # the one inside (35) goes
    out = edits.without(s, [(5, 5), (9, 3)])
    assert out == s
    out = edits.without(s, [(10, 20), (60, 70), (15, 25)])  # from the end; the two that touch are taken one after the other
    assert out.end == 70  # each one 10 frames, one after the other on the timeline as it is by then
    assert edits.without(s, []) == s
    kept = replace(s, tracks=(s.tracks[0], replace(s.tracks[1], locked=True), s.tracks[2]))
    out = edits.without(kept, [(30, 50)])
    assert out.tracks[1] == kept.tracks[1] and out.end == 80 and spans(out.tracks[0]) == [(0, 30), (30, 80)]


def test_without_does_not_join_halves_of_files_or_clips_with_keys():
    f = clip(0, 60, "f")
    keyed = replace(Clip(0, 60, seq.COLOUR, "", data=(("rgb", "red"),)), settings=(("opacity", (seq.Key(0, 50.0), seq.Key(40, 80.0))),))
    plain = Clip(0, 60, seq.TITLE, "", data=(("text", "x"),))
    other = replace(Clip(0, 60, seq.COLOUR, "", data=(("rgb", "red"),)), off=True)
    s = hand(Track(VIDEO, "V", (f,)), Track(VIDEO, "W", (keyed,)), Track(VIDEO, "X", (plain,)), Track(VIDEO, "Y", (other,)))
    out = edits.without(s, [(20, 30)])
    assert [spans(t) for t in out.tracks] == [[(0, 20), (20, 50)], [(0, 20), (20, 50)], [(0, 50)], [(0, 50)]]
    assert out.tracks[3].clips[0].off  # what is the same is joined, with what it was


def test_without_a_stretch_joins_what_comes_after_it_with_the_join_of_the_left_half():
    t = Clip(0, 40, seq.TITLE, "", data=(("text", "x"),))
    nxt = clip(40, 20, "n")
    s = seq.join(hand(Track(VIDEO, "V", (t, nxt))), t.id, length=8)
    out = edits.without(s, [(10, 20)])
    assert spans(out.tracks[0]) == [(0, 30), (30, 50)] and [(j.left, j.right) for j in out.tracks[0].joins] == [(t.id, nxt.id)]


def test_without_joins_only_the_halves_of_one_clip_and_only_where_they_touch():
    red = (("rgb", "red"),)
    # two still clips that were two before stay two, even if they look alike and touch after a stretch is taken out
    a, b = Clip(0, 20, seq.COLOUR, "", data=red), Clip(20, 20, seq.COLOUR, "", data=red)
    other = clip(50, 40, "f")
    s = hand(Track(VIDEO, "V", (a, b)), Track(VIDEO, "W", (other,)))
    out = edits.without(s, [(60, 70)])
    assert spans(out.tracks[0]) == [(0, 20), (20, 40)] and [c.id for c in out.tracks[0].clips] == [a.id, b.id]
    # the right half of one is no part of the clip before it, though it looks the same and ends where this begins
    z, y = Clip(0, 20, seq.COLOUR, "", data=red, off=True), Clip(20, 40, seq.COLOUR, "", data=red)
    s = hand(Track(VIDEO, "V", (z, y)))
    out = edits.without(s, [(20, 30)])  # the right half of y comes to 20, where z ends
    assert [(c.at, c.end, c.off) for c in out.tracks[0].clips] == [(0, 20, True), (20, 50, False)]
    out = edits.without(s, [(25, 30)])  # inside y: the halves are one clip again, with the number of the left one
    assert [(c.at, c.end, c.off) for c in out.tracks[0].clips] == [(0, 20, True), (20, 55, False)] and out.tracks[0].clips[1].id == y.id
    # a gap stays a gap: z ends at 10, the right half of y ends up at 15
    z, y = Clip(0, 10, seq.COLOUR, "", data=red), Clip(20, 40, seq.COLOUR, "", data=red)
    s = hand(Track(VIDEO, "V", (z, y)))
    out = edits.without(s, [(15, 40)])
    assert spans(out.tracks[0]) == [(0, 10), (15, 35)]


def without_expected(s, spans_):
    items = items_of(s)
    un = unlocked_ids(s)
    ms = [m.at for m in s.markers]
    for a, b in sorted(spans_, reverse=True):
        if a >= b:
            continue
        keep = []
        for it in items:
            tid, x, y, c, sh = it
            if tid not in un or y <= a or x >= b:
                keep.append(it)
                continue
            if x < a:
                keep.append((tid, x, a, c, sh))
            if y > b:
                keep.append((tid, b, y, c, sh))
        items = shifted(keep, b, -(b - a), un)
        ms = [m - (b - a) if m >= b else m for m in ms if not a <= m < b]
    return build(items), ms


@pytest.mark.parametrize("seed", range(5))
def test_without_random(seed):
    rng = random.Random(seed)
    for k in range(50):
        s = gen(rng)
        sp = [(a, a + rng.randint(-3, 25)) for a in (rng.randint(0, 100) for _ in range(rng.randint(0, 3)))]
        out = run(seed, s, False, edits.without, sp)
        want, ms = without_expected(s, sp)
        assert frames(out) == want, f"seed {seed}.{k}: {sp}"
        assert [m.at for m in out.markers] == ms, f"seed {seed}.{k}"
        assert same_tracks(s, out, [t.id for t in s.tracks if t.locked])
        # a still picture, title or colour that goes on after a stretch is one clip again; files stay cut where they were cut
        for t in out.tracks:
            if t.locked:
                continue
            for x, y in itertools.pairwise(t.clips):
                if x.end == y.at and x.kind not in (seq.FILE, seq.SEQUENCE):
                    assert (x.data, x.settings) != (y.data, y.settings) or x.id in {c.id for _, c in s.clips()} and y.id in {c.id for _, c in s.clips()}


# ---------------------------------------------------------------- nested, cameras, angles, switched, side_by_side_view


def flat(p: seq.Project, s: seq.Sequence, f: int):
    """Everything that shows at frame f, from every track, with a sequence's own clips worked out down to files."""
    out = []
    for t in s.tracks:
        c = t.at(f)
        if c is None:
            continue
        if c.kind == seq.SEQUENCE:
            inner = p.find(int(c.source))
            g = f - c.at + c.skip
            out += [(t.kind, *x[1:]) for x in flat(p, replace(inner, tracks=tuple(u for u in inner.tracks if u.kind == t.kind)), g)]
        else:
            out.append((t.kind, *content(c, f, s.rate)))
    return sorted(out, key=repr)


def project_of(s):
    return seq.Project((s,), s.id)


def test_nested_by_hand():
    a, snd = clip(10, 30, "a", group=BASE + 60), clip(10, 30, "as", group=BASE + 60)
    keep = clip(50, 10, "k")
    s = hand(Track(VIDEO, "V1", (a, keep)), Track(SOUND, "S1", (snd,)))
    p = project_of(s)
    q, new = edits.nested(p, s, {a.id, snd.id}, "Nest")
    out = q.sequence
    assert len(q.sequences) == 2 and len(new) == 2
    inner = q.sequences[1]
    assert inner.name == "Nest" and (inner.width, inner.rate) == (1920, RATE)
    assert [(t.kind, spans(t)) for t in inner.tracks] == [(VIDEO, [(0, 30)]), (SOUND, [(0, 30)])]
    assert [c.id for c in out.tracks[0].clips][1] == keep.id
    n = out.tracks[0].clips[0]
    assert (n.at, n.length, n.kind, n.source, n.total, n.name) == (10, 30, seq.SEQUENCE, str(inner.id), 30, "Nest")
    assert out.tracks[1].clips[0].kind == seq.SEQUENCE and out.tracks[1].clips[0].group == n.group
    assert new == {n.id, out.tracks[1].clips[0].id}
    for f in range(70):
        assert flat(q, out, f) == flat(p, s, f), f
    with pytest.raises(seq.CantDo):
        edits.nested(p, s, set(), "x")
    with pytest.raises(seq.CantDo):
        edits.nested(p, s, {BASE + 4990}, "x")
    with pytest.raises(seq.CantDo):
        edits.nested(p, replace(s, tracks=(replace(s.tracks[0], locked=True), s.tracks[1])), {a.id}, "x")


def test_nested_of_pictures_only_has_a_sound_track_too_and_stays_on_its_track_when_nothing_is_between():
    before, a, after = clip(0, 10, "x"), clip(20, 20, "a"), clip(50, 10, "y")
    s = hand(Track(VIDEO, "V1", (before, a, after)), Track(SOUND, "S1"))
    p = project_of(s)
    q, new = edits.nested(p, s, {a.id}, "N")
    inner = q.sequences[-1]
    assert [(t.kind, spans(t)) for t in inner.tracks] == [(VIDEO, [(0, 20)]), (SOUND, [])] and len(new) == 1
    out = q.sequence
    assert [t.id for t in out.tracks] == [t.id for t in s.tracks] and [c.id for c in out.tracks[0].clips][::2] == [before.id, after.id]
    assert out.tracks[0].clips[1].id in new and spans(out.tracks[0]) == [(0, 10), (20, 40), (50, 60)] and spans(out.tracks[1]) == []
    # the same with only a sound
    snd = clip(5, 30, "s")
    s = hand(Track(VIDEO, "V1"), Track(SOUND, "S1", (snd,)))
    q, new = edits.nested(project_of(s), s, {snd.id}, "N")
    assert [(t.kind, spans(t)) for t in q.sequences[-1].tracks] == [(VIDEO, []), (SOUND, [(0, 30)])] and spans(q.sequence.tracks[1]) == [(5, 35)] and len(new) == 1
    # a solo or hidden track of the sequence doesn't carry into the inner one
    sol = replace(s.tracks[1], solo=True, hidden=False)
    q, _ = edits.nested(project_of(hand(s.tracks[0], sol)), hand(s.tracks[0], sol), {snd.id}, "N")
    assert not any(t.solo or t.locked for t in q.sequences[-1].tracks)


def test_nested_puts_the_new_clip_on_a_track_of_its_own_when_something_not_chosen_lies_between():
    a, b = clip(0, 10, "a"), clip(20, 10, "b")
    mid = clip(10, 10, "mid")
    s = hand(Track(VIDEO, "V1", (a, mid, b)), Track(VIDEO, "V2"), Track(SOUND, "S1"))
    p = project_of(s)
    q, new = edits.nested(p, s, {a.id, b.id}, "N")
    out = q.sequence
    assert [(t.name, spans(t)) for t in out.tracks] == [("V1", [(10, 20)]), ("V2", []), ("Video 3", [(0, 30)]), ("S1", [])]
    assert out.tracks[0].clips[0].id == mid.id and out.tracks[2].clips[0].id in new
    inner = q.sequences[1]
    assert [spans(t) for t in inner.tracks if t.kind == VIDEO] == [[(0, 10), (20, 30)]]
    for f in range(35):
        assert flat(q, out, f) == flat(p, s, f), f


def test_nested_keeps_the_transitions_between_chosen_clips_and_the_order_of_tracks():
    a, b = clip(0, 20, "a"), clip(20, 20, "b")
    lo, hi = clip(5, 10, "lo"), clip(5, 10, "hi")
    s = seq.join(hand(Track(VIDEO, "V1", (a, b)), Track(VIDEO, "V2", (lo,)), Track(VIDEO, "V3", (hi,))), a.id, length=6)
    p = project_of(s)
    q, _ = edits.nested(p, s, {a.id, b.id, lo.id, hi.id}, "N")
    inner = q.sequences[1]
    v = [t for t in inner.tracks if t.kind == VIDEO]
    assert [t.clips[0].source for t in v] == ["a", "lo", "hi"] and [(j.left, j.right) for j in v[0].joins] == [(a.id, b.id)]
    assert len({t.id for t in inner.tracks}) == len(inner.tracks) and not {t.id for t in inner.tracks} & {t.id for t in s.tracks}
    # the new clip is on the lowest picked video track
    assert [t.clips[0].source for t in q.sequence.tracks if t.clips] == [str(inner.id)]
    assert q.sequence.tracks[0].clips[0].kind == seq.SEQUENCE and not q.sequence.tracks[1].clips and not q.sequence.tracks[2].clips


@pytest.mark.parametrize("seed", range(5))
def test_nested_random(seed):
    rng = random.Random(seed)
    for k in range(50):
        s = gen(rng, joins=True)
        some = pick(rng, s, rng.choice((1, 2, 3)))
        if not some:
            continue
        ids = {c.id for c in some} | (seq.together(s, [some[0].id]) if rng.random() < 0.5 else set())
        p = project_of(s)
        blocked = any(t.locked for t, c in s.clips() if c.id in ids)
        before = copy.deepcopy(p)
        try:
            q, new = edits.nested(p, s, ids, "N")
        except seq.CantDo:
            assert blocked, f"seed {seed}.{k}"
            assert p == before
            continue
        assert not blocked and p == before
        out, inner = q.sequence, q.sequences[-1]
        valid(out)
        valid(inner)
        assert [x.id for x in q.sequences[:-1]] == [s.id] and q.active == p.active
        # the same picture and the same sound on every frame as before
        for f in range(s.end + 2):
            assert flat(q, out, f) == flat(p, s, f), f"seed {seed}.{k} frame {f}"
        # what wasn't chosen is where it was
        rest = {c.id for _, c in s.clips()} - ids
        for t, c in s.clips():
            if c.id in rest:
                assert out.find(c.id)[1] == c and out.find(c.id)[0].id == t.id
        assert same_tracks(s, out, [t.id for t in s.tracks if t.locked])
        assert all(out.find(i)[1].kind == seq.SEQUENCE for i in new) and len(new) <= 2
        a_, b_ = min(c.at for _, c in s.clips() if c.id in ids), max(c.end for _, c in s.clips() if c.id in ids)
        assert all((out.find(i)[1].at, out.find(i)[1].end) == (a_, b_) for i in new)
        assert q.sequences[-1].end == b_ - a_ or inner.end <= b_ - a_
        assert {c.source for _, c in out.clips() if c.id in new} == {str(inner.id)}


def shot(path, seconds, width=1920, sounds=True):
    return SimpleNamespace(path=path, seconds=seconds, width=width, sounds=sounds)


def test_cameras_by_hand():
    s = hand(Track(VIDEO, "V"), Track(SOUND, "S"))
    p = project_of(s)
    # 30 a second: camera B began 1.0 s after A, camera C 1.05 s (frame 31.5: the next whole frame, 32; 5 s less 1/60 s of file
    # is 149.5 frames: 149)
    q, pic, snd = edits.cameras(p, s, [(shot("/a.mp4", 10.0), 5.0), (shot("/b.mp4", 8.0), 6.0), (shot("/c.mp4", 5.0, sounds=False), 6.05)], "Show")
    inner = q.sequences[-1]
    assert q.sequences[0] is s and inner.name == "Show"
    assert [(t.kind, t.name, spans(t)) for t in inner.tracks] == [
        (VIDEO, "Camera 1", [(0, 300)]), (VIDEO, "Camera 2", [(30, 270)]), (VIDEO, "Camera 3", [(32, 181)]),
        (SOUND, "Sound 1", [(0, 300)]), (SOUND, "Sound 2", [(30, 270)])]
    assert inner.tracks[2].clips[0].start == pytest.approx(32 / 30 - 1.05, abs=1e-9)
    assert inner.tracks[1].clips[0].start == 0.0
    assert inner.tracks[0].clips[0].group == inner.tracks[3].clips[0].group != inner.tracks[1].clips[0].group
    assert (pic.at, pic.length, pic.kind, pic.source, pic.name) == (0, 300, seq.SEQUENCE, str(inner.id), "Camera 1")
    assert pic.get("camera") == inner.tracks[0].id and snd.get("camera") == inner.tracks[3].id
    assert pic.id != snd.id and snd.length == 300 and pic.group == snd.group != 0
    assert edits.angles(q, pic) == list(inner.tracks[:3])
    # a file that began later than the others is put later; no picture: the clip returned for the picture is the plain one
    q, pic, snd = edits.cameras(p, s, [(shot("/a.wav", 3.0, width=0), 2.0)], "Only sound")
    assert q.sequences[-1].tracks[0].kind == SOUND and pic.get("camera") is None and snd.get("camera") == q.sequences[-1].tracks[0].id
    q, pic, snd = edits.cameras(p, s, [(shot("/a.mp4", 3.0, sounds=False), 2.0)], "Silent")
    assert snd is None and pic.get("camera") == q.sequences[-1].tracks[0].id


def test_cameras_round_to_the_frame_with_a_little_to_spare():
    s = hand(Track(VIDEO, "V"), Track(SOUND, "S"))
    p = project_of(s)
    # a file that ends a hair under a whole number of frames still gets that number: 3.999 s is 119.97 frames
    q, _, _ = edits.cameras(p, s, [(shot("/a", 3.999), 0.0)], "N")
    assert spans(q.sequences[-1].tracks[0]) == [(0, 120)]
    q, _, _ = edits.cameras(p, s, [(shot("/a", 3.9), 0.0)], "N")  # 117.0 exactly
    assert spans(q.sequences[-1].tracks[0]) == [(0, 117)]
    q, _, _ = edits.cameras(p, s, [(shot("/a", 3.95), 0.0)], "N")  # 118.5: the frame that isn't whole is left out
    assert spans(q.sequences[-1].tracks[0]) == [(0, 118)]
    q, _, _ = edits.cameras(p, s, [(shot("/a", 0.01), 0.0)], "N")  # at least a frame
    assert spans(q.sequences[-1].tracks[0]) == [(0, 1)]
    # a camera that began 30.0005 frames after the first (1.00001667 s) is on frame 30 (a thousandth of a frame is no frame), 30.002 is on 31
    q, _, _ = edits.cameras(p, s, [(shot("/a", 3.0), 0.0), (shot("/b", 3.0), 30.0005 / 30)], "N")
    assert q.sequences[-1].tracks[1].clips[0].at == 30
    q, _, _ = edits.cameras(p, s, [(shot("/a", 3.0), 0.0), (shot("/b", 3.0), 30.002 / 30)], "N")
    assert q.sequences[-1].tracks[1].clips[0].at == 31
    # and the second one a sound that starts a little into its file, so that it lines up: 31 frames is 1.0333 s, begun at 1.0334 s
    q, _, _ = edits.cameras(p, s, [(shot("/a", 3.0), 0.0), (shot("/b", 3.0, width=0), 30.002 / 30)], "N")
    c = next(c for t in q.sequences[-1].tracks for c in t.clips if c.source == "/b")
    assert c.at == 31 and c.start == pytest.approx(31 / 30 - 30.002 / 30)
    q, _, _ = edits.cameras(p, s, [(shot("/a", 3.0), 0.0), (shot("/b", 3.0), 30.9 / 30)], "N")
    c = next(c for t in q.sequences[-1].tracks for c in t.clips if c.source == "/b" and t.kind == VIDEO)
    assert c.at == 31 and c.start == pytest.approx(0.1 / 30)  # 30.9 is rounded up to 31, and the file is entered 0.1 frame in


@pytest.mark.parametrize("seed", range(5))
def test_cameras_random_keep_every_file_in_step_with_the_others(seed):
    rng = random.Random(seed)
    for k in range(60):
        rate = rng.choice((Fraction(30), Fraction(25), Fraction(30000, 1001), Fraction(24)))
        s = hand(Track(VIDEO, "V"), Track(SOUND, "S"), rate=rate)
        p = project_of(s)
        shots = [(shot(f"/c{i}.mp4", rng.uniform(0.2, 30), rng.choice((1920, 0)) if i else 1920, rng.random() < 0.7), rng.uniform(0, 12)) for i in range(rng.randint(1, 4))]
        before = copy.deepcopy(p)
        q, pic, snd = edits.cameras(p, s, shots, "N")
        assert p == before
        inner = q.sequences[-1]
        valid(inner)
        t0 = min(t for _, t in shots)
        want = [(i, kind) for i, (a, _) in enumerate(shots) for kind, there in ((VIDEO, a.width), (SOUND, a.sounds)) if there]
        got = [(t.kind, t.clips[0].source) for t in inner.tracks]
        assert got == [(kind, shots[i][0].path) for kind in (VIDEO, SOUND) for i, kd in want if kd == kind], f"seed {seed}.{k}"
        for t in inner.tracks:
            c = t.clips[0]
            a, tt = next((x, y) for x, y in shots if x.path == c.source)
            late = tt - t0  # when the file began, in seconds from the first
            assert -0.001 / float(rate) - 1e-9 <= float(c.at / rate) - late <= float(1 / rate) + 1e-6, f"seed {seed}.{k}"  # on the first frame at or after it
            for f in (c.at, c.at + c.length // 2, c.end - 1):  # a frame shows the file's second that was on at that time
                assert abs(c.source_time(f, rate) - (float(f / rate) - late)) <= 0.0011 / float(rate) * 1 + 1e-9, f"seed {seed}.{k}"
            assert c.start >= 0 and c.total == c.length and c.skip == 0
            assert abs((c.length + float(c.start * rate)) / float(rate) - a.seconds) <= 1.1 / float(rate), f"seed {seed}.{k}"  # all of the file, to the frame
        assert pic.length == inner.end and (snd is None or snd.length == inner.end)
        assert inner.rate == rate and (inner.width, inner.height) == (s.width, s.height)


def cam_setup():
    s = hand(Track(VIDEO, "V1"), Track(VIDEO, "V2"), Track(SOUND, "S1"))
    p = project_of(s)
    q, pic, snd = edits.cameras(p, s, [(shot("/a", 10.0), 0.0), (shot("/b", 10.0), 0.0), (shot("/c", 10.0), 0.0)], "Show")
    out = q.sequences[0]
    v, a = out.tracks[0].id, out.tracks[2].id
    out = seq.put(seq.put(out, v, [replace(pic, at=0, length=100)]), a, [replace(snd, at=0, length=100)])
    return replace(q, sequences=(out, *q.sequences[1:])), out


def test_angles_by_hand():
    q, s = cam_setup()
    inner = q.sequences[-1]
    pic = s.tracks[0].clips[0]
    assert edits.angles(q, pic) == [t for t in inner.tracks if t.kind == VIDEO] and len(edits.angles(q, pic)) == 3
    assert edits.angles(q, None) == []
    assert edits.angles(q, replace(pic, data=())) == []  # no camera named: an ordinary nested sequence
    assert edits.angles(q, replace(pic, kind=seq.FILE)) == []
    assert edits.angles(q, replace(pic, source=str(BASE + 4000))) == []  # a sequence that isn't there


def test_switched_by_hand():
    q, s = cam_setup()
    inner = q.sequences[-1]
    cams = [t for t in inner.tracks if t.kind == VIDEO]
    out = edits.switched(q, s, 40, 1)  # from 40 on, camera 2: the clip is cut there
    v = out.tracks[0].clips
    assert [(c.at, c.end, c.get("camera"), c.name) for c in v] == [(0, 40, cams[0].id, "Camera 1"), (40, 100, cams[1].id, "Camera 2")]
    assert out.tracks[2] == s.tracks[2]  # the sound goes on, whole
    out2 = edits.switched(q, out, 70, 2)
    assert [(c.at, c.end, c.get("camera")) for c in out2.tracks[0].clips] == [(0, 40, cams[0].id), (40, 70, cams[1].id), (70, 100, cams[2].id)]
    assert edits.switched(q, out2, 50, 1) is out2  # already that camera: nothing to do
    back = edits.switched(q, out2, 40, 0)  # at the first frame of a clip: no cut, only the camera
    assert [(c.at, c.end, c.get("camera")) for c in back.tracks[0].clips] == [(0, 40, cams[0].id), (40, 70, cams[0].id), (70, 100, cams[2].id)]
    with pytest.raises(seq.CantDo):
        edits.switched(q, s, 40, 3)
    with pytest.raises(seq.CantDo):
        edits.switched(q, s, 150, 0)  # nothing there
    hidden = edits.with_track(s, s.tracks[0].id, hidden=True)
    with pytest.raises(seq.CantDo):
        edits.switched(q, hidden, 40, 1)


def test_switched_takes_the_highest_track_that_shows_and_leaves_the_others():
    q, s = cam_setup()
    c = s.tracks[0].clips[0]
    top = seq.put(s, s.tracks[1].id, [replace(c, id=seq.new_id(), at=20, length=30, skip=20)])
    cams = [t for t in q.sequences[-1].tracks if t.kind == VIDEO]
    out = edits.switched(q, top, 30, 2)
    assert out.tracks[0] == top.tracks[0] and [(x.at, x.end, x.get("camera")) for x in out.tracks[1].clips] == [(20, 30, cams[0].id), (30, 50, cams[2].id)]
    hid = edits.with_track(top, top.tracks[1].id, hidden=True)
    assert edits.switched(q, hid, 30, 2).tracks[1] == hid.tracks[1]  # the hidden one is passed over
    assert [(x.at, x.end, x.get("camera")) for x in edits.switched(q, hid, 30, 2).tracks[0].clips] == [(0, 30, cams[0].id), (30, 100, cams[2].id)]


def test_side_by_side_view_takes_the_highest_track_with_cameras_at_that_frame():
    q, s = cam_setup()
    c = s.tracks[0].clips[0]
    top = seq.put(s, s.tracks[1].id, [replace(c, id=seq.new_id(), at=20, length=30, skip=50)])
    out, there = edits.side_by_side_view(q, top, 30)
    assert len(there) == 3 and out.tracks[0].clips[0].length == 270  # the clip on the higher track: 20 - 50 is before the start
    low, _ = edits.side_by_side_view(q, top, 10)  # at 10 only the lower one is there
    assert low.tracks[0].clips[0].length == 300


def test_side_by_side_view_by_hand():
    q, s = cam_setup()
    inner = q.sequences[-1]
    cams = [t for t in inner.tracks if t.kind == VIDEO]
    out, there = edits.side_by_side_view(q, s, 10)
    assert there == cams and len(out.tracks) == 4 and out.tracks[-1] == s.tracks[2]
    assert [t.name for t in out.tracks[:3]] == ["Camera 1", "Camera 2", "Camera 3"] and len({t.id for t in out.tracks}) == 4
    cells = []
    for t in out.tracks[:3]:
        c = t.clips[0]
        cells.append((c.setting("x"), c.setting("y"), c.setting("scale")))
        assert (c.at, c.length, c.skip, c.kind, c.source) == (0, 300, 0, seq.SEQUENCE, str(inner.id)) and c.settings != () and c.blend == "normal"
    assert [c.get("camera") for t in out.tracks[:3] for c in t.clips] == [t.id for t in cams]
    side = 2  # three cameras: two by two
    sc = 100 / side * 0.985
    assert cells == [(-480.0, -270.0, sc), (480.0, -270.0, sc), (-480.0, 270.0, sc)]
    one = replace(q, sequences=(q.sequences[0], replace(inner, tracks=inner.tracks[:1]), *q.sequences[2:]))
    out, there = edits.side_by_side_view(one, s, 10)
    c = out.tracks[0].clips[0]
    assert (c.setting("x"), c.setting("y"), c.setting("scale")) == (0.0, 0.0, 98.5) and len(there) == 1
    out, there = edits.side_by_side_view(q, s, 500)  # no clip with cameras there
    assert out is s and there == []
    out, there = edits.side_by_side_view(q, s, 10)


def test_side_by_side_view_of_a_clip_that_was_trimmed_shows_the_cameras_from_their_start_with_the_same_content():
    q, s = cam_setup()
    c = s.tracks[0].clips[0]
    trimmed_ = seq.change(s, [c.id], lambda x: x)
    cut = seq.cut(trimmed_, 40)
    second = cut.tracks[0].clips[1]
    out, _ = edits.side_by_side_view(q, cut, 50)
    cell = out.tracks[0].clips[0]
    assert (cell.at, cell.skip, cell.total) == (0, 0, second.total) and cell.length == second.total
    # what shows at the sequence's frame 50 in the cell is what the clip shows there: content frame 50
    assert cell.at - cell.skip + 50 == 50 - second.at + second.skip


# ---------------------------------------------------------------- dressed, relinked, at_rate


def test_dressed_by_hand():
    like = replace(clip(100, 50, "like", skip=10), settings=(("opacity", (seq.Key(10, 20.0), seq.Key(30, 80.0))), ("scale", 150.0)),
                   blend="screen", look="x.cube", curves=(("rgb", ((0.0, 0.0), (1.0, 1.0))),), key=(0.0, 1.0, 0.0), mask="ellipse", mask_turned=True,
                   data=(("only", "red"), ("text", "no")))
    me = replace(clip(0, 30, "me", skip=4), data=(("text", "mine"), ("only", "blue")), blend="add")
    out = edits.dressed(me, like)
    # keys sit at the same distance from the clip's first frame: 10 - 10 + 4 = 4 and 30 - 10 + 4 = 24
    assert out.setting("opacity") == (seq.Key(4, 20.0), seq.Key(24, 80.0)) and out.setting("scale") == 150.0
    assert (out.blend, out.look, out.curves, out.key, out.mask, out.mask_turned) == ("screen", "x.cube", like.curves, like.key, "ellipse", True)
    assert out.get("only") == "red" and out.get("text") == "mine"  # the clip's own words stay
    assert (out.at, out.length, out.source, out.skip, out.id) == (me.at, me.length, me.source, me.skip, me.id)
    plain = edits.dressed(replace(me, settings=(("level", -3.0),)), replace(clip(5, 5, "p"), data=()))
    assert plain.settings == () and plain.get("only") is None and plain.blend == "normal"  # no key, no colour range: gone from the clip too
    for j in range(20):  # at the same distance from the first frame the same value
        assert out.value("opacity", out.at + j) == pytest.approx(like.value("opacity", like.at + j))


def test_dressed_random_keys_stay_at_their_distance():
    rng = random.Random(1)
    for k in range(200):
        keys = tuple(seq.Key(a, rng.uniform(0, 100), rng.choice((seq.LINEAR, seq.HOLD, "ease"))) for a in sorted(rng.sample(range(60), 3)))
        like = replace(clip(rng.randint(0, 50), 30, "l", skip=rng.randint(0, 20)), settings=(("opacity", keys), ("x", rng.uniform(-100, 100))))
        me = clip(rng.randint(0, 50), 30, "m", skip=rng.randint(0, 20))
        out = edits.dressed(me, like)
        for j in range(-5, 40):
            assert out.value("opacity", out.at + j) == pytest.approx(like.value("opacity", like.at + j)), (k, j)
        assert out.setting("x") == like.setting("x")
        assert (out.at, out.length, out.skip, out.total, out.source, out.group, out.id) == (me.at, me.length, me.skip, me.total, me.source, me.group, me.id)


def test_relinked_by_hand():
    a, b, st, ti, sq = Clip(0, 5, seq.FILE, "/a"), Clip(5, 5, seq.FILE, "/b"), Clip(10, 5, seq.STILL, "/a"), Clip(15, 5, seq.TITLE, "/a"), Clip(20, 5, seq.SEQUENCE, "/a")
    inner = hand(Track(VIDEO, "V", (replace(a, id=BASE + 70),)))
    s = hand(Track(VIDEO, "V", (a, b, st, ti, sq)))
    p = seq.Project((s, inner), s.id, ("/a", "/b", "/z"))
    q = edits.relinked(p, {"/a": "/new/a", "/b": "/z"})
    cs = q.sequences[0].tracks[0].clips
    assert [c.source for c in cs] == ["/new/a", "/z", "/new/a", "/a", "/a"]  # only files and pictures
    assert q.sequences[1].tracks[0].clips[0].source == "/new/a" and q.sequences[1].id == inner.id
    assert q.files == ("/new/a", "/z")  # /b became /z, which was there already
    assert [c.id for c in cs] == [c.id for c in s.tracks[0].clips] and q.active == p.active
    assert edits.relinked(p, {}) == p
    assert edits.relinked(p, {"/zzz": "/y"}).files == p.files
    swap = edits.relinked(p, {"/a": "/b", "/b": "/a"})  # every one at once, not one after the other
    assert [c.source for c in swap.sequences[0].tracks[0].clips][:3] == ["/b", "/a", "/b"] and swap.files == ("/b", "/a", "/z")


def test_at_rate_rounding_keeps_every_clip_a_frame_long_inside_its_content_and_drops_the_hidden_ones():
    third = Fraction(10)  # from 30 a second: a frame becomes a third of a frame
    tiny = clip(3, 1, "tiny", total=1)  # 1 to 1.33: still a frame, and its content is a frame
    twin = clip(4, 1, "twin")  # 1.33 to 1.67 rounds to the same frame as the one before: gone
    s = hand(Track(VIDEO, "V", (tiny, twin)))
    out = edits.at_rate(s, third)
    assert [(c.at, c.end, c.total, c.id) for c in out.tracks[0].clips] == [(1, 2, 1, tiny.id)]
    deep = clip(30, 1, "deep", skip=89, total=90)  # 89 of 90 frames in: 29.67 of 30; one frame is left
    out = edits.at_rate(hand(Track(VIDEO, "V", (deep,))), third)
    k = out.tracks[0].clips[0]
    assert (k.at, k.length, k.skip, k.total) == (10, 1, 29, 30)
    long = clip(0, 80, "long")  # 26.67 rounds to 27 but its content is 26
    k = edits.at_rate(hand(Track(VIDEO, "V", (long,))), third).tracks[0].clips[0]
    assert (k.length, k.total) == (26, 26)


def test_at_rate_by_hand():
    a = Clip(10, 30, seq.FILE, "a", skip=6, total=60, speed=2.0, settings=(("opacity", (seq.Key(8, 10.0), seq.Key(20, 90.0))),))
    b = clip(40, 20, "b", total=20)
    s = seq.join(hand(Track(VIDEO, "V", (a, b)), markers=[seq.Marker(15), seq.Marker(31)]), a.id, length=10)
    assert edits.at_rate(s, Fraction(30)) is s
    out = edits.at_rate(s, Fraction(60))
    c = out.tracks[0].clips[0]
    assert out.rate == 60 and (c.at, c.length, c.skip, c.total) == (20, 60, 12, 120) and c.speed == 2.0
    assert c.setting("opacity") == (seq.Key(16, 10.0), seq.Key(40, 90.0)) and spans(out.tracks[0]) == [(20, 80), (80, 120)]
    assert [m.at for m in out.markers] == [30, 62] and [(j.before, j.after) for j in out.tracks[0].joins] == [(10, 10)]
    assert content(c, 40, Fraction(60)) == content(a, 20) and content(c, 100, Fraction(60)) == content(a, 50)  # frame 2f at 60 is frame f at 30
    half = edits.at_rate(s, Fraction(15))
    assert (half.tracks[0].clips[0].at, half.tracks[0].clips[0].length, half.tracks[0].clips[0].skip) == (5, 15, 3) and [m.at for m in half.markers] == [8, 16]
    assert half.rate == 15
    pal = edits.at_rate(s, Fraction(25))
    assert pal.tracks[0].clips[0].at == round(10 * Fraction(25, 30)) == 8


def test_at_rate_very_short_clips_do_not_overlap_or_vanish():
    cs = tuple(clip(i, 1, f"c{i}") for i in range(10))
    s = hand(Track(VIDEO, "V", cs))
    out = edits.at_rate(s, Fraction(7))
    valid(out)
    assert all(c.length >= 1 for c in out.tracks[0].clips) and 1 <= len(out.tracks[0].clips) <= 10
    assert out.tracks[0].clips[0].at == 0


@pytest.mark.parametrize("seed", range(4))
def test_at_rate_random(seed):
    rng = random.Random(seed)
    for k in range(60):
        s = gen(rng)
        rate = rng.choice((Fraction(60), Fraction(15), Fraction(25), Fraction(24), Fraction(60000, 1001), Fraction(10), Fraction(30), Fraction(7)))
        before = copy.deepcopy(s)
        out = edits.at_rate(s, rate)
        assert s == before
        valid(out)
        assert out.rate == rate and (out.width, out.height, out.id, out.name) == (s.width, s.height, s.id, s.name)
        assert [t.id for t in out.tracks] == [t.id for t in s.tracks] and [(t.hidden, t.locked, t.kind) for t in out.tracks] == [(t.hidden, t.locked, t.kind) for t in s.tracks]
        k_ = rate / s.rate
        assert [m.at for m in out.markers] == [round(m.at * k_) for m in s.markers]
        if rate == s.rate:
            assert out is s
            continue
        tol = float(1 / rate + 1 / s.rate)
        for t, c in s.clips():
            n = out.find(c.id)
            if n is None:  # only a clip that was a frame long, swallowed by the one before it
                assert c.length * k_ < 1.5, f"seed {seed}.{k}"
                continue
            d = n[1]
            assert d.at == round(c.at * k_) if k_ >= 1 else d.at >= round(c.at * k_), f"seed {seed}.{k}"
            assert d.length >= 1 and d.speed == c.speed and (d.kind, d.source, d.stream, d.data, d.start) == (c.kind, c.source, c.stream, c.data, c.start)
            # what shows at the first frame of the clip is what showed there before, to the nearest frame of either rate
            if d.at == round(c.at * k_) and c.total == 0 or d.total and d.skip == round(c.skip * k_) and c.kind == seq.FILE:
                assert abs(d.source_time(d.at, rate) - c.source_time(c.at, s.rate)) <= abs(c.speed) * tol * 1.5 + 1e-9, f"seed {seed}.{k}"
        if k_.denominator == 1 and k_ > 1:  # a whole number of times as fast: nothing is lost
            for t, c in s.clips():
                d = out.find(c.id)[1]
                assert (d.at, d.length, d.skip) == (c.at * k_, c.length * k_, c.skip * k_) and (not c.total or d.total == c.total * k_)
                for f in range(c.at, c.end):
                    assert content(d, f * k_, rate) == content(c, f), f"seed {seed}.{k}"
        back = edits.at_rate(out, s.rate)
        if k_.denominator == 1 and k_ > 1:
            assert frames(back) == frames(s) and [(c.at, c.length) for _, c in back.clips()] == [(c.at, c.length) for _, c in s.clips()]
