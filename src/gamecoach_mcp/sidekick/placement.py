"""Where each on-screen pop-up goes, and remembering it. No Tk in here.

A place is either a preset (a corner or edge plus a distance from it) or a custom spot the
player dragged the pop-up to. A custom spot is kept as fractions of the free room in the captured
area (x=0 touches the left edge, 1 the right one, 0.5 is centred), so it survives a change of
resolution, window size or pop-up size and is always fully inside the area.

State file (.indicator_state.json), one optional entry per pop-up::

    {"version": 2, "popups": {"badge": {"position": "top-left", "offset_percent": 16},
                              "text": {"x": 0.5, "y": 0.8}}}

A pop-up without an entry uses the configured place. The first format,
``{"position": ..., "offset_percent": ...}``, still loads and applies to the badge and toast.
"""

from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path
from typing import NamedTuple

from .config import check_offset, normalize_position

log = logging.getLogger("gamecoach.output")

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


def _parse(entry: object) -> Place:
    if not isinstance(entry, dict):
        raise ValueError("not an object")  # noqa: TRY004
    if "position" in entry:
        return Preset(
            normalize_position(entry["position"]), check_offset(entry.get("offset_percent", 0))
        )
    values = (entry.get("x"), entry.get("y"))
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError("x and y must be numbers")
    return Custom(*(float(min(1, max(0, v))) for v in values))


def load_places(path: Path) -> dict[str, Place]:
    """The remembered places. Anything unreadable or wrong is left out, entry by entry."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")  # noqa: TRY004
        if "popups" not in data:
            old = _parse(data)
            return {"badge": old, "toast": old}
        entries = data["popups"]
        if not isinstance(entries, dict):
            raise ValueError("popups is not an object")  # noqa: TRY004
    except FileNotFoundError:
        return {}
    except Exception:
        log.warning("ignoring the unreadable indicator state file %s", path.name, exc_info=True)
        return {}
    places = {}
    for kind in KINDS:
        if kind in entries:
            try:
                places[kind] = _parse(entries[kind])
            except (ValueError, OverflowError):  # overflow: an absurdly long integer
                log.warning("ignoring the bad %s place in %s", kind, path.name, exc_info=True)
    return places


def save_places(path: Path, places: dict[str, Place]) -> bool:
    """Remember these places (none: delete the file). False if it could not be written."""
    try:
        if not places:
            path.unlink(missing_ok=True)
            return True
        tmp = path.with_name(path.name + ".tmp")
        data = {"version": 2, "popups": {k: v._asdict() for k, v in places.items()}}
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        log.warning("could not save the indicator position", exc_info=True)
        return False
