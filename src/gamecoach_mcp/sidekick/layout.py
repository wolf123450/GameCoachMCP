"""What the player chose about the pop-ups (places, sizes, text size, sound), and remembering it.

State file (.indicator_state.json). Everything is optional, and place and size are independent::

    {"version": 3,
     "popups": {"badge": {"position": "top-left", "offset_percent": 16, "scale": 1.4},
                "text": {"x": 0.5, "y": 0.8, "width": 0.4, "height": 0.2},
                "chat": {"x": 0.1, "y": 0.1, "width": 0.35, "height": 0.5}},
     "text_size": 24,
     "settings": {"sound": true, "notice": false, "volume": 0.4},
     "games": {"Path of Exile 2": {"popups": {...}, "text_size": 20}}}

``scale`` belongs to the badge and toast, ``width`` and ``height`` (shares of the captured area)
to the text pop-up and the chat history ("chat"). The chat history has a place of its own only
after it was resized. A pop-up without an entry uses the configured place and size. "games" holds a
whole layout per window title, used instead of the one at the top (an empty one means: everything as
configured). "settings" holds for all games. Version 2 had no "games". The first format, ``{"position": ..., "offset_percent": ...}``, still loads and applies to the badge and
toast.
"""

from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path
from typing import NamedTuple

from .config import TEXT_SIZE_MAX, TEXT_SIZE_MIN, check_offset, normalize_position
from .placement import KINDS, Box, Custom, Place, Preset, clamp_scale

log = logging.getLogger("gamecoach.output")

SCALED = ("badge", "toast")
"""Sized by a scale factor; the others by a Box."""
SAVED = (*KINDS, "chat")

Size = float | Box


class Layout(NamedTuple):
    """Replaced, never changed in place."""

    places: dict[str, Place]
    sizes: dict[str, Size]
    text_size: float | None = None
    """None = as configured."""


class Prefs(NamedTuple):
    """Choices for all games. None = as configured."""

    sound: bool | None = None
    notice: bool | None = None
    """The screenshot notice ([indicator] flash)."""
    volume: float | None = None


class Layouts(NamedTuple):
    """Everything in the state file. Replaced, never changed in place."""

    shared: Layout
    """For games without a layout of their own."""
    games: dict[str, Layout]
    """By window title."""
    prefs: Prefs = Prefs()


NO_LAYOUTS = Layouts(Layout({}, {}), {})


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"not a number: {value!r}")
    return float(value)


def _place(entry: object) -> Place | None:
    if not isinstance(entry, dict):
        raise ValueError("not an object")  # noqa: TRY004
    if "position" in entry:
        return Preset(
            normalize_position(entry["position"]), check_offset(entry.get("offset_percent", 0))
        )
    if "x" not in entry and "y" not in entry:
        return None  # only a size
    return Custom(*(min(1.0, max(0.0, _number(entry.get(k)))) for k in ("x", "y")))


def _size(kind: str, entry: object) -> Size | None:
    keys = ("scale",) if kind in SCALED else ("width", "height")
    if not isinstance(entry, dict) or not any(k in entry for k in keys):
        return None
    values = [_number(entry.get(k)) for k in keys]
    if min(values) <= 0:
        raise ValueError("a size must be above zero")
    if kind in SCALED:
        return clamp_scale(values[0])
    return Box(*(min(1.0, v) for v in values))


def load_layouts(path: Path) -> Layouts:
    """What was remembered. Anything unreadable or wrong is left out, piece by piece."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")  # noqa: TRY004
        if not any(key in data for key in ("popups", "games", "settings")):
            old = _place(data)
            if old is None:
                raise ValueError("no popups")
            return Layouts(Layout({"badge": old, "toast": old}, {}), {})
    except FileNotFoundError:
        return NO_LAYOUTS
    except Exception:
        log.warning("ignoring the unreadable indicator state file %s", path.name, exc_info=True)
        return NO_LAYOUTS
    shared = _parse(data, path.name) or Layout({}, {})
    games = data.get("games", {})
    if not isinstance(games, dict):
        log.warning("ignoring the bad games in %s", path.name)
        games = {}
    parsed = {title: _parse(entry, path.name) for title, entry in games.items() if title}
    games = {title: v for title, v in parsed.items() if v is not None}
    return Layouts(shared, games, _parse_prefs(data.get("settings", {}), path.name))


def _switch(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"not true or false: {value!r}")  # noqa: TRY004
    return value


def _volume(value: object) -> float:
    return min(1.0, max(0.0, _number(value)))


def _parse_prefs(data: object, name: str) -> Prefs:
    if not isinstance(data, dict):
        log.warning("ignoring the bad settings in %s", name)
        return Prefs()
    found = {}
    for key, parse in (("sound", _switch), ("notice", _switch), ("volume", _volume)):
        if key in data:
            try:
                found[key] = parse(data[key])
            except (ValueError, OverflowError):
                log.warning("ignoring the bad %s in %s", key, name, exc_info=True)
    return Prefs(**found)


def _parse(data: object, name: str) -> Layout | None:
    """One layout; None if it is no layout at all."""
    entries = data.get("popups", {}) if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        log.warning("ignoring a bad layout in %s", name)
        return None
    places: dict[str, Place] = {}
    sizes: dict[str, Size] = {}
    for kind in SAVED:
        if kind not in entries:
            continue
        parsers = (("place", _place, places), ("size", lambda e, k=kind: _size(k, e), sizes))
        for what, parse, into in parsers:
            try:
                value = parse(entries[kind])
            except (ValueError, OverflowError):  # overflow: an absurdly long integer
                log.warning("ignoring the bad %s %s in %s", kind, what, name, exc_info=True)
                continue
            if value is not None:
                into[kind] = value
    text_size = None
    if "text_size" in data:
        try:
            text_size = min(TEXT_SIZE_MAX, max(TEXT_SIZE_MIN, _number(data["text_size"])))
        except (ValueError, OverflowError):
            log.warning("ignoring the bad text_size in %s", name, exc_info=True)
    return Layout(places, sizes, text_size)


def _dump(layout: Layout) -> dict:
    popups: dict[str, dict] = {}
    for kind, place in layout.places.items():
        popups[kind] = place._asdict()
    for kind, size in layout.sizes.items():
        extra = size._asdict() if isinstance(size, Box) else {"scale": size}
        popups.setdefault(kind, {}).update(extra)
    data: dict = {"popups": popups}
    if layout.text_size is not None:
        data["text_size"] = layout.text_size
    return data


def save_layouts(path: Path, layouts: Layouts) -> bool:
    """Remember this (nothing chosen: delete the file). False if it could not be written."""
    try:
        if layouts == NO_LAYOUTS:
            path.unlink(missing_ok=True)
            return True
        data = {"version": 3, **_dump(layouts.shared)}
        prefs = {k: v for k, v in layouts.prefs._asdict().items() if v is not None}
        if prefs:
            data["settings"] = prefs
        if layouts.games:
            data["games"] = {title: _dump(layout) for title, layout in layouts.games.items()}
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        log.warning("could not save the indicator position", exc_info=True)
        return False
