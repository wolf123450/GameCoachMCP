"""The coach's on-screen pop-ups: what tells the player it is looking, and what it says.

A screenshot plays a shutter sound and flashes a short toast; live watching keeps a small
"GameCoach is watching" badge up; show_text puts the coach's words on screen for a while. The
windows are click-through, never take focus and are left out of screen captures, except in drag
mode, when the player can move them with the mouse. Nothing here ever raises into the caller
for a screen problem: a broken pop-up is only logged.

Each pop-up starts at the place in sidekick.toml. A place chosen while running (the
set_indicator_position tool, or dragging) is remembered in a small state file and wins over the
config; see placement.py.
"""

from __future__ import annotations

import logging
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..env import REPO_ROOT
from . import shutter, tkhost
from .config import IndicatorConfig, check_offset, normalize_position
from .drag import Draggable
from .placement import (
    KINDS,
    Custom,
    Place,
    Preset,
    Rect,
    clamp,
    corner,
    load_places,
    locate,
    save_places,
    to_custom,
)

__all__ = ["Indicator", "corner"]

log = logging.getLogger("gamecoach.output")

STATE_PATH = REPO_ROOT / ".indicator_state.json"

_BG = "#111418"
_FG = "#F4F4F4"
_FLASH_BG, _FLASH_FG = "#FFFFFF", "#111418"
_DOT, _DOT_DIM = "#FF3B30", "#8C2A25"
_DRAG = "#FFD60A"
"""Border colour of everything that can be dragged."""
_BADGE_FONT = ("Segoe UI", 16, "bold")
_TOAST_FONT = ("Segoe UI", 14, "bold")
_DONE_FONT = ("Segoe UI", 16, "bold")
_BADGE_ALPHA, _TOAST_ALPHA, _TEXT_ALPHA, _DONE_ALPHA = 0.95, 0.92, 0.92, 0.97
_GAP = 8
"""Space between the badge and a pop-up that uses the same preset."""

_BADGE_TEXT = "GameCoach is watching"
_TOAST_TEXT = "GameCoach took a screenshot"
_DRAG_HINT = " - drag me"
_SAMPLE_BADGE = "Watching badge (sample)" + _DRAG_HINT
_SAMPLE_TEXT = (
    "Drag me. This is the coach's text pop-up: what the coach says appears here, wrapped over "
    "a few lines when it is long."
)
_DONE_TEXT = "Done moving pop-ups"
_CLOSE_TEXT = "\u2715"

FLASH_MS = 90
BADGE_FLASH_MS = 400
"""The badge starts out white for this long, so the player notices it appear."""
TOAST_MS = 1200
FOLLOW_MS = 500
"""How often the badge follows the captured window (and its dot pulses every other time)."""
DRAG_TIMEOUT_MS = 120_000
"""Drag mode ends by itself after this long without a drop."""

TEXT_LEAD_SECONDS = 30.0
"""Added because the player is busy playing, and a separate voice starts some seconds later. The
close button removes the text sooner."""
TEXT_CHARS_PER_SECOND = 10
TEXT_MIN_SECONDS, TEXT_MAX_SECONDS = 4.0, 180.0
_TEXT_WIDTH_FRACTION, _TEXT_HEIGHT_FRACTION = 0.45, 0.3
"""The most of the captured width and height the text pop-up may cover."""
_TEXT_MAX_CHARS = 2000
_ELLIPSIS = "\u2026"

Area = dict | None
"""An mss-style {left, top, width, height} rectangle; None = the primary monitor."""

_NAMES = {"badge": "watching badge", "toast": "screenshot notice", "text": "text pop-up"}
_TARGETS = {"indicator": ("badge", "toast"), "text": ("text",), "all": KINDS}


def text_seconds(text: str) -> float:
    """How long the text pop-up stays: reading (or speaking) time, within limits."""
    reading = max(TEXT_MIN_SECONDS, len(text) / TEXT_CHARS_PER_SECOND)
    return min(TEXT_MAX_SECONDS, TEXT_LEAD_SECONDS + reading)


def target_kinds(target: str) -> tuple[str, ...]:
    """The pop-ups a target name stands for; "" means the badge and the toast."""
    try:
        return _TARGETS[target.strip().lower() or "indicator"]
    except KeyError:
        raise ValueError(f"unknown popup {target!r}; use one of: {', '.join(_TARGETS)}") from None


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
        # Replaced, never changed in place, so readers need no lock; writers take it.
        self._places: dict[str, Place] = load_places(state_path)
        self._places_lock = threading.Lock()
        self._host: tkhost.TkHost | None = None
        self._watch_area: Callable[[], Area] | None = None  # set while watching
        self._last_area: Area = None  # the most recent captured rectangle
        self.moving_popups = False
        """True while drag mode is on."""
        self._forget_windows()

    def _forget_windows(self) -> None:
        """Reset all window state. Below this point: UI thread only."""
        self._wins: dict[str, tkhost.ClickThroughWindow] = {}
        self._badge_area: Callable[[], Area] | None = None  # set while the badge is up
        self._badge_size = (0, 0)
        self._badge_job: Any = None
        self._ticks = 0
        self._toast_area: Area = None
        self._toast_jobs: list = []
        self._toast_visible = False
        self._text = ""  # what the text pop-up is showing
        self._text_job: Any = None
        self._text_raise_job: Any = None
        self._drag_raise_job: Any = None
        self._drags: dict[str, Draggable] = {}  # not empty only in drag mode
        self._drag_job: Any = None

    @property
    def position(self) -> str:
        """The badge's preset, or "custom" if it was dragged somewhere."""
        place = self.place_of("badge")
        return place.position if isinstance(place, Preset) else "custom"

    @property
    def offset_percent(self) -> float:
        place = self.place_of("badge")
        return place.offset_percent if isinstance(place, Preset) else 0.0

    def place_of(self, kind: str) -> Place:
        return self._places.get(kind) or self._configured(kind)

    def _configured(self, kind: str) -> Preset:
        if kind == "text":
            return Preset(self.cfg.text_position, self.cfg.text_offset_percent)
        return Preset(self.cfg.position, self.cfg.offset_percent)

    def enabled(self, kind: str) -> bool:
        return {"badge": self.cfg.badge, "toast": self.cfg.flash, "text": self.cfg.text}[kind]

    def describe(self, target: str = "") -> str:
        """Where the pop-ups of `target` are now, in words."""
        kinds = target_kinds(target)

        def words(kind: str) -> str:
            place = self.place_of(kind)
            if isinstance(place, Custom):
                return "where the player dragged it"
            return f"{place.position}, {place.offset_percent:g}% from the edge"

        if len({self.place_of(k) for k in kinds}) == 1:
            label = {("badge", "toast"): "Indicator", ("text",): "Text pop-up"}
            return f"{label.get(kinds, 'All pop-ups')} position is now {words(kinds[0])}"
        return "; ".join(f"{_NAMES[k]}: {words(k)}" for k in kinds)

    # --- public ----------------------------------------------------------------------------

    def screenshot_taken(self, area: Area = None) -> None:
        """Call after a successful capture of `area`."""
        if not self.supported:
            return
        if area is not None:
            self._last_area = area
        if self.cfg.sound:
            try:
                shutter.play_shutter(self.cfg.volume)
            except Exception:
                log.warning("could not play the shutter sound", exc_info=True)
        if self.cfg.flash:
            self._post(lambda root: self._show_toast(root, area), "show the screenshot toast")

    def show_watching(self, area: Callable[[], Area] | None = None) -> None:
        """Show the badge; `area` is polled so it follows the captured window."""
        if not self.supported:
            return
        self._watch_area = area or (lambda: None)
        if self.cfg.badge:
            self._post(lambda root: self._show_badge(root, area), "show the watching badge")

    def hide_watching(self) -> None:
        self._watch_area = None
        if self._host is not None:
            self._post(self._hide_badge, "hide the watching badge")

    def show_text(self, text: str) -> float | None:
        """Put `text` in the text pop-up, replacing what is there; empty text hides it.
        Returns the seconds it stays up, or None if the pop-up is off or unsupported."""
        if not self.supported or not self.cfg.text:
            return None
        text = " ".join(text.split())
        if not text:
            if self._host is not None:
                self._post(self._expire_text, "hide the text pop-up")
            return 0.0
        seconds = text_seconds(text)
        self._post(lambda root: self._show_text(root, text, seconds), "show the text pop-up")
        return seconds

    def start_drag(self) -> tuple[str, ...]:
        """Let the player drag the pop-ups. Returns the ones offered (empty: none to move)."""
        kinds = tuple(k for k in KINDS if self.enabled(k))
        if not self.supported or not kinds:
            return ()
        try:
            self._ensure_host()
        except Exception:
            log.warning("could not start drag mode", exc_info=True)
            return ()
        self.moving_popups = True
        self._post(lambda root: self._begin_drag(root, kinds), "start drag mode")
        return kinds

    def finish_drag(self) -> bool:
        """End drag mode. False if it was not on."""
        if not self.moving_popups:
            return False
        self._post(self._end_drag, "end drag mode")
        return True

    def set_position(
        self, position: str | None, offset_percent: float | None = None, target: str = ""
    ) -> bool:
        """Move the pop-ups of `target` to a preset ("" keeps the current one), or with None back
        to the configured place. Without an offset, the same preset keeps its current one and
        another preset starts at the edge (the text pop-up keeps its configured distance from
        the same edge). Returns False if the choice could not be remembered. Raises ValueError
        for a bad value."""
        kinds = target_kinds(target)
        if position is None:
            saved = self._update_places(dict.fromkeys(kinds))
        else:
            if offset_percent is not None:
                offset_percent = check_offset(offset_percent)
            updates = {}
            for kind in kinds:
                lead = "text" if kind == "text" else "badge"  # the toast stays with the badge
                name = position.strip()
                if not name:
                    current = self.place_of(lead)
                    if not isinstance(current, Preset):
                        raise ValueError("it was placed by dragging, so give a position")
                    name = current.position
                chosen = normalize_position(name)
                updates[kind] = Preset(chosen, self._offset_for(lead, chosen, offset_percent))
            saved = self._update_places(updates)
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

    def _offset_for(self, kind: str, position: str, given: float | None) -> float:
        if given is not None:
            return given
        current = self.place_of(kind)
        if isinstance(current, Preset) and current.position == position:
            return current.offset_percent
        usual = self._configured(kind)
        same_edge = usual.position.split("-")[0] == position.split("-")[0]
        if usual.position == position or (kind == "text" and same_edge):
            return usual.offset_percent
        return 0.0

    def _update_places(self, updates: dict[str, Place | None]) -> bool:
        with self._places_lock:
            places = {**self._places, **updates}
            self._places = {k: v for k, v in places.items() if v is not None}
            return save_places(self.state_path, self._places)

    # --- UI thread: shared -----------------------------------------------------------------

    def _ensure_host(self) -> None:
        if self._host is None or not self._host.alive:
            self._host = tkhost.shared_host()
            self._forget_windows()  # they belonged to the old thread
            self.moving_popups = False

    def _post(self, fn: Callable[[Any], None], what: str) -> None:
        try:
            self._ensure_host()
            self._host.post(fn, what)
        except Exception:
            log.warning("could not %s", what, exc_info=True)

    def _rect(self, root: Any, area: Area) -> Rect:
        if area is None:
            return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
        return area["left"], area["top"], area["width"], area["height"]

    def _current_area(self) -> Area:
        """What is being captured; when not watching, what was captured last."""
        watch = self._watch_area
        if watch is None:
            return self._last_area
        area = watch()
        if area is not None:
            self._last_area = area
        return area

    def _window(self, kind: str) -> tkhost.ClickThroughWindow:
        """The pop-up's window, built on first use."""
        win = self._wins.get(kind)
        if win is None:
            win = self._host.window(f"GameCoach {kind}", _BG, exclude_from_capture=True)
            getattr(self, f"_build_{kind}")(win)
            win.map()
            self._wins[kind] = win
        return win

    def _body(self, kind: str) -> Any:
        """The widget whose size is the window's size."""
        return self._wins[kind].widgets["box" if kind == "badge" else "label"]

    def _dodge(self, kind: str) -> int:
        """Extra distance that keeps the toast or text clear of a badge on the same preset."""
        badge_up = self._badge_area is not None or "badge" in self._drags
        mine, badge = self.place_of(kind), self.place_of("badge")
        if kind == "badge" or not badge_up or "badge" not in self._wins:
            return 0
        if not isinstance(mine, Preset) or not isinstance(badge, Preset):
            return 0
        return self._badge_size[1] + _GAP if mine.position == badge.position else 0

    def _position(self, root: Any, kind: str) -> None:
        win = self._wins[kind]
        width, height = win.size(self._body(kind))
        if kind == "badge":
            self._badge_size = (width, height)
        dragged = self._drags.get(kind)
        if kind == "toast" and not self._drags:
            area = self._rect(root, self._toast_area)
        else:
            area = self._rect(root, self._current_area())
        if dragged is not None and dragged.dragging:  # the pointer decides where it is
            x, y = clamp(area, win.rect[0], win.rect[1], width, height)
        else:
            x, y = locate(self.place_of(kind), area, width, height, self._dodge(kind))
        win.place(x, y, width, height)
        if kind == "text":
            self._place_close(root)

    def _reposition(self, root: Any) -> None:
        up = {
            "badge": self._badge_area is not None,
            "toast": self._toast_visible,
            "text": bool(self._text),
        }
        for kind in KINDS:  # the badge first: the others may dodge it
            if kind in self._wins and (up[kind] or kind in self._drags):
                self._position(root, kind)

    def _destroy(self, root: Any, host: tkhost.TkHost) -> None:
        self._end_drag(root)
        self._hide_badge(root)
        for win in self._wins.values():
            host.discard(win)  # cancels its timers
        self._forget_windows()

    # --- UI thread: badge ------------------------------------------------------------------

    def _build_badge(self, win: tkhost.ClickThroughWindow) -> None:
        box = tk.Frame(
            win.top, bg=_BG, padx=18, pady=10,
            highlightthickness=3, highlightbackground=_DOT, highlightcolor=_DOT,
        )
        box.pack()
        dot = tk.Canvas(box, width=20, height=20, bg=_BG, highlightthickness=0)
        oval = dot.create_oval(1, 1, 19, 19, fill=_DOT, outline="")
        dot.pack(side="left", padx=(0, 12))
        text = tk.Label(box, text=_BADGE_TEXT, font=_BADGE_FONT, fg=_FG, bg=_BG)
        text.pack(side="left")
        win.widgets.update(box=box, dot=dot, oval=oval, text=text)

    def _dress_badge(self) -> None:
        """Wording and border for the current mode."""
        widgets = self._wins["badge"].widgets
        text, border = _BADGE_TEXT, _DOT
        if "badge" in self._drags:
            text = _BADGE_TEXT + _DRAG_HINT if self._badge_area is not None else _SAMPLE_BADGE
            border = _DRAG
        widgets["text"].configure(text=text)
        widgets["box"].configure(highlightbackground=border, highlightcolor=border)

    def _show_badge(self, root: Any, area: Callable[[], Area] | None) -> None:
        badge = self._window("badge")
        self._cancel_badge_job()
        self._badge_area = area or (lambda: None)
        self._ticks = 0
        badge.widgets["dot"].itemconfigure(badge.widgets["oval"], fill=_DOT)
        self._dress_badge()
        self._position(root, "badge")
        self._tint_badge(badge, _FLASH_BG, _FLASH_FG)
        badge.show(_BADGE_ALPHA)
        self._keep_done_on_top()
        badge.after(BADGE_FLASH_MS, lambda: self._tint_badge(badge, _BG, _FG))
        self._badge_job = badge.after(FOLLOW_MS, lambda: self._follow(root))

    @staticmethod
    def _tint_badge(badge: tkhost.ClickThroughWindow, bg: str, fg: str) -> None:
        for name in ("box", "dot", "text"):
            badge.widgets[name].configure(bg=bg)
        badge.widgets["text"].configure(fg=fg)

    def _follow(self, root: Any) -> None:
        self._badge_job = None
        badge = self._wins.get("badge")
        if badge is None or badge.top is None or self._badge_area is None:
            return
        try:
            self._ticks += 1
            fill = _DOT_DIM if (self._ticks // 2) % 2 else _DOT
            badge.widgets["dot"].itemconfigure(badge.widgets["oval"], fill=fill)
            self._position(root, "badge")
            badge.raise_()
            self._keep_done_on_top()
        finally:
            self._badge_job = badge.after(FOLLOW_MS, lambda: self._follow(root))

    def _cancel_badge_job(self) -> None:
        if self._badge_job is not None:
            self._wins["badge"].after_cancel(self._badge_job)
            self._badge_job = None

    def _hide_badge(self, root: Any) -> None:
        self._cancel_badge_job()
        self._badge_area = None
        if "badge" in self._drags:  # it stays up as a sample until drag mode ends
            self._dress_badge()
            self._position(root, "badge")
        elif "badge" in self._wins:
            self._wins["badge"].hide()

    # --- UI thread: screenshot toast -------------------------------------------------------

    def _build_toast(self, win: tkhost.ClickThroughWindow) -> None:
        label = tk.Label(
            win.top, text=_TOAST_TEXT, font=_TOAST_FONT, fg=_FG, bg=_BG, padx=18, pady=10,
            highlightthickness=0,
        )
        label.pack()
        win.widgets["label"] = label

    def _dress_toast(self) -> None:
        moving = "toast" in self._drags
        self._wins["toast"].widgets["label"].configure(
            text=_TOAST_TEXT + _DRAG_HINT if moving else _TOAST_TEXT,
            highlightthickness=3 if moving else 0,
            highlightbackground=_DRAG,
            highlightcolor=_DRAG,
        )

    def _show_toast(self, root: Any, area: Area) -> None:
        toast = self._window("toast")
        for job in self._toast_jobs:
            toast.after_cancel(job)
        self._toast_area = area
        self._toast_visible = True
        label = toast.widgets["label"]
        label.configure(bg=_FLASH_BG, fg=_FLASH_FG)
        self._position(root, "toast")
        toast.show(_TOAST_ALPHA)
        self._keep_done_on_top()
        self._toast_jobs = [
            toast.after(FLASH_MS, lambda: label.configure(bg=_BG, fg=_FG)),
            toast.after(TOAST_MS, self._hide_toast),
        ]

    def _hide_toast(self) -> None:
        self._toast_jobs = []
        self._toast_visible = False
        if "toast" in self._wins and "toast" not in self._drags:
            self._wins["toast"].hide()

    # --- UI thread: text pop-up ------------------------------------------------------------

    def _build_text(self, win: tkhost.ClickThroughWindow) -> None:
        label = tk.Label(win.top, text="", fg=_FG, bg=_BG, justify="center", highlightthickness=3)
        label.pack()
        win.widgets["label"] = label

    def _render_text(self, root: Any) -> None:
        """Fill the text pop-up, sized for the captured area and cut to fit it, and place it."""
        win = self._window("text")
        label = win.widgets["label"]
        _, _, area_w, area_h = self._rect(root, self._current_area())
        pixels = max(12, round(self.cfg.text_size * 4 / 3 * area_h / 1080))
        border = _DRAG if "text" in self._drags else _BG
        label.configure(
            font=("Segoe UI", -pixels, "bold"),  # negative: pixels, whatever the display scaling
            wraplength=max(1, int(area_w * _TEXT_WIDTH_FRACTION)),
            padx=round(pixels * 1.9),  # leaves the corner free for the close button
            pady=round(pixels * 0.4),
            highlightbackground=border,
            highlightcolor=border,
        )
        self._fit_text(win, label, self._text or _SAMPLE_TEXT, int(area_h * _TEXT_HEIGHT_FRACTION))
        self._position(root, "text")

    @staticmethod
    def _fit_text(win: tkhost.ClickThroughWindow, label: Any, text: str, max_height: int) -> None:
        """Show as much of `text` as fits in max_height, ending in an ellipsis if cut."""

        def fits(shown: str) -> bool:
            label.configure(text=shown)
            return win.size(label)[1] <= max_height

        if len(text) <= _TEXT_MAX_CHARS and fits(text):
            return

        def cut(length: int) -> str:
            head = text[:length]
            space = head.rfind(" ")
            if not text[length : length + 1].isspace() and space > length - 30:
                head = head[: max(space, 0)]  # do not end inside a word
            return head.rstrip() + _ELLIPSIS

        low, high = 0, min(len(text), _TEXT_MAX_CHARS)
        while low < high:  # the longest cut that fits
            middle = (low + high + 1) // 2
            if fits(cut(middle)):
                low = middle
            else:
                high = middle - 1
        label.configure(text=cut(low))

    def _show_text(self, root: Any, text: str, seconds: float) -> None:
        win = self._window("text")
        self._cancel_text_job()
        self._text = text
        self._render_text(root)
        win.show(_TEXT_ALPHA)
        self._show_close(root)
        self._keep_done_on_top()
        self._text_job = win.after(round(seconds * 1000), lambda: self._expire_text(root))
        self._text_raise_job = win.after(FOLLOW_MS, self._keep_text_up)

    def _keep_text_up(self) -> None:
        """A game can put itself in front, for example when it is clicked."""
        win = self._wins["text"]
        win.raise_()
        if "close" in self._wins:
            self._wins["close"].raise_()
        self._keep_done_on_top()
        self._text_raise_job = win.after(FOLLOW_MS, self._keep_text_up)

    def _cancel_text_job(self) -> None:
        if self._text_job is not None:
            self._wins["text"].after_cancel(self._text_job)
            self._wins["text"].after_cancel(self._text_raise_job)
            self._text_job = self._text_raise_job = None

    def _expire_text(self, root: Any) -> None:
        self._cancel_text_job()
        self._hide_close()
        self._text = ""
        if "text" in self._drags:
            self._render_text(root)  # back to the sample
        elif "text" in self._wins:
            self._wins["text"].hide()

    # The close button is a window of its own, so the text around it stays click-through.

    def _build_close(self, win: tkhost.ClickThroughWindow) -> None:
        label = tk.Label(win.top, text=_CLOSE_TEXT, fg=_FG, bg=_DOT_DIM)
        label.pack(expand=True, fill="both")
        win.widgets["label"] = label

    def _show_close(self, root: Any) -> None:
        if "text" in self._drags:  # drag mode has its own way out
            return
        close = self._window("close")
        self._place_close(root)
        close.show(_DONE_ALPHA)
        close.set_mouse(release=lambda x, y: self._expire_text(root), cursor="hand2")

    def _place_close(self, root: Any) -> None:
        """In the top right corner of the text pop-up."""
        close = self._wins.get("close")
        if close is None:
            return
        x, y, width, _ = self._wins["text"].rect
        _, _, _, area_h = self._rect(root, self._current_area())
        side = max(24, round(self.cfg.text_size * 2 * area_h / 1080))
        close.widgets["label"].configure(font=("Segoe UI", -round(side * 0.6), "bold"))
        close.place(x + width - side - 3, y + 3, side, side)

    def _hide_close(self) -> None:
        if "close" in self._wins:
            self._wins["close"].set_mouse()  # an invisible window must not take clicks
            self._wins["close"].hide()

    # --- UI thread: drag mode --------------------------------------------------------------

    def _build_done(self, win: tkhost.ClickThroughWindow) -> None:
        label = tk.Label(
            win.top, text=_DONE_TEXT, font=_DONE_FONT, fg=_FLASH_FG, bg=_DRAG, padx=20, pady=12,
        )
        label.pack()
        win.widgets["label"] = label

    def _begin_drag(self, root: Any, kinds: tuple[str, ...]) -> None:
        try:
            if not self._drags:
                self._hide_close()
                for kind in kinds:
                    self._window(kind)
                    self._drags[kind] = Draggable(
                        self._wins[kind],
                        lambda: self._rect(root, self._current_area()),
                        lambda kind=kind: self._dropped(root, kind),
                    )
                for kind in kinds:  # in KINDS order: the badge first, the others may dodge it
                    self._show_sample(root, kind)
                done = self._window("done")
                done.set_mouse(release=lambda x, y: self._end_drag(root), cursor="hand2")
                width, height = done.size(done.widgets["label"])
                left, top, area_w, area_h = self._rect(root, self._current_area())
                x, y = left + (area_w - width) // 2, top + (area_h - height) // 2
                done.place(x, y, width, height)
                done.show(_DONE_ALPHA)
                self._drag_raise_job = done.after(FOLLOW_MS, self._keep_drags_up)
            self.moving_popups = True
            self._restart_drag_timeout(root)
        except Exception:
            self._end_drag(root)  # never leave a window taking the mouse
            raise

    def _show_sample(self, root: Any, kind: str) -> None:
        if kind == "badge":
            self._dress_badge()
            self._position(root, kind)
            self._wins[kind].show(_BADGE_ALPHA)
        elif kind == "toast":
            self._dress_toast()
            self._position(root, kind)
            self._wins[kind].show(_TOAST_ALPHA)
        else:
            self._render_text(root)
            self._wins[kind].show(_TEXT_ALPHA)

    def _restart_drag_timeout(self, root: Any) -> None:
        done = self._wins.get("done")
        if done is None:
            return
        if self._drag_job is not None:
            done.after_cancel(self._drag_job)
        self._drag_job = done.after(DRAG_TIMEOUT_MS, lambda: self._end_drag(root))

    def _dropped(self, root: Any, kind: str) -> None:
        """Save where it landed. Pop-ups that were dodging a dropped badge stay where they are."""
        pinned = [kind]
        if kind == "badge":
            pinned += [k for k in self._drags if k != "badge" and self._dodge(k)]
        area = self._rect(root, self._current_area())
        self._update_places({k: to_custom(area, *self._wins[k].rect) for k in pinned})
        self._restart_drag_timeout(root)
        self._keep_done_on_top()

    def _keep_drags_up(self) -> None:
        """Clicking the game beside the pop-ups can put it in front of them."""
        for kind in self._drags:
            self._wins[kind].raise_()
        self._keep_done_on_top()
        self._drag_raise_job = self._wins["done"].after(FOLLOW_MS, self._keep_drags_up)

    def _keep_done_on_top(self) -> None:
        """A pop-up that was just raised must not cover the way out of drag mode."""
        if self._drags and "done" in self._wins:
            self._wins["done"].raise_()

    def _end_drag(self, root: Any) -> None:
        """Save, go back to click-through, and show only what was up without drag mode."""
        self.moving_popups = False
        for drag in list(self._drags.values()):
            try:
                drag.stop()
            except Exception:
                log.warning("could not save a dragged pop-up", exc_info=True)
        kinds, self._drags = list(self._drags), {}
        done = self._wins.get("done")
        if done is not None:
            if self._drag_job is not None:
                done.after_cancel(self._drag_job)
                self._drag_job = None
            if self._drag_raise_job is not None:
                done.after_cancel(self._drag_raise_job)
                self._drag_raise_job = None
            done.set_mouse()
            done.hide()
        for kind in kinds:
            if kind == "badge":
                self._dress_badge()
                if self._badge_area is None:
                    self._wins[kind].hide()
            elif kind == "toast":
                self._dress_toast()
                if not self._toast_visible:
                    self._wins[kind].hide()
            elif self._text:
                self._render_text(root)
                self._show_close(root)
            else:
                self._wins[kind].hide()
        self._reposition(root)
