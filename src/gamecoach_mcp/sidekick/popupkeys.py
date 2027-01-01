"""Keys with which the player opens the chat or clears the drawing without asking the coach.

They are polled, so the game receives them too. They only act while the game is in front, so that
the same keys keep their meaning in other programs. No Tk in here.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Collection, Mapping

from .gamelayouts import tidy_title
from .hotkey import _key_down, vk_code

log = logging.getLogger("gamecoach.output")

POLL_SECONDS = 0.03


def game_in_front(title: str | None, games: Collection[str]) -> bool:
    """Is the window `title` one of the known games? While none is known, any window will do."""
    if not games:
        return True
    wanted = tidy_title(title or "").casefold()
    return any(tidy_title(game).casefold() == wanted for game in games)


class PopupKeys:
    """Runs `actions[key]` once per press of that key while `active()` is true."""

    def __init__(
        self,
        actions: Mapping[str, Callable[[], object]],
        active: Callable[[], bool],
        is_down: Callable[[int], bool] = _key_down,
    ) -> None:
        self._actions = {vk_code(key): action for key, action in actions.items() if key.strip()}
        self._active = active
        self._is_down = is_down
        self._held = set(self._actions)  # a key already down at the start is not a press
        self._stop = threading.Event()

    def start(self) -> None:
        if self._actions:
            threading.Thread(target=self._run, name="gamecoach-keys", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(POLL_SECONDS):
            self.poll()

    def poll(self) -> None:
        """One look at the keys. Never raises: a failed action is only logged."""
        for vk, action in self._actions.items():
            try:
                down = self._is_down(vk)
                pressed = down and vk not in self._held
                (self._held.add if down else self._held.discard)(vk)
                if pressed and self._active():
                    action()
            except Exception:
                log.warning("a pop-up key failed", exc_info=True)
