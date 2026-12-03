"""Highlights kept for the after-game summary.

The frame buffer only remembers the last minute, so the moments worth recapping are copied
here as they happen: one frame per delivered moment (with the line spoken about it), plus
frames the brain marked as worth keeping (scoreboards, victory or defeat screens) and the last
frame of the session. Everything lives in memory, capped by count and by bytes.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .config import PersonaConfig, SummaryConfig
from .trigger import PLAYER_ASKED

SESSION_END = "session end"


@dataclass
class Highlight:
    t: float
    """Capture time of the frame, from time.monotonic()."""
    jpeg: bytes
    reason: str
    """Why it was kept: a trigger reason, "player said", "marked" or "session end"."""
    line: str | None = None
    """What the sidekick said about it, if anything."""
    said: str | None = None
    """What the player said (push-to-talk), if this was their question."""
    note: str | None = None
    """A note from the brain (e.g. "final scoreboard"); noted highlights are kept first."""

    @property
    def tier(self) -> int:
        """Lower is more worth keeping."""
        if self.note or self.reason == SESSION_END:
            return 0
        if self.line or self.said:
            return 1
        if self.reason in (PLAYER_ASKED, "scene change", "sustained action"):
            return 2
        return 3


class HighlightReel:
    def __init__(self, cfg: SummaryConfig | None = None) -> None:
        cfg = cfg or SummaryConfig()
        self.max_count = max(1, cfg.max_highlights)
        self.max_bytes = max(1, int(cfg.max_highlight_mb * 1024 * 1024))
        self._items: list[Highlight] = []
        self._bytes = 0
        self._lock = threading.Lock()
        self.started_at: float | None = None
        """time.monotonic() when the session started (for mm:ss labels)."""
        self.started_wall: float | None = None
        """time.time() when the session started (for file names and headings)."""

    def reset(self) -> None:
        with self._lock:
            self._items = []
            self._bytes = 0
            self.started_at = time.monotonic()
            self.started_wall = time.time()

    def add(self, highlight: Highlight) -> Highlight:
        with self._lock:
            if self.started_at is None:
                self.started_at = highlight.t
                self.started_wall = time.time()
            self._items.append(highlight)
            self._bytes += len(highlight.jpeg)
            self._evict()
        return highlight

    def _evict(self) -> None:
        # Drop the least valuable, oldest highlight until both caps hold (keep at least one).
        while len(self._items) > 1 and (
            len(self._items) > self.max_count or self._bytes > self.max_bytes
        ):
            worst = max(range(len(self._items)), key=lambda i: (self._items[i].tier, -i))
            self._bytes -= len(self._items.pop(worst).jpeg)

    def mark(self, t: float, jpeg: bytes, note: str) -> Highlight:
        """Add a note to the highlight already holding this frame, or keep the frame anew."""
        with self._lock:
            for h in self._items:
                if h.t == t and h.jpeg is jpeg:
                    h.note = f"{h.note}; {note}" if h.note else note
                    return h
        return self.add(Highlight(t, jpeg, "marked", note=note))

    def items(self) -> list[Highlight]:
        with self._lock:
            return list(self._items)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    @property
    def nbytes(self) -> int:
        with self._lock:
            return self._bytes

    def select(self, n: int, after: float | None = None) -> list[Highlight]:
        """Up to ``n`` highlights (newer than ``after``, if given), oldest first: noted ones
        first, then the ones with a line or a question, then the rest; spread evenly over time
        within a tier that doesn't fit."""
        items = [h for h in self.items() if after is None or h.t > after]
        if n <= 0 or not items:
            return []
        chosen: list[Highlight] = []
        for tier in range(4):
            room = n - len(chosen)
            if room <= 0:
                break
            chosen.extend(_spread([h for h in items if h.tier == tier], room))
        return sorted(chosen, key=lambda h: h.t)

    def label(self, h: Highlight) -> str:
        """One line describing a highlight, e.g. '[03:12] scene change; you said: "Nice."'."""
        start = self.started_at if self.started_at is not None else h.t
        secs = max(0, round(h.t - start))
        parts = [f"[{secs // 60:02d}:{secs % 60:02d}] {h.reason}"]
        if h.note:
            parts.append(f"note: {h.note}")
        if h.said:
            parts.append(f'player said: "{h.said}"')
        if h.line:
            parts.append(f'you said: "{h.line}"')
        return "; ".join(parts)


def _spread(items: Sequence[Highlight], n: int) -> list[Highlight]:
    """n items spread evenly over the list, always keeping the newest."""
    if len(items) <= n:
        return list(items)
    if n == 1:
        return [items[-1]]
    step = (len(items) - 1) / (n - 1)
    return [items[round(k * step)] for k in range(n)]


def summary_guide(persona: PersonaConfig) -> str:
    """What a recap should contain; shared by the MCP tool and the standalone program."""
    game = persona.game.strip() or "the game (work out which from the frames)"
    return f"""Write an after-game recap for the player of {game}, from these highlight \
frames (oldest first; each is labelled with the time into the session, why it was kept, and \
anything said). Read the scoreboard and victory or defeat screens carefully and quote real \
numbers; never invent stats you can't read. Use markdown with these sections:
## Result: win or loss, score, map and mode, hero or character played, if visible.
## Stats: final scoreboard numbers (eliminations, deaths, damage, healing, accuracy...).
## Key moments: a short timeline of multi-kills, deaths (and what killed them), ultimates or \
big plays, rounds won and lost.
## Lessons learned: two or three honest observations about what worked and what didn't.
## Work on next time: two or three concrete, specific things to practise.
Speak to the player as "you". Keep it tight: under 300 words."""


def summary_path(cfg: SummaryConfig, persona: PersonaConfig, started_wall: float | None) -> Path:
    """Where to save a recap: <folder>/<date>-<time>[-<game>].md."""
    from ..env import REPO_ROOT

    folder = Path(cfg.folder)
    if not folder.is_absolute():
        folder = REPO_ROOT / folder
    stamp = time.strftime("%Y-%m-%d-%H%M", time.localtime(started_wall or time.time()))
    game = re.sub(r"[^a-z0-9]+", "-", persona.game.lower()).strip("-")
    return folder / (f"{stamp}-{game}.md" if game else f"{stamp}.md")
