"""Healing: texture from one place put in another so that no edge shows.

Seamless cloning as Perez, Gangnet and Blake describe it ("Poisson Image Editing", 2003): the difference between the two
places, known round the patch, is carried smoothly across it (the solution of Laplace's equation with those values on
its edge) and added to the texture. It is solved from coarse to fine, so a big patch takes about as long per pixel as a
small one."""

from __future__ import annotations

import numpy as np

SWEEPS = 24  # at each size; the coarser answer is already close


def membrane(values: np.ndarray, known: np.ndarray) -> np.ndarray:
    """`values` (rows x columns x channels, float32) kept where `known`, and smoothly carried on everywhere else.
    Where nothing at all is known the answer is 0."""
    h, w = known.shape
    if not known.any():
        return np.zeros_like(values, np.float32)
    out = np.where(known[..., None], values, 0).astype(np.float32)
    if known.all():
        return out
    if min(h, w) > 2:
        # half the size: the mean of the known of each 2 x 2, known when any of them is
        hh, hw = (h + 1) // 2, (w + 1) // 2
        share = np.zeros((hh * 2, hw * 2), np.float32)
        share[:h, :w] = known
        big = np.zeros((hh * 2, hw * 2, values.shape[2]), np.float32)
        big[:h, :w] = out
        n = share.reshape(hh, 2, hw, 2).sum((1, 3))
        mean = big.reshape(hh, 2, hw, 2, -1).sum((1, 3)) / np.maximum(n, 1)[..., None]
        small = membrane(mean, n > 0)
        out = np.where(known[..., None], out, _doubled(small, h, w))
    else:
        out = np.where(known[..., None], out, out.sum((0, 1)) / known.sum())
    return _relaxed(out, known)


def _doubled(x: np.ndarray, h: int, w: int) -> np.ndarray:
    """Twice the size, linearly between the middles of the pixels."""
    def along(x, n, axis):
        at = np.clip((np.arange(n) + 0.5) / 2 - 0.5, 0, x.shape[axis] - 1)
        low = at.astype(np.int64)
        high = np.minimum(low + 1, x.shape[axis] - 1)
        share = (at - low).astype(np.float32)
        share = share[:, None, None] if axis == 0 else share[None, :, None]
        return np.take(x, low, axis) * (1 - share) + np.take(x, high, axis) * share
    return along(along(x, h, 0), w, 1)


def _relaxed(x: np.ndarray, known: np.ndarray) -> np.ndarray:
    """Each unknown pixel the mean of its neighbours, over and over (red and black squares in turn, over-relaxed)."""
    h, w = known.shape
    if h < 3 or w < 3:
        return x
    x = np.pad(x, ((1, 1), (1, 1), (0, 0)), "edge")
    odd = (np.add.outer(np.arange(h), np.arange(w)) & 1).astype(bool)
    squares = [np.nonzero(~known & (odd == side)) for side in (False, True)]
    for _ in range(SWEEPS):
        for r, c in squares:
            mean = (x[r, c + 1] + x[r + 2, c + 1] + x[r + 1, c] + x[r + 1, c + 2]) * 0.25
            x[r + 1, c + 1] += 1.6 * (mean - x[r + 1, c + 1])
        x[0], x[-1], x[:, 0], x[:, -1] = x[1], x[-2], x[:, 1], x[:, -2]
    return x[1:-1, 1:-1]


def healed(there: np.ndarray, texture: np.ndarray, covered: np.ndarray) -> np.ndarray:
    """`texture` made to fit where `covered` (rows x columns, 0..1) is over 0; all float32, colours not multiplied."""
    known = covered <= 0
    return np.clip(texture + membrane(there - texture, known), 0, None)


def best_offset(look, box: tuple[int, int, int, int], covered: np.ndarray, size: tuple[int, int], rough: int = 24) -> tuple[int, int] | None:
    """Where to take texture from for a patch nobody chose a place for: of places all round it, the one whose edge fits
    best. look(x, y, w, h) gives the layer's pixels (float32, colour and alpha); None when nothing fits in the picture."""
    x, y, w, h = box
    step = max(1, min(w, h) // rough)  # looked at coarsely: this only has to choose
    cov = covered[::step, ::step]
    inside = cov > 0
    ring = np.zeros_like(inside)
    ring[1:] |= inside[:-1]
    ring[:-1] |= inside[1:]
    ring[:, 1:] |= inside[:, :-1]
    ring[:, :-1] |= inside[:, 1:]
    ring &= ~inside
    if not ring.any():
        ring = ~inside if (~inside).any() else inside
    here = look(x, y, w, h)[::step, ::step]
    best, found = np.inf, None
    for far in (1.05, 1.5, 2.2):
        for k in range(16):
            a = np.pi * k / 8
            dx, dy = round(np.cos(a) * w * far), round(np.sin(a) * h * far)
            if x + dx < 0 or y + dy < 0 or x + dx + w > size[0] or y + dy + h > size[1]:
                continue
            there = look(x + dx, y + dy, w, h)[::step, ::step]
            if (there[..., 3] < 0.999).any():
                continue
            off = there[..., :3] - here[..., :3]
            d = off[ring] - off[ring].mean(0)  # a difference that is the same all round is healed away
            cost = float((d ** 2).mean() + 0.1 * (off[ring] ** 2).mean()) * (1 + 0.1 * far)
            if cost < best:
                best, found = cost, (dx, dy)
    return found
