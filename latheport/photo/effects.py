"""The photo editor's filters: what can be set about each, and the one call into pixport that does it.

A filter on a layer stays editable. The layer's note lists them ({"filters": [[name, settings], ...]}); its pixels as
they were before lie in a hidden layer beside it ({"made": {"of": layer, "as": "source"}}), whose mask is what was
selected when the first filter came. Changing a setting works everything out again from there."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, NamedTuple

import numpy as np

from .adjust import Field


class At(NamedTuple):
    """Where the pixels a filter gets are in the picture."""
    origin: tuple[int, int]
    size: tuple[int, int]


class Filter(NamedTuple):
    title: str
    group: str
    fields: tuple[Field, ...]
    run: Callable[[Any, np.ndarray, dict[str, Any], At], np.ndarray]  # (pixport.filters, pixels, settings, where they are)
    reach: Callable[[dict[str, Any]], float]  # how many pixels past the layer's edge it can draw
    choices: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = ()  # (key, label, ((value, words), ...))


def _f(name: str, label: str, low: float, high: float, default: float, step: float = 1, unit: str = "") -> Field:
    return Field(name, label, low, high, default, step, unit)


def _middle(at: At, s: dict[str, Any]) -> tuple[float, float]:
    return s["x"] / 100 * at.size[0], s["y"] / 100 * at.size[1]


def _lens(at: At) -> dict[str, Any]:
    return {"size": at.size, "origin": at.origin}


RADIUS = _f("radius", "Radius", 0.1, 250, 4, 0.1, "px")
CENTRE = (_f("x", "Centre across", 0, 100, 50, 1, "%"), _f("y", "Centre down", 0, 100, 50, 1, "%"))
FAR = 1e6  # as far as the picture goes


def none(s: dict[str, Any]) -> float:
    return 0.0


def far(s: dict[str, Any]) -> float:
    return FAR

FILTERS: dict[str, Filter] = {
    "gaussian": Filter("Gaussian blur", "Blur", (RADIUS,), lambda f, x, s, at: f.gaussian(x, s["radius"]), lambda s: 3 * s["radius"]),
    "box": Filter("Box blur", "Blur", (_f("radius", "Radius", 1, 500, 5, 1, "px"),), lambda f, x, s, at: f.box(x, round(s["radius"])), lambda s: s["radius"]),
    "motion": Filter("Motion blur", "Blur", (_f("angle", "Angle", -180, 180, 0, 1, "deg"), _f("length", "Length", 1, 500, 20, 1, "px")),
                     lambda f, x, s, at: f.motion(x, s["angle"], s["length"]), lambda s: s["length"] / 2),
    "zoom": Filter("Zoom blur", "Blur", (_f("amount", "Amount", 0, 100, 20, 1, "%"), *CENTRE),
                   lambda f, x, s, at: f.radial_zoom(x, _middle(at, s), s["amount"] / 100, at.origin), far),
    "spin": Filter("Spin blur", "Blur", (_f("amount", "Turn", 0, 90, 10, 0.5, "deg"), *CENTRE),
                   lambda f, x, s, at: f.radial_spin(x, _middle(at, s), s["amount"], at.origin), far),
    "surface": Filter("Surface blur", "Blur", (_f("radius", "Radius", 1, 100, 8, 1, "px"), _f("threshold", "Edges from", 1, 255, 20)),
                      lambda f, x, s, at: f.surface(x, s["radius"], s["threshold"]), none),
    "unsharp": Filter("Sharpen", "Sharpen", (_f("amount", "Amount", 0, 500, 100, 1, "%"), _f("radius", "Radius", 0.1, 250, 1.5, 0.1, "px"),
                                             _f("threshold", "Leaves below", 0, 255, 0)),
                      lambda f, x, s, at: f.unsharp(x, s["radius"], s["amount"] / 100, s["threshold"]), none),
    "high_pass": Filter("High pass", "Sharpen", (_f("radius", "Radius", 0.1, 250, 10, 0.1, "px"),), lambda f, x, s, at: f.high_pass(x, s["radius"]), none),
    "reduce_noise": Filter("Less noise", "Noise", (_f("strength", "Strength", 0, 100, 10), _f("colour", "Colour noise", 0, 100, 50), _f("detail", "Keep detail", 0, 100, 50)),
                           lambda f, x, s, at: f.reduce_noise(x, s["strength"], s["colour"] / 100, s["detail"] / 100), none),
    "dust": Filter("Dust and scratches", "Noise", (_f("radius", "Radius", 1, 100, 3, 1, "px"), _f("threshold", "Leaves below", 0, 255, 20)),
                   lambda f, x, s, at: f.dust_and_scratches(x, round(s["radius"]), s["threshold"]), none),
    "median": Filter("Median", "Noise", (_f("radius", "Radius", 1, 100, 3, 1, "px"),), lambda f, x, s, at: f.median(x, round(s["radius"])), none),
    "noise": Filter("Add noise", "Noise", (_f("amount", "Amount", 0, 100, 8, 0.5, "%"),),
                    lambda f, x, s, at: f.noise(x, s["amount"] * 2.55, s["kind"], s["colours"] == "grey", 1, at.origin), none,
                    (("kind", "Kind", (("gaussian", "Natural"), ("uniform", "Even"))), ("colours", "Colours", (("grey", "Grey"), ("all", "Coloured"))))),
    "mosaic": Filter("Mosaic", "Stylise", (_f("cell", "Squares", 2, 500, 12, 1, "px"),), lambda f, x, s, at: f.mosaic(x, round(s["cell"]), at.origin), lambda s: s["cell"]),
    "emboss": Filter("Emboss", "Stylise", (_f("angle", "Light from", -180, 180, 135, 1, "deg"), _f("height", "Height", 1, 100, 3, 1, "px"),
                                           _f("amount", "Amount", 1, 500, 100, 1, "%")),
                     lambda f, x, s, at: f.emboss(x, s["angle"], s["height"], s["amount"]), none),
    "find_edges": Filter("Find edges", "Stylise", (), lambda f, x, s, at: f.find_edges(x), none),
    "offset": Filter("Offset", "Stylise", (_f("dx", "Across", -8000, 8000, 100, 1, "px"), _f("dy", "Down", -8000, 8000, 100, 1, "px")),
                     lambda f, x, s, at: f.offset(x, round(s["dx"]), round(s["dy"]), True), none),
    "vignette": Filter("Vignette", "Lens", (_f("amount", "Amount", -100, 100, -40), _f("midpoint", "Middle", 0, 100, 50, 1, "%")),
                       lambda f, x, s, at: f.vignette(x, s["amount"] / 100, s["midpoint"] / 100, **_lens(at)), none),
    "distort": Filter("Lens distortion", "Lens", (_f("k1", "Bulge", -100, 100, 0), _f("k2", "At the edges", -100, 100, 0)),
                      lambda f, x, s, at: f.distort(x, s["k1"] / 200, s["k2"] / 200, **_lens(at)), far),
    "fringe": Filter("Colour fringes", "Lens", (_f("red", "Red", -100, 100, 0, 0.5), _f("blue", "Blue", -100, 100, 0, 0.5)),
                     lambda f, x, s, at: f.fringe(x, 1 + s["red"] / 10000, 1 + s["blue"] / 10000, **_lens(at)), far),
}
GROUPS = tuple(dict.fromkeys(f.group for f in FILTERS.values()))


def defaults(name: str) -> dict[str, Any]:
    f = FILTERS[name]
    return {**{x.name: x.default for x in f.fields}, **{k: options[0][0] for k, _, options in f.choices}}


def clean(name: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Settings as they came from a file: known ones only, each within its limits."""
    if name not in FILTERS or not isinstance(settings, dict):
        raise ValueError(f"An unknown filter: {name}")
    out = defaults(name)
    for x in FILTERS[name].fields:
        v = settings.get(x.name, x.default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError(f"{x.label} must be a number")
        out[x.name] = min(x.high, max(x.low, v))
    for key, label, options in FILTERS[name].choices:
        if settings.get(key, options[0][0]) not in [v for v, _ in options]:
            raise ValueError(f"{label} isn't one of its choices")
        out[key] = settings.get(key, options[0][0])
    return out


def run(pixels: np.ndarray, filters: list, at: At | None = None) -> np.ndarray:
    """The filters one after the other."""
    from pixport import filters as f
    at = at or At((0, 0), (pixels.shape[1], pixels.shape[0]))
    for name, s in filters:
        pixels = FILTERS[name].run(f, np.ascontiguousarray(pixels), {**defaults(name), **s}, at)
    return pixels


def applied(canvas: Any, layer: int, filters: list, size: tuple[int, int]) -> tuple[np.ndarray, np.ndarray, tuple[int, int, int, int]]:
    """(the layer's pixels, what the filters make of them, their box). The box goes past what the layer holds as far as
    the filters draw, but not past the picture: a layer that fills it has no soft edge after a blur."""
    x, y, w, h = canvas.bounds(layer)
    a = np.asarray(canvas.get(layer, x, y, w, h))[..., 3]
    rows, cols = np.flatnonzero(a.any(1)), np.flatnonzero(a.any(0))
    if len(rows):
        x, y, w, h = x + int(cols[0]), y + int(rows[0]), int(cols[-1] - cols[0]) + 1, int(rows[-1] - rows[0]) + 1
    room = math.ceil(sum(FILTERS[n].reach({**defaults(n), **s}) for n, s in filters))
    x0, y0 = max(x - room, min(0, x)), max(y - room, min(0, y))
    x1, y1 = min(x + w + room, max(size[0], x + w)), min(y + h + room, max(size[1], y + h))
    box = (x0, y0, x1 - x0, y1 - y0)
    pixels = np.ascontiguousarray(canvas.get(layer, *box))
    return pixels, run(pixels, filters, At((x0, y0), size)), box
