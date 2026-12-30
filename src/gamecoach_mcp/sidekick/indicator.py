"""Tells the player when the coach looks at their screen.

A screenshot plays a shutter sound and flashes a short toast; live watching keeps a small
"GameCoach is watching" badge up. Both windows are click-through, never take focus and are left
out of screen captures. Nothing here ever raises into the caller: a broken cue is only logged.

The position is a preset from sidekick.toml. A position chosen while running (the
set_indicator_position tool) is remembered in a small state file and wins over the config.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..env import REPO_ROOT
from . import shutter, tkhost
from .config import IndicatorConfig, normalize_position

log = logging.getLogger("gamecoach.output")

STATE_PATH = REPO_ROOT / ".indicator_state.json"

_BG = "#111418"
_FG = "#F4F4F4"
_FLASH_BG, _FLASH_FG = "#FFFFFF", "#111418"
_DOT, _DOT_DIM = "#FF3B30", "#8C2A25"
_BADGE_FONT = ("Segoe UI", 11, "bold")
_TOAST_FONT = ("Segoe UI", 14, "bold")
_BADGE_ALPHA, _TOAST_ALPHA = 0.85, 0.92
_MARGIN = 16
_GAP = 8
"""Space between the badge and the toast when both use the same position."""

FLASH_MS = 90
TOAST_MS = 1200
FOLLOW_MS = 500
"""How often the badge follows the captured window (and its dot pulses every other time)."""

Area = dict | None
"""An mss-style {left, top, width, height} rectangle; None = the primary monitor."""


def load_position(path: Path) -> str | None:
    """The remembered position, or None if there is none or the file is unreadable or wrong."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return normalize_position(data["position"])
    except FileNotFoundError:
        return None
    except Exception:
        log.warning("ignoring the unreadable indicator state file %s", path.name, exc_info=True)
        return None


def save_position(path: Path, position: str | None) -> bool:
    """Remember (or with None, forget) the position. False if the file could not be written."""
    try:
        if position is None:
            path.unlink(missing_ok=True)
            return True
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"position": position}), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        log.warning("could not save the indicator position", exc_info=True)
        return False


def corner(position: str, area: tuple[int, int, int, int], width: int, height: int,
           offset: int = 0) -> tuple[int, int]:
    """Top-left pixel for a width x height box at `position` inside area (left, top, w, h).
    `offset` moves it further from the top or bottom edge."""
    left, top, area_w, area_h = area
    vertical, horizontal = position.split("-")
    if horizontal == "left":
        x = left + _MARGIN
    elif horizontal == "right":
        x = left + area_w - width - _MARGIN
    else:
        x = left + (area_w - width) // 2
    if vertical == "top":
        y = top + _MARGIN + offset
    else:
        y = top + area_h - height - _MARGIN - offset
    return x, y


class Indicator:
    """Public methods are safe from any thread and return without waiting for the screen."""

    def __init__(
        self,
        cfg: IndicatorConfig,
        state_path: Path = STATE_PATH,
        supported: bool | None = None,
    ) -> None:
        self.cfg = cfg
        self.state_path = state_path
        self.supported = sys.platform == "win32" if supported is None else supported
        self._position = load_position(state_path) or cfg.position
        self._host: tkhost.TkHost | None = None
        # Below: UI thread only.
        self._badge: tkhost.ClickThroughWindow | None = None
        self._badge_size = (0, 0)
        self._badge_area: Callable[[], Area] | None = None
        self._badge_job: Any = None
        self._ticks = 0
        self._toast: tkhost.ClickThroughWindow | None = None
        self._toast_area: Area = None
        self._toast_jobs: list = []
        self._toast_visible = False

    @property
    def position(self) -> str:
        return self._position

    # --- public ----------------------------------------------------------------------------

    def screenshot_taken(self, area: Area = None) -> None:
        """Call after a successful capture of `area`."""
        if not self.supported:
            return
        if self.cfg.sound:
            try:
                shutter.play_shutter(self.cfg.volume)
            except Exception:
                log.warning("could not play the shutter sound", exc_info=True)
        if self.cfg.flash:
            self._post(lambda root: self._show_toast(root, area), "show the screenshot toast")

    def show_watching(self, area: Callable[[], Area] | None = None) -> None:
        """Show the badge; `area` is polled so it follows the captured window."""
        if self.supported and self.cfg.badge:
            self._post(lambda root: self._show_badge(root, area), "show the watching badge")

    def hide_watching(self) -> None:
        if self._host is not None:
            self._post(self._hide_badge, "hide the watching badge")

    def set_position(self, position: str | None) -> bool:
        """Move to a preset, or with None go back to the configured one. Returns False if the
        choice could not be remembered. Raises ValueError for an unknown preset."""
        chosen = None if position is None else normalize_position(position)
        self._position = chosen or self.cfg.position
        saved = save_position(self.state_path, chosen)
        if self._host is not None:
            self._post(self._reposition, "move the indicator")
        return saved

    def close(self) -> None:
        host, self._host = self._host, None
        if host is None:
            return
        try:
            host.submit(lambda root: self._destroy(root, host)).result(timeout=2.0)
        except Exception:
            log.debug("could not close the indicator", exc_info=True)

    # --- UI thread -------------------------------------------------------------------------

    def _post(self, fn: Callable[[Any], None], what: str) -> None:
        try:
            if self._host is None or not self._host.alive:
                self._host = tkhost.shared_host()
                self._badge = self._toast = None  # they belonged to the old thread
                self._toast_visible = False
            self._host.post(fn, what)
        except Exception:
            log.warning("could not %s", what, exc_info=True)

    def _area(self, root: Any, area: Area) -> tuple[int, int, int, int]:
        if area is None:
            return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
        return area["left"], area["top"], area["width"], area["height"]

    def _show_badge(self, root: Any, area: Callable[[], Area] | None) -> None:
        if self._badge is None:
            win = self._host.window("GameCoach badge", _BG, exclude_from_capture=True)
            box = tk.Frame(win.top, bg=_BG, padx=12, pady=6)
            box.pack()
            dot = tk.Canvas(box, width=12, height=12, bg=_BG, highlightthickness=0)
            oval = dot.create_oval(1, 1, 11, 11, fill=_DOT, outline="")
            dot.pack(side="left", padx=(0, 8))
            text = tk.Label(box, text="GameCoach is watching", font=_BADGE_FONT, fg=_FG, bg=_BG)
            text.pack(side="left")
            win.widgets.update(box=box, dot=dot, oval=oval, text=text)
            win.map()
            self._badge = win
        self._cancel_badge_job()
        self._badge_area = area or (lambda: None)
        self._badge_size = self._badge.size(self._badge.widgets["box"])
        self._ticks = 0
        self._badge.widgets["dot"].itemconfigure(self._badge.widgets["oval"], fill=_DOT)
        self._place_badge(root)
        self._badge.show(_BADGE_ALPHA)
        self._badge_job = self._badge.top.after(FOLLOW_MS, lambda: self._follow(root))

    def _follow(self, root: Any) -> None:
        self._badge_job = None
        badge = self._badge
        if badge is None or badge.top is None or self._badge_area is None:
            return
        try:
            self._ticks += 1
            fill = _DOT_DIM if (self._ticks // 2) % 2 else _DOT
            badge.widgets["dot"].itemconfigure(badge.widgets["oval"], fill=fill)
            self._place_badge(root)
            badge.raise_()
        finally:
            self._badge_job = badge.top.after(FOLLOW_MS, lambda: self._follow(root))

    def _place_badge(self, root: Any) -> None:
        w, h = self._badge_size
        area = self._area(root, self._badge_area())
        self._badge.place(*corner(self._position, area, w, h), w, h)

    def _cancel_badge_job(self) -> None:
        if self._badge_job is not None:
            self._badge.top.after_cancel(self._badge_job)
            self._badge_job = None

    def _hide_badge(self, _root: Any) -> None:
        self._cancel_badge_job()
        self._badge_area = None
        if self._badge is not None:
            self._badge.hide()

    def _show_toast(self, root: Any, area: Area) -> None:
        if self._toast is None:
            win = self._host.window("GameCoach toast", _BG, exclude_from_capture=True)
            label = tk.Label(
                win.top, text="GameCoach took a screenshot", font=_TOAST_FONT,
                fg=_FG, bg=_BG, padx=18, pady=10,
            )
            label.pack()
            win.widgets["label"] = label
            win.map()
            self._toast = win
        toast = self._toast
        for job in self._toast_jobs:
            toast.top.after_cancel(job)
        self._toast_area = area
        self._toast_visible = True
        toast.widgets["label"].configure(bg=_FLASH_BG, fg=_FLASH_FG)
        self._place_toast(root)
        toast.show(_TOAST_ALPHA)
        self._toast_jobs = [
            toast.top.after(FLASH_MS, lambda: toast.widgets["label"].configure(bg=_BG, fg=_FG)),
            toast.top.after(TOAST_MS, self._hide_toast),
        ]

    def _place_toast(self, root: Any) -> None:
        w, h = self._toast.size(self._toast.widgets["label"])
        offset = self._badge_size[1] + _GAP if self._badge_area is not None else 0
        area = self._area(root, self._toast_area)
        self._toast.place(*corner(self._position, area, w, h, offset), w, h)

    def _hide_toast(self) -> None:
        self._toast_jobs = []
        self._toast_visible = False
        if self._toast is not None:
            self._toast.hide()

    def _reposition(self, root: Any) -> None:
        if self._badge is not None and self._badge_area is not None:
            self._place_badge(root)
        if self._toast is not None and self._toast_visible:
            self._place_toast(root)

    def _destroy(self, root: Any, host: tkhost.TkHost) -> None:
        self._hide_badge(root)
        for win in (self._badge, self._toast):
            if win is not None:
                host.discard(win)
        self._badge = self._toast = None
        self._toast_visible = False
