"""The settings panel, opened by the gear on the chat history. UI thread only.

One canvas, like the history, so nothing in it can take the keyboard focus. Its text has a size of
its own and it stays where it opened, so that the buttons do not move away under the pointer when a
setting changes the other pop-ups.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any, NamedTuple

from . import chatbox, notices, theme
from .config import TEXT_SIZE_MAX, TEXT_SIZE_MIN
from .placement import beside, clamp

log = logging.getLogger("gamecoach.output")

_FONT = "Segoe UI"
_WIDTH = 21
"""In multiples of the font's pixel size, like the row height."""
_ROW = 2.1
TITLE, UNSAVED = "Settings", "Not saved: lasts until a restart"
_VOLUME_STEPS = 10

Box = tuple[int, int, int, int]


class Row(NamedTuple):
    name: str
    label: str
    value: str | None = None
    """What is set now; None for a plain button."""
    less: bool = False
    """It has a button for less, which would do something. None of both: an on/off switch."""
    more: bool = False
    on: bool | None = None
    """For a switch."""


class SettingsPanel:
    """`ui` is the Indicator that owns the windows and applies the choices."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.forget()

    def forget(self) -> None:
        """Reset the window state (the window is gone)."""
        self.open = False
        self.unsaved = False
        self._confirming = False  # one more click puts the pop-ups back
        self._regions: dict[str, Box] = {}
        self._pressed: str | None = None
        self._opened = 0.0
        self._area: tuple = ()  # the game's rectangle it was placed in
        self._raiser: Any = None

    # --- opening and closing -----------------------------------------------------------------

    def toggle(self, root: Any) -> None:
        if self.open:
            self.close()
        else:
            self.show(root)

    def show(self, root: Any) -> None:
        if self.open or self.ui.dragging:
            return
        try:
            win = self.ui.window("settings", notices.build_canvas)
            self.open = True
            self._confirming = self.unsaved = False
            self._pressed, self._area = None, ()
            self._opened = time.monotonic()
            self._render(root)
            win.set_mouse(
                press=self._press,
                release=lambda x, y: self._release(root, x, y),
            )
            self.ui.reveal(win, theme.BUTTON_ALPHA)
            self._keep_up(win)
            self.ui.bar.refresh()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        """Never raises, and never leaves the window taking clicks."""
        was_open, self.open = self.open, False
        win = self.ui.windows.get("settings")
        if win is None or not (was_open or win.interactive):
            return
        if self._raiser is not None:
            win.after_cancel(self._raiser)
            self._raiser = None
        for step in (win.set_mouse, win.hide, self.ui.bar.refresh):
            try:
                step()
            except Exception:
                log.warning("could not clean up the settings", exc_info=True)

    def reposition(self, root: Any) -> None:
        """Something changed: show the current values, inside the game."""
        if self.open:
            try:
                self._render(root)
            except Exception:
                self.close()
                raise

    def _keep_up(self, win: Any) -> None:
        """A game can put itself in front, for example when it is clicked."""

        def raise_again() -> None:
            self.ui.restack()
            self._raiser = win.after(self.ui.follow_ms, raise_again)

        self._raiser = win.after(self.ui.follow_ms, raise_again)

    # --- what is in it -----------------------------------------------------------------------

    def rows(self) -> list[Row]:
        ui, rows = self.ui, []
        if ui.cfg.text:
            size = ui.text_size
            rows.append(
                Row("text", "Text size", f"{size:g}", size > TEXT_SIZE_MIN, size < TEXT_SIZE_MAX)
            )
        rows += [
            Row("sound", "Shutter sound", _on_off(ui.sound), on=ui.sound),
            Row("volume", "Volume", f"{ui.volume * 100:.0f}%", ui.volume > 0, ui.volume < 1),
            Row("notice", "Screenshot notice", _on_off(ui.notice), on=ui.notice),
        ]
        if ui.cfg.drawing:
            rows.append(Row("clear", "Clear the drawing"))
        if any(ui.enabled(kind) for kind in ("badge", "toast", "text")):
            rows.append(Row("move", "Move and resize the pop-ups"))
            usual = "Default places for this game" if ui.game else "Default places"
            sure = "Click again to lose your places"
            rows.append(Row("reset", sure if self._confirming else usual))
        return rows

    def _act(self, root: Any, name: str) -> None:
        ui, saved = self.ui, None
        confirmed, self._confirming = self._confirming, False
        if name == "close":
            self.close()
        elif name in ("text-", "text+"):
            saved = ui.set_text_size("smaller" if name == "text-" else "bigger")
        elif name == "sound":
            saved = ui.choose(sound=not ui.sound)
            ui.play_sound()
        elif name in ("volume-", "volume+"):
            saved = ui.choose(volume=_step(ui.volume, 1 if name == "volume+" else -1))
            ui.play_sound()  # to hear what was chosen
        elif name == "notice":
            saved = ui.choose(notice=not ui.notice)
        elif name == "clear":
            ui.clear_drawing()
        elif name == "move":
            ui.chat_box.move_from_here(root)
        elif name == "reset" and not confirmed:
            self._confirming = True
        elif name == "reset":
            saved = ui.set_position(None, target="all")
        if saved is not None:
            self.unsaved = not saved

    # --- the mouse ---------------------------------------------------------------------------

    def _at(self, x_root: int, y_root: int) -> str | None:
        left, top = self.ui.windows["settings"].origin()
        x, y = x_root - left, y_root - top
        for name, (x1, y1, x2, y2) in self._regions.items():
            if x1 <= x < x2 and y1 <= y < y2:
                return name
        return None

    def _press(self, x: int, y: int) -> None:
        # It may open under the pointer: the rest of a double-click is not meant for it.
        early = time.monotonic() - self._opened < chatbox.CLICK_GUARD_SECONDS
        self._pressed = None if early or not self.open else self._at(x, y)

    def _release(self, root: Any, x: int, y: int) -> None:
        """Only a whole click on one button counts."""
        pressed, self._pressed = self._pressed, None
        if not self.open or pressed is None or self._at(x, y) != pressed:
            return
        try:
            self._act(root, pressed)
        except Exception:
            self.close()
            raise
        self.reposition(root)

    def region(self, name: str) -> Box | None:
        """Where a button was drawn: left, top, right, bottom."""
        return self._regions.get(name)

    # --- drawing -----------------------------------------------------------------------------

    def _render(self, root: Any) -> None:
        win = self.ui.windows["settings"]
        rows = self.rows()
        area = self.ui.area_rect(root)
        pixels = min(
            max(13, round(20 * area[3] / 1080)),
            int(area[2] / _WIDTH),
            int(area[3] / (_ROW * (len(rows) + 1) + 1)),
        )
        pixels = max(6, pixels)  # a window too small for it in any case
        line = round(pixels * _ROW)
        width, height = pixels * _WIDTH, line * (len(rows) + 1) + pixels
        self._draw(win.widgets["canvas"], rows, pixels, line, width, height)
        if area != self._area:
            self._area = area
            x, y = self._spot(root, area, width, height)
        else:
            x, y = clamp(area, *win.rect[:2], width, height)
        win.place(x, y, width, height)

    def _spot(self, root: Any, area: Box, width: int, height: int) -> tuple[int, int]:
        ui = self.ui
        bar = ui.windows["badge"].rect if ui.bar.visible else None
        if ui.history_open:
            below = ui.windows["gear"].rect[3] + 6 if "gear" in ui.windows else 0
            return beside(
                area, ui.windows["chat"].rect, width, height, [bar] if bar else [], below
            )
        if bar:
            return beside(area, bar, width, height)
        return clamp(
            area, area[0] + (area[2] - width) // 2, area[1] + (area[3] - height) // 2, width, height
        )

    def _draw(
        self, canvas: Any, rows: list[Row], pixels: int, line: int, width: int, height: int
    ) -> None:
        body, small = (_FONT, -pixels), (_FONT, -max(6, round(pixels * 0.8)), "bold")
        pad, side = round(pixels * 0.6), line - 6
        self._regions = {}
        canvas.delete("all")
        canvas.configure(width=width, height=height)

        def text(x: int, y: int, words: str, font: tuple, fill: str, anchor: str) -> None:
            canvas.create_text(x, y, text=words, font=font, fill=fill, anchor=anchor)

        def button(name: str, box: Box, words: str, fill: str, color: str = theme.FG) -> None:
            self._regions[name] = box
            canvas.create_rectangle(*box, fill=fill, outline="")
            text((box[0] + box[2]) // 2, (box[1] + box[3]) // 2, words, body, color, "center")

        title, color = (UNSAVED, theme.DRAG) if self.unsaved else (TITLE, theme.MUTED)
        text(pad, line // 2 + 2, title, small, color, "w")
        right = width - pad
        button(
            "close", (width - side - 4, 4, width - 4, 4 + side), notices.CLOSE_MARK, theme.CLOSE_BG
        )
        for i, row in enumerate(rows, start=1):
            top = line * i + pixels // 2
            bottom, middle = top + side, top + side // 2
            if row.value is None:
                warn = row.name == "reset" and self._confirming
                fill = theme.CLOSE_BG if warn else theme.BUTTON_BG
                button(row.name, (pad, top, right, bottom), row.label, fill)
                continue
            text(pad, middle, row.label, body, theme.FG, "w")
            left = right - 2 * side - pixels * 3
            if row.on is not None:
                fill = theme.PLAYER_BG if row.on else theme.BUTTON_BG
                button(row.name, (left, top, right, bottom), row.value, fill)
                continue
            for sign, mark, x, usable in (
                ("-", "\u2212", left, row.less),
                ("+", "+", right - side, row.more),
            ):
                ink = theme.FG if usable else theme.EDGE
                button(row.name + sign, (x, top, x + side, bottom), mark, theme.BUTTON_BG, ink)
            text((left + right) // 2, middle, row.value, body, theme.FG, "center")
        canvas.create_rectangle(1, 1, width - 1, height - 1, outline=theme.EDGE, width=2)


def _on_off(value: bool) -> str:
    return "On" if value else "Off"


def _step(volume: float, direction: int) -> float:
    """The next tenth up or down, from wherever it is."""
    steps = volume * _VOLUME_STEPS
    steps = math.floor(steps + 1e-6) + 1 if direction > 0 else math.ceil(steps - 1e-6) - 1
    return min(_VOLUME_STEPS, max(0, steps)) / _VOLUME_STEPS
