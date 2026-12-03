"""Decides *when* the sidekick should speak, using cheap local maths on frame thumbnails.

Signals (see docs/DESIGN.md, "Trigger"):
- manual request (hotkey), scene change, sustained action, heartbeat;
- guard rails: a minimum gap between fires and a rolling hourly cap.

The trigger never reads the wall clock: ``Frame.t`` is the only clock, so it is fully testable.
"""

from __future__ import annotations

from collections import deque

import numpy as np

from gamecoach_mcp.frames import Frame
from gamecoach_mcp.sidekick.config import TriggerConfig

MAX_FRAME_GAP_SECONDS = 1.0
"""Consecutive frames further apart than this (e.g. the window was minimised, capture stalled)
are not compared: the gap counts as 'no motion' and breaks any action streak."""

HOUR_SECONDS = 3600.0

SCENE_CHANGE = "scene change"
SUSTAINED_ACTION = "sustained action"
HEARTBEAT = "heartbeat"
PLAYER_ASKED = "player asked"
"""The player pressed the hotkey."""
PLAYER_SAID = "player said"
"""The player said something (push-to-talk)."""
PLAYER_REASONS = frozenset({PLAYER_ASKED, PLAYER_SAID})


def _to_array(frame: Frame) -> np.ndarray:
    thumb = frame.thumb if frame.thumb.mode == "L" else frame.thumb.convert("L")
    return np.asarray(thumb, dtype=np.float32)


class Trigger:
    """Feed every captured frame to :meth:`observe`; it returns a reason when it's time to talk."""

    def __init__(self, cfg: TriggerConfig) -> None:
        self._cfg = cfg
        self._prev: np.ndarray | None = None
        self._prev_t: float | None = None
        self._start_t: float | None = None  # first frame time: heartbeat timing starts here
        self._last_fire: float | None = None
        self._last_spoke: float | None = None
        self._streak_start: float | None = None  # start of the current above-action run
        self._fires: deque[float] = deque()  # fire times within the last hour
        self._pending: str | None = None  # manual request waiting for the next frame
        self._last_motion = 0.0
        self._motion_from = 0.0  # time of the frame the latest motion was measured against

    @property
    def last_motion(self) -> float:
        """Latest per-frame motion, 0..1 (mean absolute thumbnail difference)."""
        return self._last_motion

    def request(self, reason: str = PLAYER_ASKED) -> None:
        """Manual trigger: the next observe() returns ``reason`` (bypasses min gap and heartbeat,
        still counted against, and blocked by, the hourly cap). A pending PLAYER_SAID is never
        replaced by another kind of request."""
        if self._pending == PLAYER_SAID and reason != PLAYER_SAID:
            return
        self._pending = reason

    def spoke(self, t: float) -> None:
        """A line was actually delivered at time ``t``: resets the heartbeat clock."""
        if self._last_spoke is None or t > self._last_spoke:
            self._last_spoke = t

    def observe(self, frame: Frame) -> str | None:
        t = frame.t
        first = self._start_t is None
        motion = self._update_motion(frame)
        if first:
            return None  # nothing to compare against yet; a pending request waits a frame

        scene = motion >= self._cfg.scene_change_threshold
        action = self._update_streak(t, motion)
        heartbeat = t - self._quiet_since(t) >= self._cfg.heartbeat_seconds

        self._prune(t)
        under_cap = len(self._fires) < self._cfg.max_lines_per_hour

        if self._pending is not None:
            reason, self._pending = self._pending, None
            # A request that hits the hourly cap is dropped, not delayed: a reply minutes
            # later would not answer what the player asked about.
            return self._fire(t, reason) if under_cap else None

        if not under_cap or not self._gap_ok(t):
            return None  # an action streak (if any) is kept, so it fires once allowed
        if scene:
            return self._fire(t, SCENE_CHANGE)
        if action:
            return self._fire(t, SUSTAINED_ACTION)
        if heartbeat:
            return self._fire(t, HEARTBEAT)
        return None

    # -- internals -------------------------------------------------------------------------

    def _update_motion(self, frame: Frame) -> float:
        cur = _to_array(frame)
        prev, prev_t = self._prev, self._prev_t
        self._prev, self._prev_t = cur, frame.t
        if self._start_t is None:
            self._start_t = frame.t
        dt = None if prev_t is None else frame.t - prev_t
        if (
            prev is None
            or prev_t is None
            or dt is None
            or dt <= 0
            or dt > MAX_FRAME_GAP_SECONDS
            or prev.shape != cur.shape
        ):
            self._last_motion = 0.0
            self._streak_start = None  # a gap is not motion, and breaks a streak
            return 0.0
        self._motion_from = prev_t
        self._last_motion = float(np.mean(np.abs(cur - prev)) / 255.0)
        return self._last_motion

    def _update_streak(self, t: float, motion: float) -> bool:
        if motion < self._cfg.action_threshold:
            self._streak_start = None
            return False
        if self._streak_start is None:
            # The motion was measured over (previous frame, t], so the run started back there.
            self._streak_start = self._motion_from
        return t - self._streak_start >= self._cfg.action_seconds

    def _quiet_since(self, t: float) -> float:
        marks = [m for m in (self._start_t, self._last_fire, self._last_spoke) if m is not None]
        return max(marks) if marks else t

    def _gap_ok(self, t: float) -> bool:
        return self._last_fire is None or t - self._last_fire >= self._cfg.min_gap_seconds

    def _prune(self, t: float) -> None:
        while self._fires and t - self._fires[0] >= HOUR_SECONDS:
            self._fires.popleft()

    def _fire(self, t: float, reason: str) -> str:
        self._fires.append(t)
        self._last_fire = t
        self._streak_start = None
        return reason
