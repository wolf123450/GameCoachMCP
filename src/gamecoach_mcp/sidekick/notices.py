"""What the watching badge, the screenshot notice and the Done button look like, at any scale.
UI thread only."""

from __future__ import annotations

import tkinter as tk
from typing import Any

from . import theme
from .placement import SCALE_MIN

BADGE_TEXT = "GameCoach is watching"
TOAST_TEXT = "GameCoach took a screenshot"
DRAG_HINT = " - drag me"
SAMPLE_BADGE = "Watching badge (sample)" + DRAG_HINT
DONE_TEXT = "Done moving pop-ups"

FLASH_BG, FLASH_FG = "#FFFFFF", "#111418"
DOT, DOT_DIM = "#FF3B30", "#8C2A25"
_FONT = "Segoe UI"
_BADGE_POINTS, _TOAST_POINTS, _DONE_POINTS = 16, 14, 16


def build_badge(win: Any) -> None:
    box = tk.Frame(win.top, bg=theme.BG, highlightbackground=DOT, highlightcolor=DOT)
    box.pack()
    dot = tk.Canvas(box, bg=theme.BG, highlightthickness=0)
    oval = dot.create_oval(0, 0, 1, 1, fill=DOT, outline="")
    dot.pack(side="left")
    text = tk.Label(box, text=BADGE_TEXT, fg=theme.FG, bg=theme.BG)
    text.pack(side="left")
    win.widgets.update(box=box, dot=dot, oval=oval, text=text)
    _style_badge(win, 1.0)


def build_toast(win: Any) -> None:
    label = tk.Label(win.top, text=TOAST_TEXT, fg=theme.FG, bg=theme.BG, highlightthickness=0)
    label.pack()
    win.widgets["label"] = label
    _style_toast(win, 1.0)


def build_done(win: Any) -> None:
    label = tk.Label(
        win.top, text=DONE_TEXT, font=(_FONT, _DONE_POINTS, "bold"), fg=FLASH_FG, bg=theme.DRAG,
        padx=20, pady=12,
    )
    label.pack()
    win.widgets["label"] = label


def _sized(scale: float, pixels: int) -> int:
    return max(1, round(pixels * scale))


def _style_badge(win: Any, scale: float) -> None:
    box, dot = win.widgets["box"], win.widgets["dot"]
    box.configure(
        padx=_sized(scale, 18), pady=_sized(scale, 10), highlightthickness=_sized(scale, 3)
    )
    dot.configure(width=_sized(scale, 20), height=_sized(scale, 20))
    edge = _sized(scale, 1)
    dot.coords(win.widgets["oval"], edge, edge, _sized(scale, 19), _sized(scale, 19))
    dot.pack_configure(padx=(0, _sized(scale, 12)))
    win.widgets["text"].configure(font=(_FONT, _sized(scale, _BADGE_POINTS), "bold"))


def _style_toast(win: Any, scale: float, moving: bool = False) -> None:
    win.widgets["label"].configure(
        font=(_FONT, _sized(scale, _TOAST_POINTS), "bold"),
        padx=_sized(scale, 18),
        pady=_sized(scale, 10),
        highlightthickness=_sized(scale, 3) if moving else 0,
    )


def dress_badge(win: Any, moving: bool, watching: bool) -> None:
    """Wording and border for the current mode."""
    text, border = BADGE_TEXT, DOT
    if moving:
        text = BADGE_TEXT + DRAG_HINT if watching else SAMPLE_BADGE
        border = theme.DRAG
    win.widgets["text"].configure(text=text)
    win.widgets["box"].configure(highlightbackground=border, highlightcolor=border)
    win.widgets.pop("fitted", None)


def dress_toast(win: Any, moving: bool) -> None:
    win.widgets["label"].configure(
        text=TOAST_TEXT + DRAG_HINT if moving else TOAST_TEXT,
        highlightbackground=theme.DRAG,
        highlightcolor=theme.DRAG,
    )
    win.widgets.pop("fitted", None)


def tint_badge(win: Any, bg: str, fg: str) -> None:
    for name in ("box", "dot", "text"):
        win.widgets[name].configure(bg=bg)
    win.widgets["text"].configure(fg=fg)


def body(kind: str, win: Any) -> Any:
    """The widget whose size is the window's size."""
    return win.widgets["box" if kind == "badge" else "label"]


def fit(
    kind: str, win: Any, scale: float, room: tuple[int, int], moving: bool
) -> tuple[int, int]:
    """Give the badge or toast `scale`, or as much of it as fits in `room`; returns its width
    and height. The scale applied is left in win.widgets["scale"]."""
    wanted = (scale, room, moving)
    if win.widgets.get("fitted") == wanted:  # the badge is placed twice a second
        return win.size(body(kind, win))
    while True:  # ends: each round is smaller, down to SCALE_MIN
        if kind == "badge":
            _style_badge(win, scale)
        else:
            _style_toast(win, scale, moving)
        width, height = win.size(body(kind, win))
        excess = min(room[0] / max(1, width), room[1] / max(1, height))
        if excess >= 1 or scale <= SCALE_MIN:
            break
        scale = max(SCALE_MIN, int(scale * excess * 100 + 1e-6) / 100)
    win.widgets.update(fitted=wanted, scale=scale)
    return width, height
