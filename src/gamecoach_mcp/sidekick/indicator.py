"""The coach's on-screen pop-ups: what tells the player it is looking, and what it says.

A screenshot plays a shutter sound and flashes a short toast; a small bar (the "badge") says what
the coach is doing and has a button for the chat (controlbar.py); show_text puts the coach's words on screen for a while, with a
chat history that opens from it (chatbox.py). Drag mode (dragmode.py) lets the player move and
resize them; settingspanel.py is the settings. The windows are click-through, never take focus and
are left out of screen captures; only the small buttons, the open history and settings and, in drag
mode, the pop-ups being moved take the mouse. Nothing here ever raises into the caller
for a screen problem: a broken pop-up is only logged.

Each pop-up starts at the place in sidekick.toml. A place, size or text size chosen while running
(the tools, the settings, or dragging) is remembered per game in a small state file and wins over the config; see
layout.py and gamelayouts.py.
"""

from __future__ import annotations

import logging
import math
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..env import REPO_ROOT
from . import notices, shutter, theme, tkhost
from .chatbox import ChatBox, text_seconds
from .chatlog import ChatLog, tidy
from .config import (
    TEXT_SIZE_MAX,
    TEXT_SIZE_MIN,
    IndicatorConfig,
    check_offset,
    normalize_position,
)
from .controlbar import NOTE_MS, ControlBar, Watch
from .drag import Draggable
from .dragmode import DragMode
from .drawbox import DrawBox
from .gamelayouts import FindGame, GameLayouts
from .layout import SCALED, Layout, Size
from .placement import (
    KINDS,
    Custom,
    Place,
    Preset,
    Rect,
    clamp,
    corner,
    locate,
)
from .settingspanel import SettingsPanel
from .shapes import Shape

__all__ = ["Indicator", "corner"]

log = logging.getLogger("gamecoach.output")

STATE_PATH = REPO_ROOT / ".indicator_state.json"

_BG, _FG, _DRAG = theme.BG, theme.FG, theme.DRAG
_FLASH_BG, _FLASH_FG = notices.FLASH_BG, notices.FLASH_FG
_DOT, _DOT_DIM = notices.DOT, notices.DOT_DIM
_BADGE_ALPHA, _TOAST_ALPHA = theme.BAR_ALPHA, 0.92
_TEXT_ALPHA = theme.TEXT_ALPHA
_GAP = 8
"""Space between the bar and a pop-up that uses the same preset."""

FLASH_MS = 90
TOAST_MS = 1200
FOLLOW_MS = 500
"""How often the bar follows the game's window (and its dot pulses every other time)."""
DRAG_TIMEOUT_MS = 120_000
"""Drag mode ends by itself after this long without a drop."""

Area = dict | None
"""An mss-style {left, top, width, height} rectangle; None = the primary monitor."""

WindowArea = Callable[[str], Area]
"""Where the window with this title is now; None if it is closed or minimized. UI thread only."""

_NAMES = {"badge": "GameCoach bar", "toast": "screenshot notice", "text": "text pop-up"}
_TARGETS = {"indicator": ("badge", "toast"), "text": ("text",), "all": KINDS}
_TEXT_STEPS = {"bigger": 1.2, "larger": 1.2, "smaller": 1 / 1.2}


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
        find_game: FindGame | None = None,
        window_area: WindowArea | None = None,
        clear_drawing: Callable[[], object] | None = None,
    ) -> None:
        """`clear_drawing` is what the settings' button calls: whoever drew should stop watching
        the drawing too. Without it the drawing is only hidden."""
        self.cfg = cfg
        self.supported = sys.platform == "win32" if supported is None else supported
        self.layouts = GameLayouts(state_path, find_game)
        self._host: tkhost.TkHost | None = None
        self.watch: Watch | None = None
        """Set while watching."""
        self.window_area = window_area
        self.clear_drawing = clear_drawing or self.hide_drawing
        self._last_area: Area = None  # where the game is, or what was captured last
        self.moving_popups = False
        """True while drag mode is on."""
        self.chat = ChatLog()
        self._chat_lock = threading.Lock()  # so messages reach the screen in the order kept
        self.chat_box = ChatBox(self, self.chat)
        self._drag_mode = DragMode(self)
        self._draw_box = DrawBox(self)
        self.bar = ControlBar(self)
        self.settings = SettingsPanel(self)
        self._forget_windows()

    def _forget_windows(self) -> None:
        """Reset all window state. Below this point: UI thread only."""
        self._wins: dict[str, tkhost.ClickThroughWindow] = {}
        self._toast_area: Area = None
        self._toast_jobs: list = []
        self._toast_visible = False
        self.chat_box.forget()
        self._drag_mode.forget()
        self._draw_box.forget()
        self.bar.forget()
        self.settings.forget()
        self.pending: dict[str, Size] = {}
        """Sizes being pulled at this moment; they win over the remembered ones."""

    @property
    def state_path(self) -> Path:
        return self.layouts.path

    @property
    def _layout(self) -> Layout:
        return self.layouts.current

    @property
    def game(self) -> str | None:
        """The game the places and sizes are remembered for; None = no game known yet."""
        return self.layouts.game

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
        """"chat" (the history) is where the text pop-up is, unless it was resized."""
        places = self._layout.places
        if kind == "chat":
            return places.get("chat") or self.place_of("text")
        return places.get(kind) or self._configured(kind)

    def size_of(self, kind: str) -> Size | None:
        """The player's scale (badge, toast) or Box (text, chat); None = the usual size."""
        return self.pending.get(kind) or self._layout.sizes.get(kind)

    @property
    def text_size(self) -> float:
        return self._layout.text_size or self.cfg.text_size

    @property
    def sound(self) -> bool:
        chosen = self.layouts.prefs.sound
        return self.cfg.sound if chosen is None else chosen

    @property
    def notice(self) -> bool:
        """Is the screenshot notice on?"""
        chosen = self.layouts.prefs.notice
        return self.cfg.flash if chosen is None else chosen

    @property
    def volume(self) -> float:
        chosen = self.layouts.prefs.volume
        return self.cfg.volume if chosen is None else chosen

    def choose(self, **prefs: bool | float) -> bool:
        """Set sound, notice or volume, for all games. False if it could not be remembered."""
        return self.layouts.change_prefs(**prefs)

    def _configured(self, kind: str) -> Preset:
        if kind == "text":
            return Preset(self.cfg.text_position, self.cfg.text_offset_percent)
        return Preset(self.cfg.position, self.cfg.offset_percent)

    def enabled(self, kind: str) -> bool:
        return {"badge": self.cfg.badge, "toast": self.notice, "text": self.cfg.text}[kind]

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

    def screenshot_taken(self, area: Area = None, title: str | None = None) -> None:
        """Call after a successful capture of `area`; `title` is the captured window's."""
        if not self.supported:
            return
        self._sync_game(title)
        # A monitor was captured, but the game's window may be open and a better place.
        ask = title is None and self.cfg.badge and self.window_area is not None
        if area is not None and not (ask and self.game):
            self._last_area = area
        self.play_sound()
        if self.cfg.badge:
            self._wake()
            self._post(
                lambda root: self.bar.captured(root, area, title is not None), "update the bar"
            )
        if self.notice:
            self._post(lambda root: self._show_toast(root, area), "show the screenshot toast")

    def play_sound(self) -> None:
        if self.sound:
            try:
                shutter.play_shutter(self.volume)
            except Exception:
                log.warning("could not play the shutter sound", exc_info=True)

    def screen_checked(self) -> None:
        """Call after a look at the screen that is no screenshot for the coach."""
        if self.supported and self.cfg.badge and self.watch is None and not self.drawing_up:
            self._wake()
            self._post(lambda root: self.bar.note(root, "checked"), "update the bar")

    def _wake(self) -> None:
        """From the first use on, the bar is there."""
        if self.supported and self.cfg.badge:
            self._post(self.bar.start, "show the bar")

    def show_watching(
        self,
        area: Callable[[], Area] | None = None,
        title: Callable[[], str | None] | None = None,
        waiting: Callable[[], bool] | None = None,
    ) -> None:
        """Say so in the bar, until hide_watching. `area` is polled so it follows the captured
        window, `title` (that window's) so that its game's layout is used, and `waiting` is true
        while nothing is captured because the window is not open."""
        if not self.supported:
            return
        self.watch = Watch(
            area or (lambda: None), title or (lambda: None), waiting or (lambda: False)
        )
        self._sync_game()
        if self.cfg.badge:
            self._post(lambda root: self.bar.start(root, flash=True), "show the bar")

    def hide_watching(self) -> None:
        """Call when nothing is captured any more."""
        self.watch = None
        if self._host is not None:
            self._post(self.bar.update, "update the bar")

    def show_text(self, text: str, player_said: str = "") -> float | None:
        """Put `text` in the text pop-up, replacing what is there; empty text hides it. Both it
        and `player_said` (what the player had just said) are added to the chat history.
        Returns the seconds it stays up, or None if the pop-up is off or unsupported."""
        if not self.supported or not self.cfg.text:
            return None
        self._sync_game()
        self._wake()
        text = tidy(text)
        with self._chat_lock:
            self.chat.add(text, player_said)
            if not text:
                if self._host is not None:
                    self._post(self.chat_box.dismiss, "hide the text pop-up")
                return 0.0
            seconds = text_seconds(text)
            self._post(
                lambda root: self.chat_box.show(root, text, seconds), "show the text pop-up"
            )
        return seconds

    def show_chat(self, show: bool = True) -> bool | None:
        """Open the chat history, or with show=False take it (and the text) off the screen.
        None if the pop-up is off or unsupported, False if drag mode is in the way."""
        if not self.supported or not self.cfg.text:
            return None
        if not show:
            if self._host is not None:
                self._post(self.chat_box.dismiss, "close the chat")
            return True
        if self.moving_popups:
            return False
        self._sync_game()
        self._wake()
        self._post(self.chat_box.open_history, "open the chat history")
        return True

    def toggle_chat(self) -> bool | None:
        """Open the chat history, or close it if it is open; see show_chat."""
        return self.show_chat(not self.history_open)

    @property
    def known_games(self) -> set[str]:
        """Window titles of the game in use and of those with a layout of their own."""
        return {*self.layouts.games, *([self.game] if self.game else [])}

    def set_text_size(self, size: float | str) -> bool:
        """Set the text size of the text pop-up and chat history: points at 1080 lines (kept
        within 8 to 72), "bigger", "smaller", or "default" for the configured one. Returns False
        if it could not be remembered. Raises ValueError for anything else."""
        self._sync_game()
        word = size.strip().lower() if isinstance(size, str) else ""
        if word == "default":
            chosen = None
        elif word in _TEXT_STEPS:
            chosen = float(round(self.text_size * _TEXT_STEPS[word]))
        else:
            try:
                chosen = float(size)
            except (TypeError, ValueError):
                chosen = math.nan
            if isinstance(size, bool) or not math.isfinite(chosen):
                raise ValueError(f'use a number, "bigger", "smaller" or "default", not {size!r}')
        if chosen is not None:
            chosen = min(TEXT_SIZE_MAX, max(TEXT_SIZE_MIN, chosen))
        saved = self.layouts.change(lambda old: old._replace(text_size=chosen))
        self._wake()
        self._refresh("resize the text")
        return saved

    @property
    def history_open(self) -> bool:
        return self.chat_box.history_open

    def show_drawing(self, drawn: list[Shape], area: Rect, seconds: float) -> bool:
        """Draw over the screen rectangle `area` (shapes in pixels relative to it) for
        `seconds`, replacing what was drawn. False if drawing is off or unsupported."""
        if not self.supported or not self.cfg.drawing:
            return False
        self._wake()
        self._post(
            lambda root: self._draw_box.show(root, drawn, area, seconds), "draw on the screen"
        )
        return True

    def move_drawing(self, area: Rect) -> None:
        """What was drawn on is now at `area` (same size)."""
        if self._host is not None:
            self._post(lambda root: self._draw_box.move(root, area), "move the drawing")

    def hide_drawing(self) -> None:
        if self._host is not None:
            self._post(self._draw_box.hide, "clear the drawing")

    @property
    def drawing_up(self) -> bool:
        return self._draw_box.showing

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
        self._sync_game()  # not again until it ends, so every drop is saved for the same game
        self.moving_popups = True
        self._wake()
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
        """Move the pop-ups of `target` to a preset ("" keeps the current one; sizes stay), or
        with None back to the configured place and size. Without an offset, the same preset keeps its current one and
        another preset starts at the edge (the text pop-up keeps its configured distance from
        the same edge). Returns False if the choice could not be remembered. Raises ValueError
        for a bad value."""
        kinds = target_kinds(target)
        self._sync_game()
        if position is None:
            reset = dict.fromkeys(kinds)
            if "text" in kinds:
                reset["chat"] = None
            saved = self._update_places(reset, reset)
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
        self._wake()
        self._refresh("move the indicator")
        return saved

    def forget_game(self, title: str) -> tuple[str, bool]:
        """Drop a game's own layout; see GameLayouts.forget."""
        result = self.layouts.forget(title)
        self._refresh("use the shared layout")
        return result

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

    def _update_places(
        self,
        places: dict[str, Place | None],
        sizes: dict[str, Size | None] | None = None,
    ) -> bool:
        """Remember new places and sizes (None forgets one). Moving the text pop-up takes the
        history along again."""
        if "text" in places and "chat" not in places:
            places = {**places, "chat": None}


        def merge(old: Layout) -> Layout:
            merged = [{**old.places, **places}, {**old.sizes, **(sizes or {})}]
            return Layout(
                *({k: v for k, v in part.items() if v is not None} for part in merged),
                old.text_size,
            )

        return self.layouts.change(merge)

    def _refresh(self, what: str) -> None:
        if self._host is not None:
            self._post(self.reposition, what)

    def _sync_game(self, title: str | None = None) -> None:
        """Use the layout of the watched game, else of the window `title`, else of the known game
        that is in front. Not while the player is moving things."""
        if not self.supported or self.dragging:
            return
        try:
            watch = self.watch
            title = (watch and watch.title()) or title
            changed = self.layouts.use(title) if title else self.layouts.detect()
        except Exception:
            log.warning("could not tell which game this is", exc_info=True)
            return
        if changed:
            self._refresh("use the game's layout")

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
        """What is being captured; otherwise where the game is, or what was captured last."""
        watch = self.watch
        if watch is None:
            return self._last_area
        area = watch.area()
        if area is not None:
            self._last_area = area
        elif watch.waiting():
            return self._last_area
        return area

    def game_at(self, area: dict) -> None:
        """The game's window is here now: the pop-ups go along."""
        old = self._last_area
        self._last_area = area
        if old is None or any(old[k] != area[k] for k in ("left", "top", "width", "height")):
            self._refresh("follow the game")

    def _window(
        self, kind: str, build: Callable[[tkhost.ClickThroughWindow], None] | None = None
    ) -> tkhost.ClickThroughWindow:
        """The pop-up's window, built on first use."""
        win = self._wins.get(kind)
        if win is None:
            win = self._host.window(f"GameCoach {kind}", _BG, exclude_from_capture=True)
            if build is None:
                text = kind == "text"
                build = self.chat_box.build_text if text else getattr(self, f"_build_{kind}")
            build(win)
            win.map()
            self._wins[kind] = win
        return win

    _build_badge = staticmethod(notices.build_badge)
    _build_toast = staticmethod(notices.build_toast)
    _build_done = staticmethod(notices.build_done)

    def restack(self) -> None:
        """Everything of ours back in front of the game, in its fixed order."""
        self._host.restack()

    def reveal(self, win: tkhost.ClickThroughWindow, alpha: float) -> None:
        win.appear(alpha)
        self.restack()

    def drawing_changed(self, root: Any) -> None:
        """The drawing went up or away."""
        try:
            self.bar.drawing_changed()
        except Exception:
            log.warning("could not update the bar", exc_info=True)

    # What the ChatBox, ControlBar, SettingsPanel, DragMode and DrawBox need from here.

    window = _window
    sync_game = _sync_game

    @property
    def windows(self) -> dict[str, tkhost.ClickThroughWindow]:
        return self._wins

    @property
    def drags(self) -> dict[str, Draggable]:
        return self._drag_mode.drags

    @property
    def dragging(self) -> bool:
        return self.moving_popups or bool(self.drags)

    @property
    def follow_ms(self) -> int:
        return FOLLOW_MS

    @property
    def note_ms(self) -> int:
        return NOTE_MS

    @property
    def drag_timeout_ms(self) -> int:
        return DRAG_TIMEOUT_MS

    def area_rect(self, root: Any) -> Rect:
        return self._rect(root, self._current_area())

    def dodge(self, kind: str) -> int:
        """Extra distance that keeps the toast or text clear of the bar on the same preset, also
        while it is hidden, so that they do not jump."""
        badge_up = self.bar.on or "badge" in self.drags
        mine, badge = self.place_of(kind), self.place_of("badge")
        if kind == "badge" or not badge_up or "badge" not in self._wins:
            return 0
        if not isinstance(mine, Preset) or not isinstance(badge, Preset):
            return 0
        return self.bar.size[1] + _GAP if mine.position == badge.position else 0

    def place_popup(self, root: Any, kind: str) -> None:
        win = self._wins[kind]
        dragged = self.drags.get(kind)
        if kind == "toast" and not self.drags:
            area = self._rect(root, self._toast_area)
        else:
            area = self._rect(root, self._current_area())
        if kind in SCALED:
            room = area[2:]
            if dragged is not None and dragged.resizing:  # the top left corner stays put
                room = (area[0] + area[2] - win.rect[0], area[1] + area[3] - win.rect[1])
            moving = dragged is not None
            width, height = notices.fit(kind, win, self.size_of(kind) or 1.0, room, moving)
        else:
            width, height = self.chat_box.popup_size()
        if kind == "badge":
            self.bar.size = (width, height)
        if dragged is not None and dragged.dragging:  # the pointer decides where it is
            x, y = clamp(area, win.rect[0], win.rect[1], width, height)
        else:
            x, y = locate(self.place_of(kind), area, width, height, self.dodge(kind))
        win.place(x, y, width, height)
        if kind == "text":
            self.chat_box.place_buttons(root)
        elif kind == "badge":
            self.bar.place_button()

    def reposition(self, root: Any) -> None:
        """Lay out again whatever is on screen."""
        up = {
            "badge": self.bar.visible,
            "toast": self._toast_visible,
        }
        for kind in KINDS:  # the badge first: the others may dodge it
            if kind == "text":
                self.chat_box.reposition(root)
            elif kind in self._wins and (up.get(kind) or kind in self.drags):
                self.place_popup(root, kind)
        self.settings.reposition(root)

    def _destroy(self, root: Any, host: tkhost.TkHost) -> None:
        self.chat_box.stay_closed()
        self._drag_mode.end(root)
        self.chat_box.finish_resize()
        for win in self._wins.values():
            host.discard(win)  # cancels its timers
        self._forget_windows()

    # --- UI thread: screenshot toast -------------------------------------------------------

    def _show_toast(self, root: Any, area: Area) -> None:
        toast = self._window("toast")
        for job in self._toast_jobs:
            toast.after_cancel(job)
        self._toast_area = area
        self._toast_visible = True
        label = toast.widgets["label"]
        label.configure(bg=_FLASH_BG, fg=_FLASH_FG)
        self.place_popup(root, "toast")
        self.reveal(toast, _TOAST_ALPHA)
        self._toast_jobs = [
            toast.after(FLASH_MS, lambda: label.configure(bg=_BG, fg=_FG)),
            toast.after(TOAST_MS, self._hide_toast),
        ]

    def _hide_toast(self) -> None:
        self._toast_jobs = []
        self._toast_visible = False
        if "toast" in self._wins and "toast" not in self.drags:
            self._wins["toast"].hide()

    # --- UI thread: drag mode (see dragmode.py) ----------------------------------------------

    def _begin_drag(self, root: Any, kinds: tuple[str, ...]) -> None:
        self._drag_mode.begin(root, kinds)

    def _end_drag(self, root: Any) -> None:
        self._drag_mode.end(root)

    def show_sample(self, root: Any, kind: str) -> None:
        if kind == "badge":
            self.bar.update(root)
        elif kind == "toast":
            notices.dress_toast(self._wins[kind], True)
            self.place_popup(root, kind)
            self._wins[kind].appear(_TOAST_ALPHA)
        else:
            self.chat_box.render_text(root)
            self._wins[kind].appear(_TEXT_ALPHA)

    def end_sample(self, root: Any, kind: str) -> None:
        """Back to how the pop-up looks outside drag mode, hidden unless something is up."""
        if kind == "badge":
            self.bar.update(root)
        elif kind == "toast":
            notices.dress_toast(self._wins[kind], False)
            if not self._toast_visible:
                self._wins[kind].hide()
        else:
            self.chat_box.end_drag(root)
