"""What the coach and the player said during this server run. No Tk in here.

The messages are kept in memory only, never written to disk, and only the newest MAX_MESSAGES.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections import deque
from typing import NamedTuple

MAX_MESSAGES = 200
MAX_CHARS = 2000
"""The longest message that is kept (and shown)."""
ELLIPSIS = "\u2026"
COACH, PLAYER = "coach", "player"


class Message(NamedTuple):
    number: int
    """Counts up for as long as the server runs, so a message can be found again."""
    at: str
    """Local time, HH:MM."""
    speaker: str
    text: str


def tidy(text: str) -> str:
    """One line of single spaces."""
    return " ".join(text.split())


class ChatLog:
    """Safe from any thread."""

    def __init__(self, limit: int = MAX_MESSAGES) -> None:
        self._messages: deque[Message] = deque(maxlen=limit)
        self._numbers = itertools.count(1)
        self._lock = threading.Lock()

    def add(self, coach: str, player: str = "") -> None:
        """Keep what the player said (first) and the coach's reply; empty ones are skipped."""
        at = time.strftime("%H:%M")
        with self._lock:
            for speaker, text in ((PLAYER, tidy(player)), (COACH, tidy(coach))):
                if not text:
                    continue
                if len(text) > MAX_CHARS:
                    text = text[: MAX_CHARS - 1].rstrip() + ELLIPSIS
                self._messages.append(Message(next(self._numbers), at, speaker, text))

    def messages(self) -> list[Message]:
        """A copy, oldest first."""
        with self._lock:
            return list(self._messages)

    def latest_coach(self) -> str:
        with self._lock:
            return next((m.text for m in reversed(self._messages) if m.speaker == COACH), "")
