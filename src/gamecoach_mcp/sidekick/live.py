"""The sidekick driven by an MCP client (e.g. Claude Code on a Claude subscription).

The server does the watching and talking: capture, the speak-when trigger and the voice/overlay.
The client's model is the brain: it calls wait_for_moment(), looks at the frames, and calls say().
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import time
from dataclasses import dataclass

from ..buffer import FrameBuffer
from ..capturer import Capturer
from ..frames import Frame
from .commentator import build_system_prompt, clean_line, pick_frames
from .config import SidekickConfig
from .highlights import SESSION_END, Highlight, HighlightReel
from .hotkey import watch_hotkey
from .outputs import MultiOutput, build_outputs
from .trigger import PLAYER_ASKED, PLAYER_REASONS, PLAYER_SAID, Trigger

log = logging.getLogger("gamecoach.live")

ECHO_WINDOW_SECONDS = 15.0
"""A take recorded over the sidekick's own voice is checked against lines this recent."""


def is_echo(heard: str, spoken: list[str]) -> bool:
    """True if every word heard appears in one recently spoken line (the mic picked up the
    speakers rather than the player)."""
    words = _words(heard)
    return bool(words) and any(words <= _words(line) for line in spoken)


def _words(text: str) -> set[str]:
    import re

    return set(re.findall(r"[a-z0-9']+", text.lower()))


SUMMARY = "summary"
"""_last_reason after game_summary: the next line is the recap's headline."""

ASK_COALESCE_SECONDS = 6.0
"""Hotkey presses while an earlier ask is still waiting for its answer are merged into it."""


@dataclass
class Moment:
    reason: str
    t: float
    frames: list[Frame]
    said: str | None = None
    """What the player said (push-to-talk), for PLAYER_SAID moments."""


class LiveSession:
    def __init__(self, cfg: SidekickConfig) -> None:
        self.cfg = cfg
        self.buffer = FrameBuffer(cfg.capture.buffer_seconds)
        self.trigger = Trigger(cfg.trigger)
        self.outputs: MultiOutput | None = None
        self.capturer: Capturer | None = None
        self._frames: asyncio.Queue[Frame] | None = None
        self._pending: tuple[str, float] | None = None
        self._event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task] = []
        self._last_moment_t: float | None = None
        self._last_reason: str | None = None
        self._ask_open_since: float | None = None  # an ask is pending or awaiting its answer
        self._said: str | None = None
        self._spoken: list[tuple[float, str]] = []
        self._press_overlapped = False
        self.voice_input = None  # VoiceInput, when enabled
        self.highlights = HighlightReel(cfg.summary)
        self._last_highlight: Highlight | None = None
        self._last_frames: list[Frame] = []
        self._summarized_until: float | None = None
        self.stats = {
            "moments": 0, "spoken": 0, "dropped_late": 0, "discarded_old": 0,
            "heard": 0, "asks_merged": 0, "echo_dropped": 0,
        }

    @property
    def running(self) -> bool:
        return self.capturer is not None

    @property
    def status(self) -> str:
        if not self.capturer:
            return "not watching"
        if self.voice_input is not None:
            return f"{self.capturer.status}; {self.voice_input.status}"
        return self.capturer.status

    def capture_area(self) -> dict | None:
        """The rectangle being captured; None for the primary monitor or when unknown."""
        capturer = self.capturer
        return capturer.area if capturer is not None else None

    def capture_title(self) -> str | None:
        """The title of the window being captured; None for the primary monitor or when unknown."""
        capturer = self.capturer
        return capturer.title if capturer is not None else None

    def capture_waiting(self) -> bool:
        """True while nothing is captured because the game's window is not open."""
        capturer = self.capturer
        return capturer is not None and capturer.waiting

    def _on_hotkey(self) -> None:
        now = time.monotonic()
        if self._ask_open_since is not None and now - self._ask_open_since < ASK_COALESCE_SECONDS:
            self.stats["asks_merged"] += 1
            return
        self._ask_open_since = now
        self.trigger.request(PLAYER_ASKED)

    def _on_talk_start(self) -> None:
        """Push-to-talk went down: stop talking over the player."""
        self._press_overlapped = bool(self.outputs and self.outputs.busy())
        if self.outputs:
            self.outputs.interrupt()

    def _on_heard(self, text: str) -> None:
        if self._press_overlapped:
            now = time.monotonic()
            recent = [line for t, line in self._spoken if now - t < ECHO_WINDOW_SECONDS]
            if is_echo(text, recent):
                self.stats["echo_dropped"] += 1
                log.info("ignored %r: it was the sidekick's own voice", text)
                return
        self.stats["heard"] += 1
        self._said = text
        self._ask_open_since = time.monotonic()
        self.trigger.request(PLAYER_SAID)

    async def start(self, window_title: str | None) -> str:
        if self.running:
            await self.stop()
        loop = asyncio.get_running_loop()
        self.cfg.capture.window_title = window_title or None
        self.buffer = FrameBuffer(self.cfg.capture.buffer_seconds)
        self.trigger = Trigger(self.cfg.trigger)
        self._frames = asyncio.Queue(maxsize=8)
        self._event = asyncio.Event()
        self._pending = None
        self._ask_open_since = None
        self._said = None
        self.highlights = HighlightReel(self.cfg.summary)
        self.highlights.reset()
        self._last_highlight = None
        self._last_frames = []
        self._summarized_until = None
        # stdout is the MCP protocol channel: the console log must go to stderr.
        self.outputs = build_outputs(self.cfg.output, log_stream=sys.stderr)
        self.capturer = Capturer(
            self.cfg.capture, self.buffer, lambda f: loop.call_soon_threadsafe(self._put, f)
        )
        self.capturer.start()
        self._tasks = [asyncio.create_task(self._consume())]
        if self.cfg.trigger.hotkey:
            self._tasks.append(
                asyncio.create_task(watch_hotkey(self.cfg.trigger.hotkey, self._on_hotkey))
            )
        if self.cfg.voice_input.enabled:
            from .voice_input import VoiceInput

            self.voice_input = VoiceInput(
                self.cfg.voice_input,
                self._on_heard,
                on_start=self._on_talk_start,
                on_tap=self._on_hotkey,
            )
            self._tasks.append(asyncio.create_task(self.voice_input.run()))
        await asyncio.sleep(0.5)  # let the first frames arrive so status is meaningful
        return self.status

    def _put(self, frame: Frame) -> None:
        assert self._frames is not None
        if self._frames.full():
            self._frames.get_nowait()
        self._frames.put_nowait(frame)

    async def _consume(self) -> None:
        assert self._frames is not None and self._event is not None
        while True:
            frame = await self._frames.get()
            reason = self.trigger.observe(frame)
            if reason is None:
                continue
            player = reason in PLAYER_REASONS
            # Automatic triggers wait for the voice to finish; the player never does.
            if not player and self.outputs and self.outputs.busy():
                continue
            # Keep only the newest moment, but never let an automatic one replace a player's,
            # nor a hotkey ask replace something the player said.
            if self._pending:
                held = self._pending[0]
                if held == PLAYER_SAID and reason != PLAYER_SAID:
                    continue
                if held in PLAYER_REASONS and not player:
                    continue
            self._pending = (reason, frame.t)
            self._event.set()

    async def wait_for_moment(self, timeout: float | None = None) -> Moment | None:
        if not self.running or self._event is None:
            raise RuntimeError("not watching; call start_watching first")
        deadline = time.monotonic() + (timeout or self.cfg.mcp.wait_timeout_seconds)
        while True:
            remaining = deadline - time.monotonic()
            if self._pending is None:
                if remaining <= 0:
                    return None
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._event.wait(), remaining)
                if self._pending is None:
                    return None
            reason, t = self._pending
            self._pending = None
            self._event.clear()
            age = time.monotonic() - t
            if reason not in PLAYER_REASONS and age > self.cfg.mcp.max_moment_age_seconds:
                self.stats["discarded_old"] += 1
                continue
            window = self.cfg.model.frame_window_seconds
            frames = [f for f in self.buffer.window(window + age + 1.0) if f.t <= t]
            picked = pick_frames(frames, self.cfg.model.frames_per_comment, window)
            if not picked:
                continue
            self._last_moment_t = t
            self._last_reason = reason
            said = None
            if reason == PLAYER_SAID:
                said, self._said = self._said, None
            self.stats["moments"] += 1
            self._last_frames = picked
            self._last_highlight = self.highlights.add(
                Highlight(picked[-1].t, picked[-1].jpeg, reason, said=said)
            )
            return Moment(reason, t, picked, said)

    def recent(self, seconds: float, count: int) -> list[Frame]:
        return pick_frames(self.buffer.window(seconds), count, seconds)

    def say(self, text: str) -> str:
        if not self.running or self.outputs is None:
            raise RuntimeError("not watching; call start_watching first")
        persona = self.cfg.persona
        words = persona.max_words
        if self._last_reason in (PLAYER_SAID, SUMMARY):
            words = max(words, self.cfg.voice_input.answer_max_words)
        line = clean_line(text, words, persona.name)
        if line is None:
            return "Nothing spoken (empty line or SKIP)."
        now = time.monotonic()
        if self._last_moment_t is not None:
            age = now - self._last_moment_t
            if age > self.cfg.mcp.say_stale_seconds:
                self.stats["dropped_late"] += 1
                self._last_moment_t = None
                return (
                    f"Dropped: {age:.0f}s after the moment, too late to be relevant. "
                    "Respond faster: fewer words of thought, then call say."
                )
        self.outputs.say(line)
        if self._last_highlight is not None:
            self._last_highlight.line = line
            self._last_highlight = None
        self._spoken = [(t, s) for t, s in self._spoken if now - t < ECHO_WINDOW_SECONDS]
        self._spoken.append((now, line))
        self.trigger.spoke(now)
        self._last_moment_t = None
        self._last_reason = None
        self._ask_open_since = None
        self.stats["spoken"] += 1
        return f"Spoken: {line}"

    def keep_highlight(self, note: str, frame: int = -1) -> str:
        """Pin one frame of the last moment (default: its newest) with a note, so the summary
        keeps it: scoreboards, victory or defeat screens, a big play."""
        if not self._last_frames:
            return "Nothing to keep yet: no moment has been delivered."
        try:
            f = self._last_frames[frame]
        except IndexError:
            return f"No frame {frame}: the last moment had {len(self._last_frames)}."
        note = " ".join(note.split()) or "marked"
        self.highlights.mark(f.t, f.jpeg, note)
        return f"Kept ({len(self.highlights)} highlights): {note}"

    def summary(self, max_frames: int, whole_session: bool = False) -> list[Highlight]:
        """Highlights for a recap, oldest first: those since the previous summary, or all of
        them. The next say() is the recap's spoken line, so it is never dropped as late."""
        after = None if whole_session else self._summarized_until
        chosen = self.highlights.select(max_frames, after=after)
        if after is not None and all(h.reason == SESSION_END for h in chosen):
            chosen = []  # only the closing frame is new: that match was already recapped
        if chosen:
            self._summarized_until = max(h.t for h in self.highlights.items())
        self._last_moment_t = None
        self._last_highlight = None
        self._last_reason = SUMMARY
        return chosen

    async def stop(self) -> dict:
        last = self.buffer.latest() if self.capturer else None
        if last is not None:
            self.highlights.add(Highlight(last.t, last.jpeg, SESSION_END))
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks = []
        if self.capturer:
            await asyncio.to_thread(self.capturer.stop)
            self.capturer = None
        if self.outputs:
            await asyncio.to_thread(self.outputs.close)
            self.outputs = None
        self.voice_input = None
        return {**self.stats, "highlights": len(self.highlights)}


def sidekick_instructions(cfg: SidekickConfig, window_title: str = "") -> str:
    """The prompt an MCP client runs to become the sidekick."""
    persona = build_system_prompt(cfg.persona, cfg.model.frame_window_seconds)
    target = f'window_title="{window_title}"' if window_title else "no window_title (whole screen)"
    return f"""{persona}

How this session works (you are running inside an MCP client, using the gamecoach tools):
1. Call start_watching once with {target}. If it reports it is waiting for the window, tell me in \
one short sentence and keep going: it starts capturing when the window appears.
2. Then loop without stopping: call wait_for_moment. When it returns frames, look at them and \
either call say with your one line, or call nothing if it's a SKIP. Then call wait_for_moment \
again straight away. If it reports nothing happened, just call it again.
3. When the player talks to you (wait_for_moment says "The player said: ..."), answer what \
they asked, using the frames for context. Those replies may be a bit longer than commentary.
4. When the frames show a scoreboard, a victory or defeat screen, a round result, or a play \
worth remembering (a multi-kill, an ultimate, a death that teaches something), also call \
keep_highlight with a short note of what it shows (read the numbers off a scoreboard), so it \
makes the after-game summary. The frame index defaults to the newest; pass another if the \
screen is in an earlier frame.
5. When a match ends (a victory or defeat screen) or the player asks for a summary or recap, \
call game_summary and write the recap it asks for in the chat, save it as markdown at the path \
it gives, and call say with one short line: the headline and the top thing to work on. Then go \
back to the loop.
6. Speed matters more than polish: decide quickly, keep thinking short, and don't write \
commentary in the chat (the after-game recap is the one exception). Your words reach the \
player only through say, and a line that arrives too long after its moment is dropped.
7. Keep looping until I tell you to stop; then call stop_watching and game_summary, and write \
the recap as in step 5 unless you already did for the last match."""
