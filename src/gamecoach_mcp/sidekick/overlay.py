"""On-screen caption overlay: a click-through, always-on-top caption box over the game.

The window lives on the shared UI thread (see tkhost.py). ``say`` only queues work for it.

Works over windowed and borderless-windowed games. Exclusive-fullscreen games generally draw
over every other window, so the overlay will usually not be visible there.
"""

from __future__ import annotations

import logging
import tkinter as tk
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from . import tkhost

log = logging.getLogger("gamecoach.output")

_ALPHA = 0.85
_BG = "#111418"
_FG = "#F4F4F4"
_FONT = ("Segoe UI", 22, "bold")
_PAD_X, _PAD_Y = 28, 14
_MAX_WIDTH_FRACTION = 0.6
_BOTTOM_MARGIN_FRACTION = 0.12
_TIMEOUT = 5.0


class Overlay:
    """Caption box near the bottom-centre of the primary monitor. Each line shows for `seconds`."""

    def __init__(self, seconds: float = 6.0) -> None:
        self.seconds = seconds
        self._closed = False
        self._win: tkhost.ClickThroughWindow | None = None
        self._hide_job: Any = None
        self._latest: str | None = None
        self._host = tkhost.shared_host()
        try:
            self._host.submit(self._build).result(timeout=_TIMEOUT)
        except FutureTimeout:
            log.warning("the overlay window is slow to appear")
        except Exception:
            log.exception("could not create the overlay window; overlay disabled")
            self._closed = True

    # --- Output protocol ---

    def say(self, text: str) -> None:
        text = " ".join(text.split())
        if text and not self._closed:
            self._latest = text  # several queued lines: only the newest matters
            self._host.post(self._show_latest, "show a caption")

    def busy(self) -> bool:
        return False  # the overlay never holds up speech

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._host.submit(self._destroy).result(timeout=_TIMEOUT)
        except Exception:
            log.debug("could not close the overlay", exc_info=True)

    # --- UI thread ---

    def _build(self, root: Any) -> None:
        win = self._host.window("GameCoach overlay", _BG)
        label = tk.Label(
            win.top,
            text="",
            font=_FONT,
            fg=_FG,
            bg=_BG,
            justify="center",
            wraplength=int(root.winfo_screenwidth() * _MAX_WIDTH_FRACTION),
            padx=_PAD_X,
            pady=_PAD_Y,
        )
        label.pack()
        win.widgets["label"] = label
        win.map()
        self._win = win

    def _show_latest(self, root: Any) -> None:
        text, self._latest = self._latest, None
        win = self._win
        if text is None or win is None or win.top is None:
            return
        if self._hide_job is not None:
            win.after_cancel(self._hide_job)
            self._hide_job = None
        label = win.widgets["label"]
        label.configure(text=text)
        w, h = win.size(label)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, sh - h - int(sh * _BOTTOM_MARGIN_FRACTION))
        win.place(x, y, w, h)
        win.show(_ALPHA)
        self._hide_job = win.after(max(1, int(self.seconds * 1000)), self._hide)

    def _hide(self) -> None:
        self._hide_job = None
        if self._win is not None:
            self._win.hide()

    def _destroy(self, _root: Any) -> None:
        if self._win is not None:
            self._host.discard(self._win)
            self._win = None
            self._hide_job = None
