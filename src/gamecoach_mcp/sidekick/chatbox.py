"""The coach's text pop-up and the chat history that opens from it. UI thread only.

Three states: hidden; compact (the coach's latest words, click-through, with a history button and
a close button that are small windows of their own); and history (a panel that takes the mouse,
under the same two buttons plus one for drag mode and one for the settings). Whatever goes wrong, no invisible window is left taking clicks.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import time
import tkinter as tk
from collections.abc import Callable, Iterator
from typing import Any

from . import notices, textfit, theme
from .chatlog import ChatLog
from .chatpanel import Panel
from .drag import Grip, grip_side, show_grip
from .placement import Box, clamp, drag_size, locate, to_box, to_custom

log = logging.getLogger("gamecoach.output")

TEXT_LEAD_SECONDS = 30.0
"""Added because the player is busy playing, and a separate voice starts some seconds later. The
close button removes the text sooner."""
TEXT_CHARS_PER_SECOND = 10
TEXT_MIN_SECONDS, TEXT_MAX_SECONDS = 4.0, 180.0
_PANEL_HEIGHT_FRACTION = 0.6
"""The most of the captured height the history covers, unless the player resized it."""
_PANEL_TEXT_SHARE = 0.8
"""History text is a little smaller than the pop-up's."""
_BUTTON_GAP = 3
CLICK_GUARD_SECONDS = 0.4
"""The panel opens under the pointer: the second half of a double-click is not meant for it."""

SAMPLE_TEXT = (
    "Drag me. This is the coach's text pop-up: what the coach says appears here, wrapped over "
    "a few lines when it is long."
)
_BUTTONS = {
    "close": (notices.CLOSE_MARK, theme.CLOSE_BG),
    "history": (notices.CHAT_MARK, theme.BUTTON_BG),
    "move": (notices.MOVE_MARK, theme.BUTTON_BG),
    "gear": (notices.GEAR_MARK, theme.BUTTON_BG),
}
"""From the right edge to the left. The last two are only on the history."""


def text_seconds(text: str) -> float:
    """How long the text pop-up stays: reading (or speaking) time, within limits."""
    reading = max(TEXT_MIN_SECONDS, len(text) / TEXT_CHARS_PER_SECOND)
    return min(TEXT_MAX_SECONDS, TEXT_LEAD_SECONDS + reading)


class ChatBox:
    """`ui` is the Indicator that owns the windows, places and drag mode."""

    def __init__(self, ui: Any, chat: ChatLog) -> None:
        self.ui = ui
        self.chat = chat
        self.forget()

    def forget(self) -> None:
        """Reset the window state (the windows are gone). The messages stay."""
        self.text = ""  # what the compact pop-up is showing
        self.history_open = False
        self.panel = Panel()
        self._opened = 0.0
        self.expiry: tuple[Any, Any] | None = None  # (window, timer)
        self.raiser: tuple[Any, Any] | None = None
        self._reopen = False  # the history comes back when drag mode ends
        self.grip: Grip | None = None  # the history panel's resize grip
        self._box = (1, 1)  # the most the text pop-up may take, as last rendered

    # --- changes of state --------------------------------------------------------------------

    def show(self, root: Any, text: str, seconds: float) -> None:
        """The coach said `text` (already added to the chat)."""
        with self._safely():
            self.text = text
            if self.history_open:
                self._render_history(root)
            else:
                self._show_compact(root, seconds)

    def open_history(self, root: Any, resume: bool = False) -> None:
        """`resume` keeps the reading position; otherwise it starts at the newest message."""
        if self.ui.dragging or self.history_open:
            return
        with self._safely():
            self._cancel_timers()
            if not resume:
                self.panel.reset()
            win = self.ui.window("chat", notices.build_canvas)
            self.history_open = True
            self._opened = time.monotonic()
            if "text" in self.ui.windows:
                self.ui.windows["text"].hide()
            self._render_history(root)
            win.appear(theme.BUTTON_ALPHA)
            win.set_mouse(
                press=lambda x, y: self._pressed(x, y),
                motion=lambda x, y: self._motion(x, y),
                release=lambda x, y: self._released(root, x, y),
                wheel=lambda delta: self._wheeled(delta),
            )
            self.grip = Grip(
                win,
                lambda: grip_side(self.ui.area_rect(root)[3]),
                self.panel.hold,
                lambda *pull: self._resize_panel(root, *pull),
                lambda: self._save_panel(root),
            )
            self._show_buttons(root)
            self._keep_up(win)
            self.ui.bar.refresh(root)

    def collapse(self, root: Any) -> None:
        """From the history back to the compact pop-up."""
        if not self.history_open:
            return
        with self._safely():
            self._close_panel()
            latest = self.chat.latest_coach()
            if latest:
                self.text = latest
                self._show_compact(root, text_seconds(latest))
            else:
                self.dismiss(root)

    def toggle(self, root: Any) -> None:
        if self.history_open:
            self.collapse(root)
        else:
            self.open_history(root)

    def dismiss(self, root: Any) -> None:
        """Take everything off the screen (in drag mode: back to the sample)."""
        with self._safely():
            self._reopen = False
            self._cancel_timers()
            self.hide_buttons()
            self._close_panel()
            self.text = ""
            if "text" in self.ui.drags:
                self.render_text(root)
            elif "text" in self.ui.windows:
                self.ui.windows["text"].hide()

    def begin_drag(self, root: Any) -> None:
        """Drag mode moves the compact pop-up and has its own way out."""
        reopen = self._reopen and self.history_open
        self.collapse(root)
        self.hide_buttons()
        self._reopen = reopen

    def move_from_here(self, root: Any) -> None:
        """The player asked for drag mode with a button: an open history comes back after it."""
        self._reopen = self.history_open
        if not self.ui.start_drag():
            self._reopen = False

    def stay_closed(self) -> None:
        self._reopen = False

    def after_drag(self, root: Any) -> None:
        reopen, self._reopen = self._reopen, False
        if reopen:
            try:
                self.open_history(root, resume=True)
            except Exception:
                log.warning("could not open the chat again", exc_info=True)

    def end_drag(self, root: Any) -> None:
        if self.text:
            self.render_text(root)
            self._show_buttons(root)
        else:
            self.ui.windows["text"].hide()

    def reposition(self, root: Any) -> None:
        if self.history_open:
            with self._safely():
                self._render_history(root)
        elif "text" in self.ui.drags or (self.text and "text" in self.ui.windows):
            with self._safely():
                self.render_text(root)

    @contextlib.contextmanager
    def _safely(self) -> Iterator[None]:
        try:
            yield
        except Exception:
            self._abort()
            raise

    def _abort(self) -> None:
        """Something failed half way: hide it all rather than leave it taking clicks."""
        steps: list[Callable[[], Any]] = [self._cancel_timers, self._drop_resize]
        for name in (*_BUTTONS, "chat", "text"):
            win = self.ui.windows.get(name)
            if win is None or name in self.ui.drags:
                continue
            steps += [win.set_mouse, win.hide]
        for step in steps:
            try:
                step()
            except Exception:
                log.warning("could not clean up the chat pop-up", exc_info=True)
        self.history_open = False
        self.text = ""
        self.ui.settings.close()

    # --- timers ------------------------------------------------------------------------------

    def _cancel_timers(self) -> None:
        for timer in (self.expiry, self.raiser):
            if timer is not None:
                timer[0].after_cancel(timer[1])
        self.expiry = self.raiser = None

    def _keep_up(self, win: Any) -> None:
        """A game can put itself in front, for example when it is clicked."""

        def raise_all() -> None:
            self.ui.restack()
            self.raiser = (win, win.after(self.ui.follow_ms, raise_all))

        self.raiser = (win, win.after(self.ui.follow_ms, raise_all))
        self.ui.restack()

    # --- the compact pop-up ------------------------------------------------------------------

    def _show_compact(self, root: Any, seconds: float) -> None:
        win = self.ui.window("text", self.build_text)
        self._cancel_timers()
        self.render_text(root)
        win.appear(theme.TEXT_ALPHA)
        self._show_buttons(root)
        self.expiry = (win, win.after(round(seconds * 1000), lambda: self._expire(root)))
        self._keep_up(win)

    def _expire(self, root: Any) -> None:
        reopen = self._reopen
        self.dismiss(root)
        self._reopen = reopen  # only the time ran out, in drag mode

    def build_text(self, win: Any) -> None:
        label = tk.Label(
            win.top, text="", fg=theme.FG, bg=theme.BG, justify="center", highlightthickness=3,
            borderwidth=0,
        )
        label.pack(expand=True, fill="both")
        # Never shown: the text is measured on it, so trial cuts do not flicker on screen.
        ruler = tk.Label(win.top, text="", justify="center", highlightthickness=3, borderwidth=0)
        win.widgets.update(label=label, ruler=ruler)

    def render_text(self, root: Any) -> None:
        """Fill the text pop-up, sized for the captured area and cut to fit it, and place it."""
        win = self.ui.window("text", self.build_text)
        label, ruler = win.widgets["label"], win.widgets["ruler"]
        _, _, area_w, area_h = self.ui.area_rect(root)
        pixels = self._pixels(area_h)
        side = self._side(area_h)
        padx = self._padx(side)
        width, height, wrap = textfit.text_box(
            area_w, area_h, pixels, padx, self.ui.size_of("text")
        )
        border = theme.DRAG if "text" in self.ui.drags else theme.BG
        look = {
            "font": ("Segoe UI", -pixels, "bold"),  # negative: pixels, whatever the scaling
            "wraplength": wrap,
            "padx": padx,
            "pady": round(pixels * 0.4),
        }
        ruler.configure(**look)
        label.configure(**look, highlightbackground=border, highlightcolor=border)
        shown, height = textfit.fit_text(
            win, ruler, self.text or SAMPLE_TEXT, height, side + 2 * _BUTTON_GAP
        )
        label.configure(text=shown)
        self._box = (width, min(height, area_h))
        self.ui.place_popup(root, "text")

    def popup_size(self) -> tuple[int, int]:
        """The text pop-up's window: the whole box in drag mode, so the player sees what they
        set, and otherwise only what the words need."""
        if "text" in self.ui.drags:
            return self._box
        win = self.ui.windows["text"]
        width, height = win.size(win.widgets["label"])
        if self.ui.size_of("text") is None:
            return width, height
        return min(width, self._box[0]), min(height, self._box[1])

    def min_text_size(self, area_h: int) -> tuple[int, int]:
        """The smallest box the text pop-up can be pulled to: the buttons and one line."""
        win = self.ui.windows["text"]
        side, pixels = self._side(area_h), self._pixels(area_h)
        width = textfit.min_width(pixels, self._padx(side))
        ruler = win.widgets["ruler"]
        ruler.configure(text="Ag")
        return width, max(win.size(ruler)[1], side + 2 * _BUTTON_GAP)

    @staticmethod
    def _padx(side: int) -> int:
        """Space left and right of the words, which leaves the corner free for the buttons."""
        return 2 * (side + _BUTTON_GAP)

    def _pixels(self, area_h: int) -> int:
        return max(12, round(self.ui.text_size * 4 / 3 * area_h / 1080))

    # --- the history panel -------------------------------------------------------------------

    def _panel_metrics(self, area_h: int) -> tuple[int, int, int]:
        """Text pixels, header and footer height, and grip side."""
        pixels = max(12, round(self._pixels(area_h) * _PANEL_TEXT_SHARE))
        return pixels, self._side(area_h) + 2 * _BUTTON_GAP, grip_side(area_h)

    def _render_history(self, root: Any) -> None:
        win = self.ui.windows["chat"]
        canvas = win.widgets["canvas"]
        area = self.ui.area_rect(root)
        _, _, area_w, area_h = area
        pixels, bar, corner = self._panel_metrics(area_h)
        chosen: Box | None = self.ui.size_of("chat")
        if chosen is None:
            width, fixed = max(1, int(area_w * textfit.WIDTH_FRACTION)), None
        else:
            low_w, low_h = textfit.min_panel(pixels, bar, corner)
            width = max(min(low_w, area_w), min(area_w, round(chosen.width * area_w)))
            fixed = max(min(low_h, area_h), min(area_h, round(chosen.height * area_h)))
        height = self.panel.layout(
            canvas,
            self.chat.messages(),
            width,
            int(area_h * _PANEL_HEIGHT_FRACTION),
            pixels,
            bar,
            corner,
            fixed,
        )
        self.panel.draw(canvas)
        if self.grip is not None and self.grip.held:  # the top left corner stays put
            x, y = clamp(area, win.rect[0], win.rect[1], width, height)
        else:
            own = self.ui.place_of("chat") != self.ui.place_of("text")
            extra = 0 if own else self.ui.dodge("text")
            x, y = locate(self.ui.place_of("chat"), area, width, height, extra)
        win.place(x, y, width, height)
        show_grip(win, corner)
        self._place_buttons(root)

    def _resize_panel(self, root: Any, width: int, height: int, dx: int, dy: int) -> None:
        with self._safely():
            win = self.ui.windows["chat"]
            area = self.ui.area_rect(root)
            left, top, area_w, area_h = area
            pixels, bar, corner = self._panel_metrics(area_h)
            x, y = win.rect[:2]
            size = drag_size(
                (width, height),
                (dx, dy),
                textfit.min_panel(pixels, bar, corner),
                (left + area_w - x, top + area_h - y),
            )
            box = to_box(area, *size)
            if box != self.ui.pending.get("chat"):
                self.ui.pending["chat"] = box
                self._render_history(root)

    def _save_panel(self, root: Any) -> None:
        """Remember the size, and where it is so that the top left corner stays there."""
        box = self.ui.pending.get("chat")
        if box is None:
            return
        try:
            area = self.ui.area_rect(root)
            spot = to_custom(area, *self.ui.windows["chat"].rect)
            self.ui._update_places({"chat": spot}, {"chat": box})
        finally:
            self.ui.pending.pop("chat", None)

    def finish_resize(self) -> None:
        """The history is going away: keep the size it had reached."""
        if self.grip is None:
            return
        try:
            self.grip.finish()
        except Exception:
            log.warning("could not save the chat history's size", exc_info=True)
        self.panel.release_hold()

    def _drop_resize(self) -> None:
        """After a failure: forget a half-done resize."""
        if self.grip is not None:
            self.grip.cancel()
        self.ui.pending.pop("chat", None)
        self.panel.release_hold()

    def _just_opened(self) -> bool:
        return time.monotonic() - self._opened < CLICK_GUARD_SECONDS

    def _pressed(self, x_root: int, y_root: int) -> None:
        if not self.history_open or self._just_opened():
            return
        with self._safely():
            if self.grip.press(x_root, y_root):
                return
        self._moved(x_root, y_root, self.panel.grab)

    def _motion(self, x_root: int, y_root: int) -> None:
        if self.grip is not None and self.grip.held:
            self.grip.motion(x_root, y_root)
        else:
            self._moved(x_root, y_root, lambda _, y: self.panel.drag(y))

    def _released(self, root: Any, x_root: int, y_root: int) -> None:
        if self.grip is not None and self.grip.held:
            try:
                self.grip.release(x_root, y_root)
            finally:
                self.panel.release_hold()
        else:
            self._clicked(root, x_root, y_root)

    def _moved(self, x_root: int, y_root: int, act: Callable[[int, int], bool]) -> None:
        """A press or a move with the button down; only the scroll bar reacts to these."""
        if not self.history_open or self._just_opened():
            return
        with self._safely():
            win = self.ui.windows["chat"]
            left, top = win.origin()
            if act(x_root - left, y_root - top):
                self.panel.draw(win.widgets["canvas"])
                win.top.update_idletasks()  # Tk is not idle while the mouse moves

    def _clicked(self, root: Any, x_root: int, y_root: int) -> None:
        if not self.history_open or self.panel.drop() or self._just_opened():
            return
        with self._safely():
            win = self.ui.windows["chat"]
            left, top = win.origin()
            if self.panel.click(x_root - left, y_root - top):
                self.panel.draw(win.widgets["canvas"])

    def _wheeled(self, delta: int) -> None:
        if not self.history_open:
            return
        with self._safely():
            self.panel.wheel(delta)
            self.panel.draw(self.ui.windows["chat"].widgets["canvas"])

    def _close_panel(self) -> None:
        was_open = self.history_open
        if was_open:
            self._cancel_timers()
            self.finish_resize()
        self.history_open = False
        win = self.ui.windows.get("chat")
        if win is not None:
            try:
                win.set_mouse()  # an invisible window must not take clicks
            finally:
                win.hide()
        if was_open:
            self._hide("move", "gear")
            self.ui.settings.close()  # it belongs to the history's gear
            self.ui.bar.refresh()

    # --- the buttons: windows of their own, so the text around them stays click-through ------

    def _side(self, area_h: int) -> int:
        return max(24, round(self.ui.text_size * 2 * area_h / 1080))

    def _show_buttons(self, root: Any) -> None:
        if "text" in self.ui.drags:  # drag mode has its own way out
            return
        actions = {"history": lambda: self.toggle(root), "close": lambda: self.dismiss(root)}
        if self.history_open:
            actions |= {
                "move": lambda: self._just_opened() or self.move_from_here(root),
                "gear": lambda: self._just_opened() or self.ui.settings.toggle(root),
            }
        for name in actions:
            self.ui.window(name, functools.partial(notices.build_button, *_BUTTONS[name]))
        self._place_buttons(root)
        for name, action in actions.items():
            button = self.ui.windows[name]
            button.appear(theme.BUTTON_ALPHA)
            button.set_mouse(release=lambda x, y, action=action: action(), cursor="hand2")

    def _place_buttons(self, root: Any) -> None:
        """In the top right corner of what is showing: the history button left of the X, which
        keeps both in the same spot on the pop-up and the history, and then the others."""
        anchor = self.ui.windows.get("chat" if self.history_open else "text")
        if anchor is None:
            return
        x, y, width, _ = anchor.rect
        _, _, _, area_h = self.ui.area_rect(root)
        side = self._side(area_h)
        right = x + width
        for name in _BUTTONS:
            right -= side + _BUTTON_GAP
            button = self.ui.windows.get(name)
            if button is not None:
                notices.place_button(button, right, y + _BUTTON_GAP, side)

    def place_buttons(self, root: Any) -> None:
        """The text pop-up moved."""
        if not self.history_open:
            self._place_buttons(root)

    def hide_buttons(self) -> None:
        self._hide(*_BUTTONS)

    def _hide(self, *names: str) -> None:
        for name in names:
            button = self.ui.windows.get(name)
            if button is not None:
                try:
                    button.set_mouse()  # an invisible window must not take clicks
                finally:
                    button.hide()
