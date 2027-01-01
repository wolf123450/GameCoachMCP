"""Moving and resizing pop-up windows with the mouse. UI thread only."""

from __future__ import annotations

import logging
import tkinter as tk
from collections.abc import Callable

from . import theme, tkhost
from .placement import Rect, clamp

log = logging.getLogger("gamecoach.output")

_MIN_MOVE = 3
"""Pixels the pointer must travel before a click counts as a drag."""


def grip_side(area_h: int) -> int:
    """The side of the square resize grip, in pixels, on a captured area this high."""
    return max(18, round(22 * area_h / 1080))


def show_grip(win: tkhost.ClickThroughWindow, side: int) -> None:
    """Draw the resize grip in the window's bottom right corner."""
    grip = win.widgets.get("grip")
    if grip is None:
        grip = tk.Canvas(
            win.top, bg=theme.BG, highlightthickness=0, borderwidth=0, takefocus=0,
            cursor="size_nw_se",
        )
        win.widgets["grip"] = grip
    grip.configure(width=side, height=side)
    grip.delete("all")
    for share in (0.15, 0.45, 0.75):  # three diagonal strokes
        start = round(side * share)
        grip.create_line(start, side - 2, side - 2, start, fill=theme.DRAG, width=2)
    grip.place(relx=1.0, rely=1.0, anchor="se")


def hide_grip(win: tkhost.ClickThroughWindow) -> None:
    grip = win.widgets.get("grip")
    if grip is not None:
        grip.place_forget()


class Grip:
    """One pull on a window's resize grip. `resize(width, height, dx, dy)` gets the size at the
    press and how far the pointer is from where it was pressed; `done()` runs after a pull that
    moved."""

    def __init__(
        self,
        win: tkhost.ClickThroughWindow,
        side: Callable[[], int],
        begin: Callable[[], None],
        resize: Callable[[int, int, int, int], None],
        done: Callable[[], None],
    ) -> None:
        self.win = win
        self.held = False
        self._moved = False
        self._start = (0, 0, 0, 0)  # pointer x, y and window width, height at the press
        self._side, self._begin, self._resize, self._done = side, begin, resize, done

    def press(self, x: int, y: int) -> bool:
        """True if the press was on the grip, which now holds it."""
        self.cancel()
        left, top = self.win.origin()
        _, _, width, height = self.win.rect
        side = self._side()
        if x - left < width - side or y - top < height - side:
            return False
        self.held, self._moved = True, False
        self._start = (x, y, width, height)
        self._begin()
        return True

    def motion(self, x: int, y: int) -> None:
        if not self.held:
            return
        start_x, start_y, width, height = self._start
        dx, dy = x - start_x, y - start_y
        if not self._moved and max(abs(dx), abs(dy)) < _MIN_MOVE:
            return
        self._moved = True
        self._resize(width, height, dx, dy)

    def release(self, x: int, y: int) -> None:
        try:
            self.motion(x, y)
        finally:
            self.finish()  # never stay held: the next drag would resize too

    def finish(self) -> None:
        """Let go where it is, keeping what was reached."""
        moved = self.held and self._moved
        self.cancel()
        if moved:
            self._done()

    def cancel(self) -> None:
        self.held = self._moved = False


class Draggable:
    """Lets the player drag `win` around inside `bounds()`; `on_drop()` runs after each move.
    With a `grip`, pulling that corner resizes instead. `moved()` runs at every step, to take
    along what sits on the window."""

    def __init__(
        self,
        win: tkhost.ClickThroughWindow,
        bounds: Callable[[], Rect],
        on_drop: Callable[[], None],
        grip: Grip | None = None,
        moved: Callable[[], None] = lambda: None,
    ) -> None:
        self.win = win
        self.grip = grip
        self._pressed = False
        self._moved = False
        self._grab = (0, 0, 0, 0)  # pointer x, y and window x, y at the press
        self._bounds = bounds
        self._on_drop = on_drop
        self._on_step = moved
        win.set_mouse(self._press, self._motion, self._release, cursor="fleur")

    @property
    def resizing(self) -> bool:
        return self.grip is not None and self.grip.held

    @property
    def dragging(self) -> bool:
        """The player has hold of it, to move or resize."""
        return self._pressed or self.resizing

    def stop(self) -> None:
        """Back to click-through. A drag still under way counts as dropped where it is."""
        try:
            self._commit()
        finally:
            self.win.set_mouse()  # whatever happens, stop taking the game's clicks

    def _press(self, x: int, y: int) -> None:
        origin = self.win.origin()
        if origin != self.win.rect[:2]:
            log.warning("a pop-up was at %s, not at %s", origin, self.win.rect[:2])
        if self.grip is not None and self.grip.press(x, y):
            return
        self._pressed, self._moved = True, False
        self._grab = (x, y, *origin)

    def _motion(self, x: int, y: int) -> None:
        if self.resizing:
            self.grip.motion(x, y)
        if not self._pressed:
            return
        start_x, start_y, left, top = self._grab
        dx, dy = x - start_x, y - start_y
        if not self._moved and max(abs(dx), abs(dy)) < _MIN_MOVE:
            return
        self._moved = True
        _, _, width, height = self.win.rect
        x, y = clamp(self._bounds(), left + dx, top + dy, width, height)
        self.win.place(x, y, width, height)
        self._on_step()

    def _release(self, x: int, y: int) -> None:
        try:
            self._motion(x, y)
        finally:
            self._commit()

    def _commit(self) -> None:
        if self.resizing:
            self.grip.finish()
        moved = self._pressed and self._moved
        self._pressed = self._moved = False
        if moved:
            self._on_drop()
