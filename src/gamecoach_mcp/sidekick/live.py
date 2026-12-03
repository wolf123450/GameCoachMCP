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
from .hotkey import watch_hotkey
from .outputs import MultiOutput, build_outputs
from .trigger import Trigger

log = logging.getLogger("gamecoach.live")

PLAYER_ASKED = "player asked"


@dataclass
class Moment:
    reason: str
    t: float
    frames: list[Frame]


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
        self.stats = {"moments": 0, "spoken": 0, "dropped_late": 0, "discarded_old": 0}

    @property
    def running(self) -> bool:
        return self.capturer is not None

    @property
    def status(self) -> str:
        return self.capturer.status if self.capturer else "not watching"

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
        # stdout is the MCP protocol channel: the console log must go to stderr.
        self.outputs = build_outputs(self.cfg.output, log_stream=sys.stderr)
        self.capturer = Capturer(
            self.cfg.capture, self.buffer, lambda f: loop.call_soon_threadsafe(self._put, f)
        )
        self.capturer.start()
        self._tasks = [asyncio.create_task(self._consume())]
        if self.cfg.trigger.hotkey:
            self._tasks.append(
                asyncio.create_task(
                    watch_hotkey(self.cfg.trigger.hotkey, lambda: self.trigger.request(PLAYER_ASKED))
                )
            )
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
            if reason is None or (self.outputs and self.outputs.busy()):
                continue
            # Keep only the newest moment, but never let a heartbeat replace a hotkey ask.
            if self._pending and self._pending[0] == PLAYER_ASKED and reason != PLAYER_ASKED:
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
            if reason != PLAYER_ASKED and age > self.cfg.mcp.max_moment_age_seconds:
                self.stats["discarded_old"] += 1
                continue
            window = self.cfg.model.frame_window_seconds
            frames = [f for f in self.buffer.window(window + age + 1.0) if f.t <= t]
            picked = pick_frames(frames, self.cfg.model.frames_per_comment, window)
            if not picked:
                continue
            self._last_moment_t = t
            self.stats["moments"] += 1
            return Moment(reason, t, picked)

    def recent(self, seconds: float, count: int) -> list[Frame]:
        return pick_frames(self.buffer.window(seconds), count, seconds)

    def say(self, text: str) -> str:
        if not self.running or self.outputs is None:
            raise RuntimeError("not watching; call start_watching first")
        persona = self.cfg.persona
        line = clean_line(text, persona.max_words, persona.name)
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
        self.trigger.spoke(now)
        self._last_moment_t = None
        self.stats["spoken"] += 1
        return f"Spoken: {line}"

    async def stop(self) -> dict:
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
        return dict(self.stats)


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
3. Speed matters more than polish: decide quickly, keep thinking short, and don't write \
commentary or summaries in the chat. Your words reach the player only through say, and a line \
that arrives too long after its moment is dropped.
4. Keep looping until I tell you to stop; then call stop_watching."""
