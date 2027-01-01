"""Where each on-screen pop-up goes. No Tk in here; layout.py remembers the choices.

A place is either a preset (a corner or edge plus a distance from it) or a custom spot the
player dragged the pop-up to. A custom spot is kept as fractions of the free room in the captured
area (x=0 touches the left edge, 1 the right one, 0.5 is centred), so it survives a change of
resolution, window size or pop-up size and is always fully inside the area.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import NamedTuple

KINDS = ("badge", "toast", "text")
MARGIN = 16

Rect = tuple[int, int, int, int]
"""left, top, width, height."""


class Preset(NamedTuple):
    position: str
    offset_percent: float = 0.0


class Custom(NamedTuple):
    x: float
    y: float


Place = Preset | Custom


class Box(NamedTuple):
    """A size the player chose, as shares of the captured area's width and height."""

    width: float
    height: float


SCALE_MIN, SCALE_MAX = 0.6, 2.5
"""How far the badge and screenshot notice can be scaled."""


def clamp_scale(scale: float) -> float:
    return min(SCALE_MAX, max(SCALE_MIN, scale))


def drag_scale(scale: float, width: int, height: int, dx: int, dy: int) -> float:
    """The scale after the corner of a width x height box at `scale` moved by dx, dy. The pointer
    is projected on the diagonal, so the proportions stay."""
    factor = 1 + (dx * width + dy * height) / max(1, width * width + height * height)
    return round(clamp_scale(scale * factor), 2)


def drag_size(
    start: tuple[int, int], move: tuple[int, int], low: tuple[int, int], high: tuple[int, int]
) -> tuple[int, int]:
    """Width and height after the corner moved, kept between low and high (low wins)."""
    width, height = (
        max(lo, min(s + d, hi)) for s, d, lo, hi in zip(start, move, low, high, strict=True)
    )
    return width, height


def to_box(area: Rect, width: int, height: int) -> Box:
    _, _, area_w, area_h = area
    return Box(
        round(min(1.0, width / max(1, area_w)), 5), round(min(1.0, height / max(1, area_h)), 5)
    )


def corner(position: str, area: Rect, width: int, height: int, offset: int = 0) -> tuple[int, int]:
    """Top-left pixel for a width x height box at `position` inside area.
    `offset` moves it further from the top or bottom edge."""
    left, top, area_w, area_h = area
    vertical, horizontal = position.split("-")
    if horizontal == "left":
        x = left + MARGIN
    elif horizontal == "right":
        x = left + area_w - width - MARGIN
    else:
        x = left + (area_w - width) // 2
    if vertical == "top":
        y = top + MARGIN + offset
    else:
        y = top + area_h - height - MARGIN - offset
    return x, y


def clamp(area: Rect, x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """Move the box fully inside the area (to its top-left if it is bigger than the area)."""
    left, top, area_w, area_h = area
    return (
        max(left, min(x, left + area_w - width)),
        max(top, min(y, top + area_h - height)),
    )


def locate(place: Place, area: Rect, width: int, height: int, extra: int = 0) -> tuple[int, int]:
    """Top-left pixel of the box. `extra` pushes a preset further from its edge."""
    left, top, area_w, area_h = area
    if isinstance(place, Custom):
        x = left + round(place.x * max(0, area_w - width))
        y = top + round(place.y * max(0, area_h - height))
    else:
        offset = round(area_h * place.offset_percent / 100) + extra
        x, y = corner(place.position, area, width, height, offset)
    return clamp(area, x, y, width, height)


def to_custom(area: Rect, x: int, y: int, width: int, height: int) -> Custom:
    """The custom place for a box dropped at x, y."""
    left, top, area_w, area_h = area

    def share(distance: int, room: int) -> float:
        return round(min(1.0, max(0.0, distance / room)), 5) if room > 0 else 0.5

    return Custom(share(x - left, area_w - width), share(y - top, area_h - height))


def _overlap(a: Rect, b: Rect) -> bool:
    return (
        a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]
    )


def beside(
    area: Rect,
    anchor: Rect,
    width: int,
    height: int,
    avoid: Collection[Rect] = (),
    below: int = 0,
    gap: int = 8,
) -> tuple[int, int]:
    """Top-left pixel for a box next to `anchor` that covers neither it nor `avoid`. Where there
    is no such room, it goes over the anchor's right side, `below` pixels under its top."""
    left, top, anchor_w, anchor_h = anchor
    for x, y in (
        (left + anchor_w + gap, top),
        (left - gap - width, top),
        (left, top + anchor_h + gap),
        (left, top - gap - height),
    ):
        x, y = clamp(area, x, y, width, height)
        if not any(_overlap((x, y, width, height), other) for other in (anchor, *avoid)):
            return x, y
    return clamp(area, left + anchor_w - width, top + below, width, height)
