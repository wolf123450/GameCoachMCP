"""Thread-safe ring buffer of recent Frames, shared by the capturer, sidekick and MCP server."""

from __future__ import annotations

import threading
from collections import deque

from .frames import Frame


class FrameBuffer:
    """Keeps the frames from the last `seconds` (measured against the newest frame's time)."""

    def __init__(self, seconds: float) -> None:
        self.seconds = float(seconds)
        self._frames: deque[Frame] = deque()
        self._lock = threading.Lock()

    def append(self, frame: Frame) -> None:
        with self._lock:
            self._frames.append(frame)
            cutoff = frame.t - self.seconds
            while self._frames and self._frames[0].t < cutoff:
                self._frames.popleft()

    def latest(self) -> Frame | None:
        with self._lock:
            return self._frames[-1] if self._frames else None

    def window(self, seconds: float) -> list[Frame]:
        """Frames from the last `seconds` before the newest frame, oldest first."""
        with self._lock:
            if not self._frames:
                return []
            cutoff = self._frames[-1].t - seconds
            out = []
            for f in reversed(self._frames):
                if f.t < cutoff:
                    break
                out.append(f)
        out.reverse()
        return out

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._frames)
