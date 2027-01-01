"""Following movement in the video editor (latheport/video/motion.py): the camera's path, holding a picture still, masks that
follow, all against movement that is known; and the colour range (latheport/video/grade.py)."""

from __future__ import annotations

import math
import subprocess
from dataclasses import replace
from fractions import Fraction

import numpy as np
import pytest

pytest.importorskip("reelport")
from latheport import engines
from latheport.video import grade, motion, picture
from latheport.video import sequence as seq

W, H, N = 480, 270, 60


def read(a, x, y):
    h, w = a.shape
    x, y = np.clip(x, 0, w - 1.001), np.clip(y, 0, h - 1.001)
    i, j = x.astype(int), y.astype(int)
    u, v = x - i, y - j
    return (a[j, i] * (1 - u) + a[j, i + 1] * u) * (1 - v) + (a[j + 1, i] * (1 - u) + a[j + 1, i + 1] * u) * v


def cloth(n=1200, seed=1):
    """Something to look at: soft spots of many sizes."""
    rng = np.random.default_rng(seed)
    out = np.zeros((n, n))
    yy, xx = np.mgrid[0:n, 0:n]
    for size, much in ((4, 0.4), (10, 0.8), (40, 1.5), (120, 1.5)):
        out += much * read(rng.random((n // size + 3, n // size + 3)), xx / size, yy / size)
    out -= out.min()
    return out / out.max() * 220 + 15


@pytest.fixture(scope="module")
def shaky():
    """(pictures, how the camera moved: across and down in pixels, turn, log of the size), with somebody walking by."""
    rng = np.random.default_rng(2)
    t = cloth()
    steps = rng.normal(0, 1, (N, 4)) * (2.5, 2.0, 0.004, 0.002)
    steps[0] = 0
    way = np.cumsum(steps, 0)
    y, x = np.mgrid[0:H, 0:W].astype(float)
    out = []
    for k, (a, b, turn, big) in enumerate(way):
        u, v = x - (W / 2 - 0.5) - a, y - (H / 2 - 0.5) - b
        c, s = math.cos(turn) / math.exp(big), math.sin(turn) / math.exp(big)
        f = read(t, 600 + c * u + s * v, 600 - s * u + c * v)
        at = 40 + 4 * k
        f[90:210, at:at + 100] = t[300:420, 300:400][::-1]
        out.append(np.clip(f + rng.normal(0, 3, f.shape), 0, 255).astype(np.float32))
    return out, way


def film(path, pictures, rate=25):
    h, w = pictures[0].shape
    p = subprocess.Popen([engines.require("ffmpeg"), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}", "-r", str(rate),
                          "-i", "-", "-pix_fmt", "yuv420p", "-crf", "12", str(path)], stdin=subprocess.PIPE, creationflags=engines.NO_WINDOW)
    for a in pictures:
        p.stdin.write(a.astype(np.uint8).tobytes())
    p.stdin.close()
    assert p.wait(60) == 0
    return str(path)


# ---------------------------------------------------------------- the camera's path

def test_the_path_is_the_cameras(shaky):
    pictures, way = shaky
    p, fps, first = motion.from_note(motion.path("", (W, H), 25, 7, 7 + N, pictures=iter(pictures)))
    assert (p.shape, fps, first) == ((N, 4), 25, 7)
    off = np.diff(p, axis=0) * (W, W, 1, 1) - np.diff(way, axis=0)
    moved = np.diff(way, axis=0).std(0)
    assert moved[0] > 2 and (off.std(0) < (0.2, 0.2, 0.0005, 0.0005)).all(), off.std(0)


def test_a_cut_is_no_movement(shaky):
    pictures, _ = shaky
    other = cloth(800, 9)[200:200 + H, 100:100 + W].astype(np.float32)
    p, _, _ = motion.from_note(motion.path("", (W, H), 25, 0, 5, pictures=iter([pictures[0], pictures[0], other, other])))
    assert np.abs(p).max() < 2e-3
    flat = np.full((H, W), 90, np.float32)
    p, _, _ = motion.from_note(motion.path("", (W, H), 25, 0, 3, pictures=iter([flat, flat, flat])))
    assert not p.any()


def test_the_note_keeps_the_path_and_nothing_else_is_read():
    rng = np.random.default_rng(3)
    p = np.cumsum(rng.normal(0, 0.004, (5000, 4)), 0)
    p[0] = 0
    note = motion.note(p, 29.97, 12)
    back, fps, first = motion.from_note(note)
    assert np.abs(back - p).max() < 3e-6 and (fps, first) == (29.97, 12)  # also after 5000 steps
    assert len(note) < 5000 * 12
    for bad in ("", "1 25 0", "2" + note[1:], note[:-8], note.replace(" 5000 ", " 6000 "), note.replace(" 5000 ", " 99999999999 "), "1 nan 0 1 AAAA"):
        with pytest.raises(ValueError, match="can't be read"):
            motion.from_note(bad)


@pytest.mark.parametrize("much", [20, 50, 80, 100])
def test_held_still_the_shake_is_gone_and_no_edge_shows(shaky, much):
    pictures, way = shaky
    note = motion.path("", (W, H), 25, 0, N, pictures=iter(pictures))
    m = np.array([motion.steadying(note, much, W / H, k / 25, 0, N / 25) for k in range(N)])
    middle = np.c_[way[:, 0] / W + 0.5, way[:, 1] / H + 0.5, np.ones(N)]
    at = np.einsum("nij,nj->ni", m, middle)[:, :2] * (W, H)
    before, after = np.diff(way[:, :2], n=2, axis=0).std(), np.diff(at, n=2, axis=0).std()
    assert before > 2 and after < before * (0.12 if much == 20 else 0.05), (before, after)
    if much == 100:
        assert (at.std(0) < 0.6).all()
    back = np.linalg.inv(m)
    for x, y in ((0, 0), (1, 0), (1, 1), (0, 1)):  # every corner of the frame lies on the picture
        q = back @ np.array([x, y, 1.0])
        assert q[:, :2].min() > -1e-6 and q[:, :2].max() < 1 + 1e-6
    assert np.hypot(m[0, 0, 0], m[0, 1, 0] * H / W) < 1.4  # no larger than it must be


def test_light_that_changes_is_no_movement(shaky):
    pictures, _ = shaky
    a = pictures[0]
    p, _, _ = motion.from_note(motion.path("", (W, H), 25, 0, 4, pictures=iter([a, a * 0.8 + 45, a, a + 20])))
    assert np.abs(p).max() * W < 0.15
    one, two = motion.Pyramid(a * 0.8), motion.Pyramid(a * 0.8 + 20)
    at = one.corners()
    to, ok = one.follow(two, at)
    assert ok.mean() > 0.9 and np.abs(to - at)[ok].max() < 0.02


def test_a_turn_keeps_its_shape():
    m = motion._hold(np.array([[0.1, 0.05, math.radians(30), 0.0]]), W / H)[0]
    px = np.diag([W, H, 1.0]) @ m @ np.diag([1 / W, 1 / H, 1.0])  # on pixels it is a plain turn
    assert np.allclose(px[:2, :2], [[math.cos(math.pi / 6), -0.5], [0.5, math.cos(math.pi / 6)]])
    assert np.allclose(px @ (W / 2, H / 2, 1), (W / 2 + 0.1 * W, H / 2 + 0.05 * W, 1))


def test_holding_still_happens_on_the_clips_own_picture():
    """Half as large on the frame, the correction is half as large too, about the clip's own middle."""
    s = seq.Sequence("", W, H, Fraction(25))
    c = seq.Clip(0, 20, seq.FILE, "x", total=20).with_setting("scale", 50.0).with_setting("x", 60.0)
    p = np.zeros((20, 4))
    p[10:, 0] = 0.05
    c = c.with_data(steady=motion.note(p, 25, 0)).with_setting("steady", 100.0)
    drawn = []

    class Stage:
        size = (W, H)

        def info(self, n):
            return type("I", (), {"rotation": 0, "width": W, "height": H, "pixel": 1.0})

        def clip(self, path):
            return 1

        def draw(self, layers, *a):
            drawn.append(layers)
    painter = picture.Painter(Stage())
    for f in (0, 19):
        painter.draw(seq.Project(), replace(s, tracks=(seq.Track(clips=(c,)),)), f)
    a, b = (np.linalg.inv(np.array(x[0].place).reshape(3, 3)) @ (0.5, 0.5, 1) for x in drawn)
    z = np.linalg.inv(np.array(drawn[0][0].place).reshape(3, 3))[0, 0] / (W / 2)
    assert abs((a - b)[0] - 0.05 * W * 0.5 * z) < 0.01 and abs((a + b)[0] / 2 - (W / 2 + 60)) < 0.01 and z > 1.04


def test_a_steady_pan_stays_a_pan():
    p = np.zeros((200, 4))
    p[:, 0] = np.arange(200) * 0.003
    assert np.abs(motion.smooth(p, 25) - p).max() < 1e-9
    p[:, 0] += np.where(np.arange(200) % 2, 0.01, 0)
    s = motion.smooth(p, 10)
    assert np.abs(np.diff(s[:, 0])[20:-20] - 0.003).max() < 1e-4


@pytest.mark.graphics_card
@pytest.mark.skipif(not engines.find("ffmpeg"), reason="the film is made by FFmpeg")
def test_a_shaky_file_is_held_still_on_the_stage(shaky, tmp_path):
    from reelport.stage import Stage
    pictures, _ = shaky
    f = film(tmp_path / "shaky.mp4", pictures)
    c = seq.Clip(0, N - 10, seq.FILE, f, skip=5, total=N)
    s = seq.Sequence("", W, H, Fraction(25), tracks=(seq.Track(clips=(c,)),))
    held = motion.steadied(c, s.rate, (W, H), 25).with_setting("steady", 100.0)
    stage = Stage(W, H)
    painter = picture.Painter(stage)

    def moves(c):
        q = replace(s, tracks=(replace(s.tracks[0], clips=(c,)),))

        def shots():
            for k in range(N - 10):
                painter.draw(seq.Project((q,), q.id), q, k)
                a = np.frombuffer(stage.read(), np.uint8).reshape(H, W, 4)
                yield a[..., 1].astype(np.float32)
        p, _, _ = motion.from_note(motion.path("", (W, H), 25, 0, N - 10, pictures=shots()))
        return (np.diff(p, axis=0)[:, :2] * W).std(0).max()
    before, after = moves(c), moves(held)
    stage.close()
    assert before > 1.8 and after < 0.25, (before, after)


# ---------------------------------------------------------------- masks that follow

def test_a_mask_follows_what_is_under_it():
    back, patch = cloth(700, 5)[:H, :W], cloth(400, 6)
    yy, xx = np.mgrid[0:H, 0:W].astype(float)
    n = 40

    def where(k):
        return 120 + 5 * k, 135 + 25 * math.sin(k / 8), 1 + 0.006 * k, 0.01 * k  # middle, size, turn

    def shot(k):
        x, y, big, turn = where(k)
        u, v = xx - x, yy - y
        c, s = math.cos(turn) / big, math.sin(turn) / big
        u, v = c * u + s * v, c * v - s * u
        inside = (np.abs(u) < 45) & (np.abs(v) < 35)
        return np.where(inside, read(patch, u + 200, v + 200), back).astype(np.float32)

    def reader(first, way):
        for k in range(first, n if way > 0 else -1, way):
            yield shot(k)
    c = seq.Clip(100, n, seq.FILE, "x", skip=3, total=60, mask="rectangle")
    x, y, big, turn = where(20)
    for name, v in (("mask_x", (x + 0.5) / W * 100), ("mask_y", (y + 0.5) / H * 100), ("mask_w", 80 / W * 100), ("mask_h", 60 / H * 100)):
        c = c.with_setting(name, v)
    got = motion.follow(c, Fraction(25), (W, H), 120, read=reader)
    assert len(got.setting("mask_x")) < n  # only the keys that are needed
    worst = 0.0
    for k in range(n):
        x, y, b, t = where(k)
        worst = max(worst, math.hypot(got.value("mask_x", 100 + k) / 100 * W - x - 0.5, got.value("mask_y", 100 + k) / 100 * H - y - 0.5))
        assert abs(got.value("mask_w", 100 + k) - c.value("mask_w", 100) * b / big) < 0.8
        assert abs(got.value("mask_turn", 100 + k) - math.degrees(t - turn)) < 1.5
    assert worst < 1.5, worst


def walk(path):
    """Somebody (a patch 60 x 100) whose middle is at these places, in front of a street that stands still."""
    t = cloth()
    for x, y in path:
        f = t[:H, :W].copy()
        i, j = round(x) - 30, round(y) - 50
        f[j:j + 100, i:i + 60] = t[700:800, 500:560]
        yield np.clip(f, 0, 255).astype(np.float32)


def put_in_frame(path, at=0, frame=0, size=(540, 960)):
    n = len(path)
    s = seq.Sequence("", *size, Fraction(25))
    c = seq.Clip(at, n, seq.FILE, "x", total=n)
    film = list(walk(path))
    out = motion.framed(c, s, (W, H), at + frame, (path[frame][0] / W, path[frame][1] / H), read=lambda a, way: iter(film[a::way] if way > 0 else film[a::-1]))
    seen, edges = [], []
    for k in range(n):
        m = picture.place(out, at + k, (W, H), s)
        seen.append((m @ (path[k][0] / W, path[k][1] / H, 1.0))[:2] / size)
        (x0, y0, _), (x1, y1, _) = m @ (0, 0, 1.0), m @ (1, 1, 1.0)
        edges.append(max(x0, y0, size[0] - x1, size[1] - y1))
    return out, np.array(seen), max(edges)


def test_who_walks_stays_in_a_phones_frame_and_the_camera_takes_its_time():
    k = np.arange(100)
    path = np.c_[60 + 360 * k / 99 + 4 * np.sin(k * 1.3), 140 + 5 * np.cos(k * 1.7)]
    out, seen, bare = put_in_frame(path, at=7, frame=30)
    assert bare < 0.01
    inside = (seen[:, 0] > 0.1) & (seen[:, 0] < 0.9)
    middle = np.abs(path[:, 0] - W / 2) < 0.4 * H * 540 / 960  # what the middle of the picture would have shown
    assert inside.all() and middle.mean() < 0.4
    x = np.array([out.value("x", 7 + f) for f in k])
    assert np.abs(np.diff(x, 2)).max() < 2 < np.abs(np.diff(path[:, 0] * 960 / H, 2)).max()  # none of the walk's bobbing
    assert not isinstance(out.setting("y"), tuple) and len(out.setting("x")) < 40


def test_who_stands_about_moves_no_camera():
    k = np.arange(60)
    out, seen, bare = put_in_frame(np.c_[300 + 8 * np.sin(k / 5), np.full(60, 130.0)], frame=20)
    assert not isinstance(out.setting("x"), tuple) and out.value("scale", 0) == pytest.approx(100 * (960 / 270) / (540 / 480))
    assert bare < 0.01 and np.abs(seen[:, 0] - 0.5).max() < 0.15


def test_who_goes_to_and_fro_is_gone_after():
    k = np.arange(100)
    _, seen, _ = put_in_frame(np.c_[240 + 70 * np.sin(k / 16), np.full(100, 130.0)], frame=10)
    assert np.abs(seen[:, 0] - 0.5).max() < 0.2


def test_up_and_down_in_a_wide_frame():
    k = np.arange(60)
    out, seen, bare = put_in_frame(np.c_[np.full(60, 100.0), 60 + 140 * k / 59], size=(960, 240))
    assert bare < 0.01 and np.abs(seen[8:-8, 1] - 0.5).max() < 0.3 and isinstance(out.setting("y"), tuple)


def test_at_the_pictures_edge_the_frame_ends():
    _, seen, bare = put_in_frame(np.tile((40.0, 130.0), (30, 1)))
    assert bare < 0.01 and 0.1 < seen[0, 0] < 0.4


def test_nothing_to_follow_is_said():
    flat = np.full((H, W), 100, np.float32)
    c = seq.Clip(0, 5, seq.FILE, "x", total=5, mask="ellipse")
    with pytest.raises(seq.CantDo, match="too little detail"):
        motion.follow(c, Fraction(25), (W, H), 0, read=lambda a, b: iter([flat] * 5))
    with pytest.raises(seq.CantDo, match="mask on the clip"):
        motion.follow(replace(c, mask=""), Fraction(25), (W, H), 0)


def test_fewer_points_stay_near_every_one():
    pts = [(k, 10 * math.sin(k / 10)) for k in range(100)]
    few = motion.fewer(pts, 0.2)
    xs, ys = zip(*few, strict=True)
    assert len(few) < 30 and max(abs(np.interp(k, xs, ys) - v) for k, v in pts) <= 0.2 + 1e-9
    assert motion.fewer([(k, 3.0) for k in range(50)], 0.1) == [(0, 3.0)]


# ---------------------------------------------------------------- the colour range

def look_up(t, *rgb):
    return grade.through(t[..., :3].astype(float), np.array([rgb], float))[0]


def test_only_colours_like_one_are_changed():
    red = (0.8, 0.15, 0.1)
    t = grade.table({"saturation": 0.0}, only=red)
    r = look_up(t, *red)
    assert r.max() - r.min() < 0.06  # the red is grey now
    for other in ((0.1, 0.7, 0.2), (0.2, 0.3, 0.8), (0.5, 0.5, 0.5), (0.9, 0.85, 0.2)):
        assert np.abs(look_up(t, *other) - other).max() < 0.02
    assert look_up(grade.table({"saturation": 0.0}), 0.1, 0.7, 0.2).std() < 0.01  # without a range everything is
    wide = grade.table({"saturation": 0.0, "only_near": 100.0}, only=red)
    assert look_up(wide, 0.1, 0.7, 0.2).std() < 0.01


def test_showing_the_range_greys_the_rest():
    t = grade.table({}, only=(0.8, 0.15, 0.1), show=True)
    assert np.abs(look_up(t, 0.8, 0.15, 0.1) - (0.8, 0.15, 0.1)).max() < 0.05
    other = look_up(t, 0.1, 0.7, 0.2)
    assert other.std() < 0.01 and 0.2 < other[0] < 0.5
