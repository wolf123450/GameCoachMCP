"""One pop-up layout per game. No Tk in here.

A game is known by its window title. A game without a layout of its own uses the shared one, and
gets its own copy the first time the player changes something while that game is in use.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection
from pathlib import Path
from typing import NamedTuple

from .layout import Layout, Layouts, Prefs, load_layouts, save_layouts

FindGame = Callable[[Collection[str]], str | None]
"""Given window titles, the one whose window is in front of the others; None if none is open."""


class _State(NamedTuple):
    """Replaced, never changed in place, so readers need no lock."""

    layouts: Layouts
    game: str | None


def tidy_title(title: str) -> str:
    return " ".join(title.split())


class GameLayouts:
    def __init__(self, path: Path, find_game: FindGame | None = None) -> None:
        self.path = path
        self._find_game = find_game
        self._lock = threading.Lock()
        self._state = _State(load_layouts(path), None)

    @property
    def game(self) -> str | None:
        """The game whose layout is in use, whether or not it has one of its own yet."""
        return self._state.game

    @property
    def games(self) -> list[str]:
        """The games that have a layout of their own."""
        return sorted(self._state.layouts.games, key=str.casefold)

    @property
    def current(self) -> Layout:
        layouts, game = self._state
        return layouts.games.get(game, layouts.shared) if game else layouts.shared

    @property
    def prefs(self) -> Prefs:
        """The choices that hold for all games."""
        return self._state.layouts.prefs

    def change_prefs(self, **chosen: bool | float) -> bool:
        """Remember these choices. False if they were not saved."""
        with self._lock:
            layouts = self._state.layouts
            return self._store(layouts._replace(prefs=layouts.prefs._replace(**chosen)))

    def _known(self, title: str) -> str | None:
        wanted = tidy_title(title).casefold()
        return next((g for g in self._state.layouts.games if g.casefold() == wanted), None)

    def use(self, title: str) -> bool:
        """Switch to the game with this window title. True if that changes the layout."""
        with self._lock:
            before = self.current
            game = self._known(title) or tidy_title(title) or None
            self._state = self._state._replace(game=game)
            return self.current != before

    def detect(self) -> bool:
        """Switch to whichever known game is in front; keep the current one if none is open."""
        titles = set(self.games)
        if self.game:
            titles.add(self.game)  # else a game behind it that has a layout would win
        if self._find_game is None or not titles:
            return False
        found = self._find_game(titles)
        return self.use(found) if found else False

    def change(self, fn: Callable[[Layout], Layout]) -> bool:
        """Replace the current layout by fn(it) and remember that for the game in use (for
        everything without a layout of its own, if no game is). False if it was not saved."""
        with self._lock:
            layouts, game = self._state
            new = fn(self.current)
            if game:
                layouts = layouts._replace(games={**layouts.games, game: new})
            else:
                layouts = layouts._replace(shared=new)
            return self._store(layouts)

    def share_current(self) -> bool:
        """Make the current layout the one for games without their own. False if not saved."""
        with self._lock:
            return self._store(self._state.layouts._replace(shared=self.current))

    def forget(self, title: str) -> tuple[str, bool]:
        """Drop a game's layout, so that it uses the shared one again. Returns its name and
        whether that was saved. Raises ValueError if it has none."""
        with self._lock:
            name = self._known(title)
            if name is None:
                raise ValueError(f"{tidy_title(title)!r} has no layout of its own")
            layouts = self._state.layouts
            games = {g: v for g, v in layouts.games.items() if g != name}
            return name, self._store(layouts._replace(games=games))

    def _store(self, layouts: Layouts) -> bool:
        self._state = self._state._replace(layouts=layouts)
        return save_layouts(self.path, layouts)
