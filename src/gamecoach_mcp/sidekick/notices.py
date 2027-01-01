"""What the bar ("badge"), the screenshot notice and the buttons look like, at any scale.
UI thread only."""

from __future__ import annotations

import tkinter as tk
from typing import Any

from . import theme
from .placement import SCALE_MIN

BAR_TEXTS = {
    "watching": "GameCoach is watching",
    "idle": "GameCoach is not watching",
    "waiting": "GameCoach waits for the game",
    "screenshot": "GameCoach took a screenshot",
    "checked": "GameCoach checked the screen",
    "drawing": "GameCoach drew on the screen",
    "moving": "GameCoach: drag me to move",
    "moving, watching": "GameCoach watching: drag me",
}
"""By state. About equally long: the bar is as wide as the longest, whatever it says."""
TOAST_TEXT = "GameCoach took a screenshot"
DRAG_HINT = " - drag me"
DONE_TEXT = "Done moving pop-ups"

FLASH_BG, FLASH_FG = "#FFFFFF", "#111418"
DOT, DOT_DIM = "#FF3B30", "#8C2A25"
CLOSE_MARK, CHAT_MARK, GEAR_MARK, MOVE_MARK = "\u2715", "\u2630", "\u2699", "\u2725"
_FONT = "Segoe UI"
_BADGE_POINTS, _TOAST_POINTS, _DONE_POINTS = 16, 14, 16


def build_badge(win: Any) -> None:
    box = tk.Frame(win.top, bg=theme.BG, highlightbackground=DOT, highlightcolor=DOT)
    box.pack(expand=True, fill="both")
    dot = tk.Canvas(box, bg=theme.BG, highlightthickness=0)
    oval = dot.create_oval(0, 0, 1, 1, fill=DOT, outline="")
    dot.pack(side="left")
    text = tk.Label(box, text=BAR_TEXTS["idle"], fg=theme.FG, bg=theme.BG)
    text.pack(side="left")
    # Never shown: as wide as the longest text.
    ruler = tk.Label(win.top, text="\n".join(BAR_TEXTS.values()))
    win.widgets.update(box=box, dot=dot, oval=oval, text=text, ruler=ruler)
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


def build_button(text: str, bg: str, win: Any) -> None:
    label = tk.Label(win.top, text=text, fg=theme.FG, bg=bg)
    label.pack(expand=True, fill="both")
    win.widgets["label"] = label


def place_button(win: Any, x: int, y: int, side: int) -> None:
    win.widgets["label"].configure(font=(_FONT, -round(side * 0.6), "bold"))
    win.place(x, y, side, side)


def build_canvas(win: Any) -> None:
    """A panel drawn on one canvas: no widget in it can take the keyboard focus."""
    canvas = tk.Canvas(win.top, bg=theme.BG, highlightthickness=0, borderwidth=0, takefocus=0)
    canvas.pack()
    win.widgets["canvas"] = canvas


def _sized(scale: float, pixels: int) -> int:
    return max(1, round(pixels * scale))


def _style_badge(win: Any, scale: float) -> None:
    """The button at the left is a window of its own (controlbar.py): only its room is here, and
    where it goes, as its distance from the corner and its side in win.widgets["button"]."""
    box, dot = win.widgets["box"], win.widgets["dot"]
    border, pad = _sized(scale, 3), _sized(scale, 18)
    box.configure(padx=pad, pady=_sized(scale, 10), highlightthickness=border)
    dot.configure(width=_sized(scale, 20), height=_sized(scale, 20))
    edge = _sized(scale, 1)
    dot.coords(win.widgets["oval"], edge, edge, _sized(scale, 19), _sized(scale, 19))
    for name in ("text", "ruler"):
        win.widgets[name].configure(font=(_FONT, _sized(scale, _BADGE_POINTS), "bold"))
    gap = _sized(scale, 4)
    side = max(1, win.size(box)[1] - 2 * (border + gap))
    dot.pack_configure(padx=(max(0, gap + side + _sized(scale, 12) - pad), _sized(scale, 12)))
    win.widgets["button"] = (border + gap, side)


def _style_toast(win: Any, scale: float, moving: bool = False) -> None:
    win.widgets["label"].configure(
        font=(_FONT, _sized(scale, _TOAST_POINTS), "bold"),
        padx=_sized(scale, 18),
        pady=_sized(scale, 10),
        highlightthickness=_sized(scale, 3) if moving else 0,
    )


def dress_badge(win: Any, state: str, moving: bool, watching: bool) -> None:
    """Wording (a key of BAR_TEXTS), border and dot. Only while watching is anything red."""
    border = theme.DRAG if moving else DOT if watching else theme.EDGE
    win.widgets["text"].configure(text=BAR_TEXTS[state])
    win.widgets["box"].configure(highlightbackground=border, highlightcolor=border)
    light_dot(win, DOT if watching else None)


def light_dot(win: Any, color: str | None) -> None:
    """None: an empty ring."""
    win.widgets["dot"].itemconfigure(
        win.widgets["oval"], fill=color or "", outline="" if color else theme.MUTED
    )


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


def _measure(kind: str, win: Any) -> tuple[int, int]:
    if kind != "badge":
        return win.size(win.widgets["label"])
    width, height = win.size(win.widgets["box"])
    longest, now = (win.size(win.widgets[name])[0] for name in ("ruler", "text"))
    return width + max(0, longest - now), height


def fit(
    kind: str, win: Any, scale: float, room: tuple[int, int], moving: bool
) -> tuple[int, int]:
    """Give the badge or toast `scale`, or as much of it as fits in `room`; returns its width
    and height. The scale applied is left in win.widgets["scale"]."""
    wanted = (scale, room, moving)
    if win.widgets.get("fitted") == wanted:  # the bar is placed twice a second
        return win.widgets["size"]
    while True:  # ends: each round is smaller, down to SCALE_MIN
        if kind == "badge":
            _style_badge(win, scale)
        else:
            _style_toast(win, scale, moving)
        width, height = _measure(kind, win)
        excess = min(room[0] / max(1, width), room[1] / max(1, height))
        if excess >= 1 or scale <= SCALE_MIN:
            break
        scale = max(SCALE_MIN, int(scale * excess * 100 + 1e-6) / 100)
    win.widgets.update(fitted=wanted, scale=scale, size=(width, height))
    return width, height
