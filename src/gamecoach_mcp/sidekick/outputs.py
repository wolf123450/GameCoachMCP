"""Output sink interface: where commentary lines go (voice, overlay, log)."""

from __future__ import annotations

from typing import Protocol


class Output(Protocol):
    def say(self, text: str) -> None:
        """Deliver a line. Must return quickly (never block the caller for the line's duration)."""
        ...

    def busy(self) -> bool:
        """True while a previous line is still being delivered (e.g. still being spoken)."""
        ...

    def close(self) -> None:
        ...
