"""The window the coach draws on, over the game. UI thread only.

One click-through window, only as large as what is drawn. Everything in it that is the key colour
is transparent. It is left out of screen captures and stays under the coach's other pop-ups.
"""

from __future__ import annotations

import logging
import tkinter as tk
from typing import Any

from . import shapes
from .placement import Rect

log = logging.getLogger("gamecoach.output")

KEY = "#010203"
"""Pixels of exactly this colour are see-through."""
_ALPHA = 0.96
"""Below 1, so Tk keeps the window layered, which click-through needs."""
_FONT = "Segoe UI"


class DrawBox:
    """`ui` is the Indicator that owns the window."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.forget()

    def forget(self) -> None:
        """Reset the window state (the window is gone)."""
        self._offset = (0, 0)  # the window's corner inside the drawn-on area
        self._size = (1, 1)
        self._jobs: dict[str, Any] = {}

    def show(
        self, root: Any, drawn: list[shapes.Shape], area: Rect, seconds: float
    ) -> None:
        """Draw `drawn` (screen pixels relative to `area`) and keep it for `seconds`."""
        win = self.ui.window("drawing", self._build)
        try:
            self._cancel(win)
            self._render(win, drawn, area)
            self.ui.reveal(win, _ALPHA)
            self._jobs["expire"] = win.after(
                round(seconds * 1000), lambda: self.hide(root)
            )
            self._keep_up(win)
            self.ui.drawing_changed(root)
        except Exception:
            self.hide(root)  # never leave a half-drawn picture over the game
            raise

    def move(self, root: Any, area: Rect) -> None:
        """The game window moved: take the drawing along."""
        win = self.ui.windows.get("drawing")
        if win is not None and self._jobs:
            (x, y), (width, height) = self._offset, self._size
            win.place(area[0] + x, area[1] + y, width, height)

    def hide(self, root: Any) -> None:
        win = self.ui.windows.get("drawing")
        if win is None:
            return
        self._cancel(win)
        win.hide()
        canvas = win.widgets.get("canvas")
        if canvas is not None:
            canvas.delete("all")
        self.ui.drawing_changed(root)

    @property
    def showing(self) -> bool:
        return bool(self._jobs)

    def _cancel(self, win: Any) -> None:
        for job in self._jobs.values():
            win.after_cancel(job)
        self._jobs = {}

    def _keep_up(self, win: Any) -> None:
        """A game can put itself in front, for example when it is clicked."""

        def raise_again() -> None:
            self.ui.restack()
            self._jobs["raise"] = win.after(self.ui.follow_ms, raise_again)

        self._jobs["raise"] = win.after(self.ui.follow_ms, raise_again)

    @staticmethod
    def _build(win: Any) -> None:
        win.top.configure(bg=KEY)
        win.top.attributes("-transparentcolor", KEY)
        canvas = tk.Canvas(win.top, bg=KEY, highlightthickness=0, borderwidth=0, takefocus=0)
        canvas.pack()
        win.widgets["canvas"] = canvas

    def _render(self, win: Any, drawn: list[shapes.Shape], area: Rect) -> None:
        canvas = win.widgets["canvas"]
        canvas.delete("all")
        left, top, area_w, area_h = area

        def font(pixels: int) -> tuple[str, int, str]:
            return (_FONT, -pixels, "bold")  # negative: pixels, whatever the scaling

        def measure(text: str, pixels: int) -> tuple[int, int]:
            item = canvas.create_text(0, 0, text=text, font=font(pixels), anchor="nw", width=area_w)
            x1, y1, x2, y2 = canvas.bbox(item)
            canvas.delete(item)
            return x2 - x1, y2 - y1

        layout = shapes.plan(drawn, area_w, area_h, measure)
        x1, y1, x2, y2 = shapes.bounds(layout, area_w, area_h)
        self._offset, self._size = (x1, y1), (x2 - x1, y2 - y1)
        canvas.configure(width=x2 - x1, height=y2 - y1)

        def moved(coords: tuple[float, ...]) -> list[float]:
            return [round(v - (x1 if i % 2 == 0 else y1)) for i, v in enumerate(coords)]

        for dark in (True, False):
            width = layout.line + (2 * layout.edge if dark else 0)
            for stroke in layout.strokes:
                color = shapes.OUTLINE if dark else shapes.COLORS[stroke.color]
                coords = moved(stroke.coords)
                if stroke.kind == "line":
                    canvas.create_line(
                        *coords, fill=color, width=width, capstyle="round", joinstyle="round"
                    )
                elif stroke.kind == "head":
                    canvas.create_polygon(
                        *coords,
                        fill=color,
                        outline=color,
                        width=2 * layout.edge if dark else 1,
                        joinstyle="round",
                    )
                elif stroke.kind == "rect":
                    canvas.create_rectangle(*coords, outline=color, width=width)
                else:
                    canvas.create_oval(*coords, outline=color, width=width)
        for label in layout.labels:
            # A solid background: text smoothed against the key colour would get a fringe.
            x, y = moved((label.x, label.y))
            canvas.create_rectangle(
                x, y, x + label.width, y + label.height, fill=shapes.LABEL_BG, outline=""
            )
            canvas.create_text(
                x + layout.padding,
                y + layout.padding,
                text=label.text,
                font=font(layout.font),
                fill=shapes.COLORS[label.color],
                anchor="nw",
                width=area_w,
            )
        win.place(left + x1, top + y1, x2 - x1, y2 - y1)
