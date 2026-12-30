"""Dragging a pop-up window with the mouse. UI thread only."""

from __future__ import annotations

import logging
from collections.abc import Callable

from . import tkhost
from .placement import Rect, clamp

log = logging.getLogger("gamecoach.output")

_MIN_MOVE = 3
"""Pixels the pointer must travel before a click counts as a drag."""


class Draggable:
    """Lets the player drag `win` around inside `bounds()`; `on_drop()` runs after each move."""

    def __init__(
        self,
        win: tkhost.ClickThroughWindow,
        bounds: Callable[[], Rect],
        on_drop: Callable[[], None],
    ) -> None:
        self.win = win
        self.dragging = False
        self._moved = False
        self._grab = (0, 0, 0, 0)  # pointer x, y and window x, y at the press
        self._bounds = bounds
        self._on_drop = on_drop
        win.set_mouse(self._press, self._motion, self._release, cursor="fleur")

    def stop(self) -> None:
        """Back to click-through. A drag still under way counts as dropped where it is."""
        try:
            self._commit()
        finally:
            self.win.set_mouse()  # whatever happens, stop taking the game's clicks

    def _press(self, x: int, y: int) -> None:
        self.dragging, self._moved = True, False
        origin = self.win.origin()
        if origin != self.win.rect[:2]:
            log.warning("a pop-up was at %s, not at %s", origin, self.win.rect[:2])
        self._grab = (x, y, *origin)

    def _motion(self, x: int, y: int) -> None:
        if not self.dragging:
            return
        start_x, start_y, left, top = self._grab
        dx, dy = x - start_x, y - start_y
        if not self._moved and max(abs(dx), abs(dy)) < _MIN_MOVE:
            return
        self._moved = True
        _, _, width, height = self.win.rect
        x, y = clamp(self._bounds(), left + dx, top + dy, width, height)
        self.win.place_now(x, y, width, height)

    def _release(self, x: int, y: int) -> None:
        self._motion(x, y)
        self._commit()

    def _commit(self) -> None:
        moved = self.dragging and self._moved
        self.dragging = self._moved = False
        if moved:
            self._on_drop()
