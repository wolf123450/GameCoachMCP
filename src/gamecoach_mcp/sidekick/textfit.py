"""How big the text pop-up and chat history may be, and cutting text to fit. UI thread only."""

from __future__ import annotations

from typing import Any

from .chatlog import ELLIPSIS, MAX_CHARS
from .placement import Box

WIDTH_FRACTION, HEIGHT_FRACTION = 0.45, 0.3
"""The most of the captured width and height the text takes, unless the player chose a size."""
_BORDER = 3
_MIN_WRAP_CHARS = 6
"""The narrowest wrap, in multiples of the font's pixel size."""


def min_width(pixels: int, padx: int) -> int:
    """The narrowest text pop-up: the room for the buttons on both sides and a few letters."""
    return 2 * padx + 2 * _BORDER + _MIN_WRAP_CHARS * pixels


def text_box(
    area_w: int, area_h: int, pixels: int, padx: int, chosen: Box | None
) -> tuple[int, int, int]:
    """The text pop-up's maximum width and height, and the width the text wraps to."""
    chrome = 2 * padx + 2 * _BORDER
    if chosen is None:
        width = int(area_w * WIDTH_FRACTION) + chrome
        height = int(area_h * HEIGHT_FRACTION)
    else:
        width, height = round(chosen.width * area_w), round(chosen.height * area_h)
    width = max(min_width(pixels, padx), min(width, area_w))
    return width, min(height, area_h), max(1, width - chrome)


def min_panel(pixels: int, bar: int, grip: int) -> tuple[int, int]:
    """The smallest chat history: its controls side by side, and a few lines."""
    return 4 * (bar - 6) + grip + 12 + 7 * pixels, 2 * bar + 4 * pixels


def fit_text(win: Any, ruler: Any, text: str, max_height: int, floor: int) -> tuple[str, int]:
    """As much of `text` as fits in max_height, ending in an ellipsis if cut, and the height
    used as the limit: never less than one line or `floor`."""

    def height(shown: str) -> int:
        ruler.configure(text=shown)
        return win.size(ruler)[1]

    limit = max(max_height, floor, height("Ag"))
    if len(text) <= MAX_CHARS and height(text) <= limit:
        return text, limit

    def cut(length: int) -> str:
        head = text[:length]
        space = head.rfind(" ")
        if not text[length : length + 1].isspace() and space > length - 30:
            head = head[: max(space, 0)]  # do not end inside a word
        return head.rstrip() + ELLIPSIS

    low, high = 0, min(len(text), MAX_CHARS)
    while low < high:  # the longest cut that fits
        middle = (low + high + 1) // 2
        if height(cut(middle)) <= limit:
            low = middle
        else:
            high = middle - 1
    return cut(low), limit
