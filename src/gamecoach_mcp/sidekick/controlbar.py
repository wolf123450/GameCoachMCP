"""The bar that is on screen from the coach's first action until the server closes: what the coach
is doing, and a button for the chat. UI thread only.

It is the "badge" pop-up: same place, size and drag mode. The bar is click-through; the button is a
small window of its own on its left end. While the known game's window is closed or minimized both
are hidden, unless something is being captured, which the player must always be able to see.
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable
from typing import Any, NamedTuple

from . import chatbox, notices, theme

log = logging.getLogger("gamecoach.output")

FLASH_MS = 400
"""The bar starts out white for this long, also when watching starts, so the player notices."""
NOTE_MS = 3000
"""How long a passing state ("took a screenshot") stays."""
_LOOK_AGAIN_TICKS = 4
"""While the game's window is gone, every so many ticks look for another known game."""


class Watch(NamedTuple):
    """Live watching, as callables that are asked again and again."""

    area: Callable[[], dict | None]
    """What is captured; None = the primary monitor, or nothing yet."""
    title: Callable[[], str | None]
    waiting: Callable[[], bool]
    """True while nothing is captured because the game's window is not open."""


class ControlBar:
    """`ui` is the Indicator that owns the windows, places and drag mode."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.forget()

    def forget(self) -> None:
        """Reset the window state (the windows are gone)."""
        self.on = False  # wanted on screen; it can still be hidden while the game is away
        self.visible = False
        self.size = (0, 0)
        self.job: Any = None
        self._note: str | None = None
        self._note_job: Any = None
        self._ticks = 0
        self._away = False  # the game's window is closed or minimized
        self._off_game = False  # a monitor was captured while it was: stay on that monitor
        self._guard = 0.0  # when the button last appeared or was clicked
        self._failed = False
        self._look: tuple = ()

    # --- what it says ------------------------------------------------------------------------

    @property
    def capturing(self) -> bool:
        """Asked of the source each time, so that it can never say "not watching" in error."""
        watch = self.ui.watch
        return watch is not None and not self._ask(watch.waiting, False)

    @property
    def state(self) -> str:
        """A key of notices.BAR_TEXTS."""
        capturing = self.capturing
        if "badge" in self.ui.drags:
            return "moving, watching" if capturing else "moving"
        if self._note is not None:
            return self._note
        if self.ui.drawing_up:
            return "drawing"
        if capturing:
            return "watching"
        return "idle" if self.ui.watch is None else "waiting"

    def _ask(self, question: Callable[..., Any], default: Any, *args: Any) -> Any:
        try:
            return question(*args)
        except Exception:
            log.debug("could not ask about the game's window", exc_info=True)
            return default

    def note(self, root: Any, state: str) -> None:
        """Say this for a moment."""
        badge = self.ui.windows.get("badge")
        if not self.on or badge is None:
            return
        self._drop_note()
        self._note = state

        def over() -> None:
            self._note = self._note_job = None
            self.refresh()

        self._note_job = badge.after(self.ui.note_ms, over)
        self.refresh()

    def _drop_note(self) -> None:
        if self._note_job is not None:
            self.ui.windows["badge"].after_cancel(self._note_job)
        self._note = self._note_job = None

    def captured(self, root: Any, area: dict | None, of_game: bool) -> None:
        """A screenshot was taken: of the game's window, or else of a monitor."""
        if of_game:
            self._off_game = False
        elif area is not None:
            game = self._game_area()
            self._off_game = game is None and self.ui.game is not None
            self.ui.game_at(game or area)
        self.note(root, "screenshot")
        self.update(root)

    def drawing_changed(self) -> None:
        if self._note == "checked" and self.ui.drawing_up:
            self._drop_note()
        self.refresh()

    def refresh(self, root: Any = None) -> None:
        """Bring the words and colours up to date."""
        badge = self.ui.windows.get("badge")
        if badge is None:
            return
        look = (self.state, "badge" in self.ui.drags, self.capturing)
        if look != self._look:
            self._look = look
            notices.dress_badge(badge, *look)
        button = self.ui.windows.get("bar")
        if button is not None:
            is_open = self.ui.history_open if self.ui.cfg.text else self.ui.settings.open
            button.widgets["label"].configure(bg=theme.PLAYER_BG if is_open else theme.BUTTON_BG)

    # --- being there -------------------------------------------------------------------------

    def start(self, root: Any, flash: bool = False) -> None:
        """Put it up, if it is not yet; from now on it follows the game."""
        if self.on and not flash:
            return
        first = not self.on
        try:
            badge, _ = self._build()
            self.on = True
            self.update(root)
            notices.tint_badge(badge, notices.FLASH_BG, notices.FLASH_FG)
            badge.after(FLASH_MS, lambda: notices.tint_badge(badge, theme.BG, theme.FG))
        except Exception:
            self._abort()
            self.on = not first  # if it never got up, the next use tries again
            raise
        if self.job is None:
            self.job = badge.after(self.ui.follow_ms, lambda: self.follow(root))

    def _build(self) -> tuple[Any, Any]:
        """The bar's and its button's window, built on first use."""
        mark = notices.CHAT_MARK if self.ui.cfg.text else notices.GEAR_MARK
        build = functools.partial(notices.build_button, mark, theme.BUTTON_BG)
        return self.ui.window("badge"), self.ui.window("bar", build)

    def follow(self, root: Any) -> None:
        self.job = None
        badge = self.ui.windows.get("badge")
        if badge is None or badge.top is None or not self.on:
            return
        try:
            self._ticks += 1
            watch = self.ui.watch
            opened = watch is not None and self._ask(watch.title, None)
            if opened or (self._away and self._ticks % _LOOK_AGAIN_TICKS == 0):
                self.ui.sync_game()
            self.update(root)
            if self.capturing:
                dim = (self._ticks // 2) % 2
                notices.light_dot(badge, notices.DOT_DIM if dim else notices.DOT)
            self.ui.restack()
            self._failed = False
        except Exception:
            self._abort()
            if not self._failed:  # once, not twice a second
                log.warning("could not update the bar", exc_info=True)
            self._failed = True
        finally:
            self.job = badge.after(self.ui.follow_ms, lambda: self.follow(root))

    def update(self, root: Any) -> None:
        """Show or hide it, in the right place and with the right words."""
        if not self.on and "badge" not in self.ui.drags:
            self.hide()
            return
        badge, button = self._build()
        here = self._here()
        self.refresh()
        if not here:
            self.hide()
            return
        self.ui.place_popup(root, "badge")
        if not self.visible:
            self.visible = True
            self._guard = time.monotonic()
            badge.appear(theme.BAR_ALPHA)
            button.appear(theme.BUTTON_ALPHA)
            self.ui.restack()
        self._arm(root, button)

    def _here(self) -> bool:
        """May it be seen now? Also notes where the game's window is."""
        if "badge" in self.ui.drags or self.capturing:
            self._away = False
            return True
        if self.ui.game is None or self.ui.window_area is None:
            return True
        area = self._game_area()
        self._away = area is None
        if area is None:
            return self._off_game
        self._off_game = False
        self.ui.game_at(area)
        return True

    def _game_area(self) -> dict | None:
        """Where the known game's window is; None if it is closed or minimized."""
        if self.ui.game is None or self.ui.window_area is None:
            return None
        return self._ask(self.ui.window_area, None, self.ui.game)

    def place_button(self) -> None:
        """The bar moved or changed size."""
        badge, button = self.ui.windows["badge"], self.ui.windows.get("bar")
        if button is not None:
            inset, side = badge.widgets["button"]
            notices.place_button(button, badge.rect[0] + inset, badge.rect[1] + inset, side)

    def hide(self) -> None:
        self.visible = False
        button, badge = (self.ui.windows.get(name) for name in ("bar", "badge"))
        try:
            if button is not None and button.interactive:
                button.set_mouse()  # an invisible window must not take clicks
        finally:
            for win in (button, badge):
                if win is not None:
                    win.hide()

    def _abort(self) -> None:
        """Something failed half way: hide it rather than leave it taking clicks."""
        try:
            self.hide()
        except Exception:
            log.warning("could not clean up the bar", exc_info=True)

    # --- the button --------------------------------------------------------------------------

    def _arm(self, root: Any, button: Any) -> None:
        """Take clicks, except in drag mode, where they belong to the bar under the button."""
        wanted = "badge" not in self.ui.drags
        if wanted and not button.interactive:
            button.set_mouse(release=lambda x, y: self._clicked(root), cursor="hand2")
        elif not wanted and button.interactive:
            button.set_mouse()

    def _clicked(self, root: Any) -> None:
        now = time.monotonic()
        if now - self._guard < chatbox.CLICK_GUARD_SECONDS:  # the rest of a double-click
            return
        self._guard = now
        if self.ui.cfg.text:
            self.ui.toggle_chat()
        else:  # there is no text box: the settings are what is left to open
            self.ui.settings.toggle(root)
