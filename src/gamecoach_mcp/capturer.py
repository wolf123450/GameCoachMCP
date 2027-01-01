"""Background capture thread: grabs the game window (or primary monitor) at a steady rate."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace

from . import capture
from .buffer import FrameBuffer
from .frames import Frame
from .sidekick.config import CaptureConfig

log = logging.getLogger("gamecoach.capture")

FIND_INTERVAL = 2.0
"""Seconds between searches for the window while it is missing."""
RECT_INTERVAL = 1.0
"""Seconds between re-reads of the window rectangle while it is found."""


class Capturer:
    def __init__(
        self,
        cfg: CaptureConfig,
        buffer: FrameBuffer,
        on_frame: Callable[[Frame], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.buffer = buffer
        self.on_frame = on_frame
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = "stopped"
        self._area: dict | None = None
        self._win: capture.WindowInfo | None = None
        self._next_find = 0.0
        self._next_rect = 0.0

    @property
    def status(self) -> str:
        return self._status

    @property
    def area(self) -> dict | None:
        """The rectangle of the last grab; None for the primary monitor or no window yet."""
        return self._area

    @property
    def title(self) -> str | None:
        """The captured window's title; None for the primary monitor or no window yet."""
        win = self._win
        return win.title if win is not None else None

    @property
    def waiting(self) -> bool:
        """True while nothing is captured because the window to capture is not open."""
        return bool(self.cfg.window_title) and self._win is None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._status = "starting"
        self._thread = threading.Thread(target=self._run, name="gamecoach-capture", daemon=True)
        self._thread.start()

    def stop(self, timeout: float | None = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
        self._status = "stopped"

    # --- thread ---------------------------------------------------------------------------

    def _run(self) -> None:
        period = 1.0 / max(self.cfg.fps, 0.01)
        try:
            sct = capture.new_mss()
        except Exception:
            log.exception("could not initialise screen capture")
            self._status = "error: could not initialise screen capture"
            return
        try:
            next_tick = time.monotonic()
            while not self._stop.is_set():
                try:
                    self._tick(sct)
                except Exception as e:
                    log.exception("capture failed")
                    self._status = f"error: {e}"
                next_tick += period
                now = time.monotonic()
                if next_tick < now - period:
                    # Fell far behind (slow grab, system sleep): resync instead of bursting.
                    next_tick = now
                self._stop.wait(max(0.0, next_tick - now))
        finally:
            sct.close()

    def _region(self) -> dict | None | bool:
        """The region to grab: a dict, None for the primary monitor, or False to skip."""
        title = self.cfg.window_title
        if not title:
            return None
        now = time.monotonic()
        if self._win is not None and now >= self._next_rect:
            self._next_rect = now + RECT_INTERVAL
            fresh = capture.window_info(self._win.hwnd)
            if fresh is None:
                self._win = None
                self._next_find = 0.0  # look again right away (it may have been recreated)
            else:
                self._win = fresh
        if self._win is None and now >= self._next_find:
            self._next_find = now + FIND_INTERVAL
            self._win = capture.find_window(title)
            self._next_rect = now + RECT_INTERVAL
        if self._win is None:
            self._status = f"waiting for window {title!r}"
            return False
        return self._win.region

    def _tick(self, sct) -> None:
        region = self._region()
        if region is False:
            self._area = None
            return
        frame = capture.make_frame(region, self.cfg.max_width, self.cfg.jpeg_quality, sct=sct)
        if self._win is not None:
            frame = replace(frame, hwnd=self._win.hwnd)
        name = self._win.title if self._win is not None else "primary monitor"
        if region is None:
            self._status = f"capturing primary monitor {frame.width}x{frame.height}"
        else:
            self._status = f"capturing {name!r} {region['width']}x{region['height']}"
        self._area = region
        self.buffer.append(frame)
        if self.on_frame is not None:
            self.on_frame(frame)
