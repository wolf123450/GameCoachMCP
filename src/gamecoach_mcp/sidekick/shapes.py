"""Shapes drawn over the game: checking them, mapping them to the screen, laying them out,
noticing that the view under them changed, and rendering a preview. No Tk and no win32 in here.

A shape comes in as a dict in the pixels of an image the model was sent (``parse_shapes``), is
kept in screen pixels relative to the top left corner of what that image showed (``scale``), and
is turned into lines, ovals, rectangles and labels (``plan``) that both the on-screen window and
the preview draw.
"""

from __future__ import annotations

import io
import math
from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

Point = tuple[float, float]
Bounds = tuple[int, int, int, int]
"""x1, y1, x2, y2."""

COLORS = {
    "yellow": "#FFE600",
    "cyan": "#00E5FF",
    "magenta": "#FF3DF2",
    "green": "#39FF14",
    "red": "#FF3B30",
    "orange": "#FF9500",
    "white": "#FFFFFF",
}
DEFAULT_COLOR = "yellow"
OUTLINE = "#050505"
"""The dark edge around every bright line, so it shows on bright scenes too."""
LABEL_BG = "#101216"

MAX_SHAPES = 40
MAX_POINTS = 100
MAX_LABEL = 60
EDGE_TOLERANCE = 0.02
"""A coordinate this far outside the image (share of its size) is moved to the edge."""


class Shape(NamedTuple):
    kind: str
    """"box" or "ellipse" (two opposite corners), or "path" (two or more points)."""
    points: tuple[Point, ...]
    color: str = DEFAULT_COLOR
    label: str = ""
    arrow: bool = False
    """A path with an arrowhead at its last point."""


# --- parsing -----------------------------------------------------------------------------------

_COMMON = {"type", "color", "label"}
_KEYS = {
    "box": {"x1", "y1", "x2", "y2"},
    "circle": {"x", "y", "radius"},
    "ellipse": {"x", "y", "radius_x", "radius_y"},
    "path": {"points", "arrow"},
    "arrow": {"from", "to"},
}


def parse_shapes(specs: object, width: int, height: int) -> list[Shape]:
    """Check the model's shapes against a width x height image. Raises ValueError with a message
    that says what to change."""
    if not isinstance(specs, (list, tuple)):
        raise ValueError("shapes must be a list of shape objects")  # noqa: TRY004
    if len(specs) > MAX_SHAPES:
        raise ValueError(f"too many shapes ({len(specs)}); at most {MAX_SHAPES}")
    shapes = []
    for number, spec in enumerate(specs, 1):
        try:
            shapes.append(_parse(spec, width, height))
        except ValueError as e:
            raise ValueError(f"shape {number}: {e}") from None
    return shapes


def _parse(spec: object, width: int, height: int) -> Shape:
    if not isinstance(spec, dict):
        raise ValueError("not an object")  # noqa: TRY004
    kind = spec.get("type")
    if kind not in _KEYS:
        raise ValueError(f'"type" must be one of {", ".join(_KEYS)}, not {kind!r}')
    unknown = set(spec) - _COMMON - _KEYS[kind]
    if unknown:
        raise ValueError(
            f"a {kind} has no {', '.join(sorted(map(repr, unknown)))}; it takes "
            f"{', '.join(sorted(_KEYS[kind] | _COMMON - {'type'}))}"
        )
    color = spec.get("color") or DEFAULT_COLOR
    if not isinstance(color, str) or color.lower() not in COLORS:
        raise ValueError(f"unknown color {color!r}; use one of: {', '.join(COLORS)}")
    label = spec.get("label") or ""
    if not isinstance(label, str):
        raise ValueError("label must be text")  # noqa: TRY004
    label = " ".join(label.split())
    if len(label) > MAX_LABEL:
        raise ValueError(f"label is longer than {MAX_LABEL} characters; say the rest in words")

    def x_of(value: object, name: str) -> float:
        return _coordinate(value, name, width, width, height)

    def y_of(value: object, name: str) -> float:
        return _coordinate(value, name, height, width, height)

    def point(value: object, name: str) -> Point:
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ValueError(f"{name} must be [x, y]")
        return x_of(value[0], f"{name} x"), y_of(value[1], f"{name} y")

    color, arrow = color.lower(), False
    if kind == "box":
        xs = sorted(x_of(spec.get(k), k) for k in ("x1", "x2"))
        ys = sorted(y_of(spec.get(k), k) for k in ("y1", "y2"))
        if xs[1] - xs[0] < 2 or ys[1] - ys[0] < 2:
            raise ValueError("the box is empty: x1,y1 and x2,y2 are opposite corners")
        return Shape("box", ((xs[0], ys[0]), (xs[1], ys[1])), color, label)
    if kind in ("circle", "ellipse"):
        x, y = x_of(spec.get("x"), "x"), y_of(spec.get("y"), "y")
        names = ("radius", "radius") if kind == "circle" else ("radius_x", "radius_y")
        rx, ry = (_radius(spec.get(n), n, max(width, height)) for n in names)
        return Shape("ellipse", ((x - rx, y - ry), (x + rx, y + ry)), color, label)
    if kind == "arrow":
        points = (point(spec.get("from"), "from"), point(spec.get("to"), "to"))
        arrow = True
    else:
        raw = spec.get("points")
        if not isinstance(raw, (list, tuple)) or not 2 <= len(raw) <= MAX_POINTS:
            raise ValueError(f"points must be a list of 2 to {MAX_POINTS} [x, y] pairs")
        points = tuple(point(p, f"point {i}") for i, p in enumerate(raw, 1))
        arrow = spec.get("arrow", False)
        if not isinstance(arrow, bool):
            raise ValueError("arrow must be true or false")
    if all(math.dist(points[0], p) < 2 for p in points):
        raise ValueError("all its points are in the same place")
    return Shape("path", points, color, label, arrow)


def _number(value: object, name: str) -> float:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not ok or not math.isfinite(value):
        raise ValueError(f"{name} must be a number, not {value!r}")
    return float(value)


def _coordinate(value: object, name: str, limit: int, width: int, height: int) -> float:
    number = _number(value, name)
    slack = limit * EDGE_TOLERANCE
    if not -slack <= number <= limit + slack:
        raise ValueError(
            f"{name}={number:g} is outside the image, which is {width}x{height}; use pixels of "
            "the last image you received"
        )
    return min(float(limit), max(0.0, number))


def _radius(value: object, name: str, limit: int) -> float:
    number = _number(value, name)
    if not 1 <= number <= limit:
        raise ValueError(f"{name} must be from 1 to {limit} pixels, not {number:g}")
    return number


def scale(shapes: Sequence[Shape], sx: float, sy: float) -> list[Shape]:
    """The shapes with x multiplied by sx and y by sy: image pixels to screen pixels (relative to
    the top left corner of what the image showed), and back."""
    return [s._replace(points=tuple((x * sx, y * sy) for x, y in s.points)) for s in shapes]


def bounding_box(shape: Shape) -> tuple[float, float, float, float]:
    xs, ys = zip(*shape.points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def regions(shapes: Sequence[Shape], width: int, height: int) -> list[tuple[float, ...]]:
    """Each shape's surroundings as fractions of the area, for ``view_changed``."""
    out = []
    for shape in shapes:
        x1, y1, x2, y2 = bounding_box(shape)
        fx1, fx2 = _widen(x1 / width, x2 / width)
        fy1, fy2 = _widen(y1 / height, y2 / height)
        out.append((fx1, fy1, fx2, fy2))
    return out


def _widen(low: float, high: float, at_least: float = 0.2) -> tuple[float, float]:
    """At least this share of the area, inside it. A little context makes a pan visible, and one
    animated thing does not decide it."""
    size = min(1.0, max(at_least, high - low + at_least / 2))
    start = min(1.0 - size, max(0.0, (low + high - size) / 2))
    return start, start + size


# --- layout ------------------------------------------------------------------------------------


class Stroke(NamedTuple):
    kind: str
    """"line", "rect", "oval" or "head" (a filled arrowhead)."""
    coords: tuple[float, ...]
    color: str


class Label(NamedTuple):
    x: int
    y: int
    """Top left corner of its background."""
    width: int
    height: int
    text: str
    color: str


class Plan(NamedTuple):
    """What to draw, in pixels relative to the area. Draw every stroke dark and ``line + 2 *
    edge`` wide first, then every stroke bright and ``line`` wide, then the labels."""

    strokes: tuple[Stroke, ...]
    labels: tuple[Label, ...]
    line: int
    edge: int
    font: int
    """Label text height in pixels."""
    padding: int


def line_width(area_h: int) -> int:
    return max(3, round(area_h / 360))


def font_pixels(area_h: int) -> int:
    return max(12, round(area_h / 60))


def plan(
    shapes: Sequence[Shape], area_w: int, area_h: int, measure: Callable[[str, int], tuple[int, int]]
) -> Plan:
    """``measure(text, font_pixels)`` gives the drawn size of a label's text."""
    line, font = line_width(area_h), font_pixels(area_h)
    edge, padding = max(2, line // 2), max(3, font // 5)
    strokes, labels = [], []
    for shape in shapes:
        flat = tuple(v for p in shape.points for v in p)
        if shape.kind == "path":
            strokes.append(Stroke("line", flat, shape.color))
            if shape.arrow:
                head = _arrowhead(shape.points, line * 5)
                strokes[-1] = Stroke("line", _shorten(shape.points, line * 3), shape.color)
                strokes.append(Stroke("head", head, shape.color))
        else:
            kind = "rect" if shape.kind == "box" else "oval"
            strokes.append(Stroke(kind, flat, shape.color))
        if shape.label:
            text_w, text_h = measure(shape.label, font)
            width, height = text_w + 2 * padding, text_h + 2 * padding
            if shape.kind == "path":  # at the start: the end is what points at the thing
                x, y = shape.points[0]
                anchor = (x, y, x, y)
            else:
                anchor = bounding_box(shape)
            x, y = place_label(anchor, width, height, area_w, area_h, line + edge + 2)
            labels.append(Label(x, y, width, height, shape.label, shape.color))
    return Plan(tuple(strokes), tuple(labels), line, edge, font, padding)


def place_label(
    anchor: tuple[float, float, float, float],
    width: int,
    height: int,
    area_w: int,
    area_h: int,
    gap: int,
) -> tuple[int, int]:
    """Above the anchor, else below it, else just inside its top; always inside the area."""
    x1, y1, _, y2 = anchor
    y = y1 - gap - height
    if y < 0:
        y = y2 + gap
        if y + height > area_h:
            y = y1 + gap
    x = max(0, min(round(x1), area_w - width))
    return x, max(0, min(round(y), area_h - height))


def _last_segment(points: Sequence[Point]) -> tuple[Point, Point, float]:
    """The end point, the nearest earlier point that differs from it, and their distance."""
    end = points[-1]
    for start in reversed(points[:-1]):
        length = math.dist(start, end)
        if length >= 1:
            return start, end, length
    return points[0], end, 1.0


def _arrowhead(points: Sequence[Point], size: float) -> tuple[float, ...]:
    (sx, sy), (ex, ey), length = _last_segment(points)
    size = min(size, max(length, size / 2))
    ux, uy = (ex - sx) / length, (ey - sy) / length
    bx, by = ex - ux * size, ey - uy * size
    half = size * 0.55
    return (ex, ey, bx - uy * half, by + ux * half, bx + uy * half, by - ux * half)


def _shorten(points: Sequence[Point], by: float) -> tuple[float, ...]:
    """The line stops inside the arrowhead, so its blunt end does not stick out of the tip."""
    (sx, sy), (ex, ey), length = _last_segment(points)
    keep = max(0.0, length - by) / length
    flat = [v for p in points[:-1] for v in p]
    return (*flat, sx + (ex - sx) * keep, sy + (ey - sy) * keep)


def bounds(layout: Plan, area_w: int, area_h: int) -> Bounds:
    """The part of the area the plan covers, so the window over the game is no larger."""
    margin = layout.line / 2 + layout.edge + 2
    xs: list[float] = []
    ys: list[float] = []
    for stroke in layout.strokes:
        xs += [v + d for v in stroke.coords[::2] for d in (-margin, margin)]
        ys += [v + d for v in stroke.coords[1::2] for d in (-margin, margin)]
    for label in layout.labels:
        xs += [label.x, label.x + label.width]
        ys += [label.y, label.y + label.height]
    if not xs:
        return 0, 0, 1, 1
    x1 = min(area_w - 1, max(0, math.floor(min(xs))))
    y1 = min(area_h - 1, max(0, math.floor(min(ys))))
    x2 = max(x1 + 1, min(area_w, math.ceil(max(xs))))
    y2 = max(y1 + 1, min(area_h, math.ceil(max(ys))))
    return x1, y1, x2, y2


# --- has the view changed? ---------------------------------------------------------------------

FINGERPRINT = (320, 180)
_FLAT = 6.0
"""Standard deviation below which a patch is too plain to compare by its structure."""
_LOCAL_GONE = 0.1
"""Under this, what was around the shape was replaced, whatever the rest looks like."""
_LOCAL_SAME = 0.5
"""Under this it counts only if the rest of the view changed somewhat too (``_GLOBAL_STEADY``), so
that a pulsing glow or a small tooltip on the target does not count."""
_GLOBAL_STEADY = 0.8
_GLOBAL_GONE = 0.35
_GLOBAL_SAME = 0.6
"""Used when no shape has anything under it to compare."""


def fingerprint(image: Image.Image) -> Image.Image:
    """A small grayscale copy, enough to tell one view from another."""
    return image.convert("L").resize(FINGERPRINT, Image.Resampling.BILINEAR)


def view_changed(
    before: Image.Image, now: Image.Image, around: Sequence[tuple[float, ...]] = ()
) -> bool:
    """True if what was under the shapes is clearly no longer there: panned, scrolled, closed or
    replaced. Both images are fingerprints; ``around`` comes from ``regions``.

    Patches are compared by correlation, which ignores overall brightness (flashes, dimming,
    pulsing glows) and reacts to edges that moved."""
    a = np.asarray(before, dtype=np.float32)
    b = np.asarray(now, dtype=np.float32)
    whole = _similarity(a, b)
    if whole is not None and whole < _GLOBAL_GONE:
        return True
    height, width = a.shape
    scores = []
    for x1, y1, x2, y2 in around:
        box = (
            slice(int(y1 * height), max(int(y1 * height) + 2, round(y2 * height))),
            slice(int(x1 * width), max(int(x1 * width) + 2, round(x2 * width))),
        )
        score = _similarity(a[box], b[box])
        if score is not None:
            scores.append(score)
    if scores:

        def most(below: float) -> bool:
            return sum(s < below for s in scores) * 2 > len(scores)

        steady = whole is not None and whole >= _GLOBAL_STEADY
        return most(_LOCAL_GONE) or (most(_LOCAL_SAME) and not steady)
    if whole is not None:
        return whole < _GLOBAL_SAME
    return abs(float(a.mean() - b.mean())) > 30


def _similarity(a: np.ndarray, b: np.ndarray) -> float | None:
    """Correlation of two patches, -1 to 1; None if both are plain and about as bright."""
    spread_a, spread_b = float(a.std()), float(b.std())
    if max(spread_a, spread_b) < _FLAT:
        return None if abs(float(a.mean() - b.mean())) <= 30 else 0.0
    if min(spread_a, spread_b) < 0.5:
        return 0.0
    return float(((a - a.mean()) * (b - b.mean())).mean() / (spread_a * spread_b))


# --- preview -----------------------------------------------------------------------------------


def _font(pixels: int) -> Any:
    try:
        return ImageFont.truetype("segoeuib.ttf", pixels)
    except OSError:
        return ImageFont.load_default(size=pixels)


def render_preview(jpeg: bytes, shapes: Sequence[Shape], quality: int = 80) -> bytes:
    """The image with the shapes (in its own pixels) drawn on it, as on screen."""
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    draw = ImageDraw.Draw(image)

    def measure(text: str, pixels: int) -> tuple[int, int]:
        return math.ceil(draw.textlength(text, font=_font(pixels))), math.ceil(pixels * 1.3)

    layout = plan(shapes, image.width, image.height, measure)
    for dark in (True, False):
        width = layout.line + (2 * layout.edge if dark else 0)
        for stroke in layout.strokes:
            color = OUTLINE if dark else COLORS[stroke.color]
            c = stroke.coords
            if stroke.kind == "line":
                draw.line(c, fill=color, width=width, joint="curve")
                for x, y in (c[:2], c[-2:]):  # round ends
                    r = width / 2
                    draw.ellipse((x - r, y - r, x + r, y + r), fill=color)
            elif stroke.kind == "head":
                draw.polygon(c, fill=color)
                if dark:
                    draw.line((*c, *c[:2]), fill=color, width=2 * layout.edge + 1, joint="curve")
            else:
                half = width / 2  # Pillow draws an outline inwards, Tk around the edge
                box = (c[0] - half, c[1] - half, c[2] + half, c[3] + half)
                shape = draw.rectangle if stroke.kind == "rect" else draw.ellipse
                shape(box, outline=color, width=width)
    for label in layout.labels:
        draw.rectangle(
            (label.x, label.y, label.x + label.width, label.y + label.height), fill=LABEL_BG
        )
        draw.text(
            (label.x + layout.padding, label.y + layout.padding),
            label.text,
            fill=COLORS[label.color],
            font=_font(layout.font),
        )
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=quality)
    return out.getvalue()
