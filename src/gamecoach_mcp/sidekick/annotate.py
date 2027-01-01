"""Drawing on the game on the model's behalf. No Tk in here.

Remembers what the last image sent to the model showed, turns shapes in that image's pixels into
screen pixels, and while a drawing is up watches that it still points at something: the window
may move (the drawing follows) or the view under it may change (the drawing is removed).
"""

from __future__ import annotations

import io
import logging
import math
import threading
import time
from collections.abc import Callable
from typing import Any, NamedTuple

from PIL import Image

from . import shapes
from .placement import Rect

log = logging.getLogger("gamecoach.output")

DEFAULT_SECONDS = 20.0
MIN_SECONDS, MAX_SECONDS = 3.0, 180.0
CHECK_SECONDS = 0.5
"""How often the view under a drawing is compared."""
CHANGED_CHECKS = 2
"""So many comparisons in a row must differ, so that a flash does not remove the drawing."""

VIEW_MOVED = (
    "Nothing drawn: what is on screen no longer matches your last image (the player scrolled, "
    "closed a menu, or another window is over the game). Take a new screenshot and aim again, or "
    "pass keep_on_view_change=true if the scene is simply moving."
)
UNAVAILABLE = "Not drawn: drawing needs Windows and [indicator] drawing = true in sidekick.toml."
NO_IMAGE = (
    "Nothing drawn: you have not received an image to take coordinates from. Call screenshot "
    "(or recent_frames or wait_for_moment while watching) first, then use pixels of that image."
)


class Shot(NamedTuple):
    """An image that was sent to the model, and what it showed."""

    jpeg: bytes
    width: int
    height: int
    area: Rect
    """The screen rectangle it showed: left, top, width, height in physical pixels."""
    hwnd: int = 0
    """The window captured; 0 for a monitor."""


def image_size(jpeg: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(jpeg)) as image:
        return image.size


class _Drawing(NamedTuple):
    """What is on screen. Replaced, never changed in place."""

    shapes: tuple[shapes.Shape, ...]
    """Screen pixels, relative to the top left corner of `area`."""
    area: Rect
    hwnd: int
    keep: bool
    """Keep it when the view changes."""
    deadline: float


Grab = Callable[[Rect], Image.Image]
"""Screen rectangle to its fingerprint."""
WindowRect = Callable[[int], Rect | None]
"""Where a window is now; None if it is closed, hidden or minimized."""


class Annotator:
    """`screen` returns the Indicator (show_drawing, move_drawing, hide_drawing). The methods are
    safe from any thread."""

    def __init__(
        self,
        screen: Callable[[], Any],
        grab: Grab,
        window_rect: WindowRect,
        clock: Callable[[], float] = time.monotonic,
        watch: bool = True,
    ) -> None:
        self._screen = screen
        self._grab = grab
        self._window_rect = window_rect
        self._clock = clock
        self._watch = watch
        self._lock = threading.RLock()
        self._shot: Shot | None = None
        self._drawing: _Drawing | None = None
        self._reference: Image.Image | None = None
        self._changed = 0
        self._stop: threading.Event | None = None

    def seen(self, shot: Shot) -> None:
        """The model was just sent this image: coordinates now refer to it."""
        self._shot = shot

    @property
    def shot(self) -> Shot | None:
        return self._shot

    @property
    def drawn(self) -> tuple[shapes.Shape, ...]:
        """What is up now (screen pixels relative to its area)."""
        with self._lock:
            drawing = self._drawing
            if drawing is None or self._clock() >= drawing.deadline:
                return ()
            return drawing.shapes

    # --- drawing -----------------------------------------------------------------------------

    def draw(
        self,
        specs: object,
        seconds: float = DEFAULT_SECONDS,
        add: bool = False,
        keep: bool = False,
    ) -> tuple[str, tuple[shapes.Shape, ...]]:
        """Put `specs` on screen. Returns what to tell the model, and everything drawn in the
        pixels of its last image (empty if nothing was drawn). Raises ValueError for bad input."""
        shot = self._shot
        if shot is None:
            return NO_IMAGE, ()
        new = shapes.parse_shapes(specs, shot.width, shot.height)
        if not new:
            if add:
                return "Nothing added: the list of shapes is empty.", ()
            self.clear()
            return "Drawing cleared.", ()
        seconds = _seconds(seconds)
        area = self._locate(shot)
        if isinstance(area, str):
            return f"Nothing drawn: {area} Take a new screenshot first.", ()
        seen = self._seen_fingerprint(shot)
        placed = shapes.scale(new, area[2] / shot.width, area[3] / shot.height)
        if not keep and seen is not None and self._differs(seen, area, placed):
            return VIEW_MOVED, ()
        notes = []
        with self._lock:
            old = self._drawing if self._clock() < _deadline(self._drawing) else None
            kept: tuple[shapes.Shape, ...] = ()
            if add:
                if old is None:
                    notes.append("The earlier drawing was already gone, so only these are up.")
                elif old.hwnd != shot.hwnd or old.area[2:] != area[2:]:
                    notes.append("The earlier drawing was of another view and was removed.")
                else:
                    kept = old.shapes
            everything = (*kept, *placed)
            if len(everything) > shapes.MAX_SHAPES:
                raise ValueError(
                    f"{len(everything)} shapes would be up; at most {shapes.MAX_SHAPES}. "
                    "Replace the drawing instead of adding."
                )
            drawing = _Drawing(everything, area, shot.hwnd, keep, self._clock() + seconds)
            if not self._screen().show_drawing(list(everything), area, seconds):
                return UNAVAILABLE, ()
            self._start(drawing)
        count = len(everything)
        text = f"Drawn: {count} shape{'s' if count != 1 else ''} on screen for {seconds:.0f} s"
        text += "." if keep else ", or until the view under it changes."
        back = shapes.scale(everything, shot.width / area[2], shot.height / area[3])
        return " ".join([text, *notes]), tuple(back)

    def clear(self) -> bool:
        """Take the drawing off the screen. False if nothing was up."""
        with self._lock:
            drawing, self._drawing = self._drawing, None
            self._stop_watching()
            if drawing is None:
                return False
            self._screen().hide_drawing()
            return self._clock() < drawing.deadline

    def _locate(self, shot: Shot) -> Rect | str:
        """Where the image's subject is now, or why it cannot be drawn on."""
        if not shot.hwnd:
            return shot.area
        now = self._window_rect(shot.hwnd)
        if now is None:
            return "the game window is closed, minimized or hidden."
        if now[2:] != shot.area[2:]:
            return "the game window was resized since your last image."
        return now

    def _seen_fingerprint(self, shot: Shot) -> Image.Image | None:
        try:
            with Image.open(io.BytesIO(shot.jpeg)) as image:
                return shapes.fingerprint(image)
        except Exception:
            log.debug("could not read the last image", exc_info=True)
            return None

    def _differs(self, before: Image.Image, area: Rect, placed: list[shapes.Shape]) -> bool:
        try:
            now = self._grab(area)
        except Exception:
            log.warning("could not look at the screen before drawing", exc_info=True)
            return False
        return shapes.view_changed(before, now, shapes.regions(placed, area[2], area[3]))

    # --- watching what is drawn on -----------------------------------------------------------

    def _start(self, drawing: _Drawing) -> None:
        self._stop_watching()
        self._drawing = drawing
        self._reference = None
        self._changed = 0
        if not self._watch:
            return
        stop = self._stop = threading.Event()

        def run() -> None:
            while not stop.wait(CHECK_SECONDS):
                try:
                    if not self.check(stop):
                        return
                except Exception:
                    log.debug("could not check what is under the drawing", exc_info=True)

        threading.Thread(target=run, name="gamecoach-drawing", daemon=True).start()

    def _stop_watching(self) -> None:
        if self._stop is not None:
            self._stop.set()
            self._stop = None

    def check(self, stop: threading.Event | None = None) -> bool:
        """One look at the screen. False once there is nothing left to watch."""
        with self._lock:
            drawing = self._drawing
            if drawing is None or (stop is not None and stop.is_set()):
                return False
            if self._clock() >= drawing.deadline:  # the window hides itself
                self._drawing = None
                return False
        area = drawing.area
        if drawing.hwnd:
            now = self._window_rect(drawing.hwnd)
            if now is None or now[2:] != area[2:]:
                return not self._drop(drawing)
            if now != area:
                with self._lock:
                    if self._drawing is not drawing:
                        return True
                    drawing = self._drawing = drawing._replace(area=now)
                    self._screen().move_drawing(now)
                area = now
        if drawing.keep:
            return True
        image = self._grab(area)
        # The first look is what later ones are compared with: the draw itself checked that
        # it matched the model's image.
        if self._reference is None:
            self._reference = image
            return True
        around = shapes.regions(drawing.shapes, area[2], area[3])
        self._changed = (
            self._changed + 1 if shapes.view_changed(self._reference, image, around) else 0
        )
        return self._changed < CHANGED_CHECKS or not self._drop(drawing)

    def _drop(self, drawing: _Drawing) -> bool:
        """Remove `drawing`, unless another has replaced it meanwhile."""
        with self._lock:
            if self._drawing is not drawing:
                return False
            self.clear()
            return True


def _deadline(drawing: _Drawing | None) -> float:
    return drawing.deadline if drawing is not None else float("-inf")


def _seconds(value: object) -> float:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isnan(value)
    if not ok:
        raise ValueError(f"seconds must be a number, not {value!r}")
    return float(min(MAX_SECONDS, max(MIN_SECONDS, value)))
