"""Drawing and scrolling the chat history on one canvas. UI thread only.

Everything is canvas items, so there is no widget that could take the keyboard focus. A header
(under the history and close buttons) and a footer with the scroll controls are drawn over the
messages, which is what clips a partly scrolled message.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from . import theme
from .chatlog import PLAYER, Message

EMPTY_TEXT = "No messages yet. What you and your coach say will show up here."
NEW_HINT = "New message \u25bc"
_FONT = "Segoe UI"
_WHEEL_SHARE, _PAGE_SHARE = 0.25, 0.7
"""Part of the visible height moved by one wheel notch, and by one press of up or down."""
_BUBBLE_SHARE = 0.85


class _Block(NamedTuple):
    message: Message
    top: int
    """Distance from the top of the whole conversation."""
    width: int
    height: int
    name_height: int


class Panel:
    """The scroll state outlives redraws: it is remembered as the message at the top of the view
    plus a distance into it, so old messages being dropped, or a new width or text size, do not
    move what is being read."""

    def __init__(self) -> None:
        self._sizes: dict[tuple, tuple[int, int, int]] = {}
        self.reset()

    def reset(self) -> None:
        """Start at the newest message."""
        # Message number, distance into it and its height then. None: at the end, staying there.
        self._anchor: tuple[int, int, int] | None = None
        self._holding, self._held = False, None
        self._newest = 0
        self.unseen = False
        self.offset = 0
        self.max_offset = 0
        self.view_height = 0
        self._blocks: list[_Block] = []
        self._regions: dict[str, tuple[int, int, int, int]] = {}
        self._grip: int | None = None  # where on the scroll bar's thumb it is held

    def hold(self) -> None:
        """While the panel is being resized, lay every size out from the same reading position,
        so that pulling it big and small again comes back to the same place."""
        self._holding, self._held = True, self._anchor

    def release_hold(self) -> None:
        self._holding, self._held = False, None

    @property
    def at_end(self) -> bool:
        return self._anchor is None

    def layout(
        self,
        canvas: Any,
        messages: list[Message],
        width: int,
        max_height: int,
        pixels: int,
        bar: int,
        corner: int = 0,
        fixed_height: int | None = None,
    ) -> int:
        """Size the conversation for a panel `width` wide and at most `max_height` high (or just
        `fixed_height`), with a header and footer of `bar` pixels, the footer's last `corner`
        pixels left free for the resize grip. Returns the panel height to use."""
        self.width, self.pixels, self.bar, self.corner = width, pixels, bar, corner
        self.pad = max(6, round(pixels * 0.5))
        self.rail = max(12, round(bar * 0.25))  # the scroll bar; always reserved, so that text
        self.content_width = width - self.rail - 3  # does not wrap anew when it appears
        sizes, blocks, top = {}, [], self.pad
        for message in messages:
            key = (message.number, width, pixels)
            sizes[key] = self._sizes.get(key) or self._measure(canvas, message)
            bubble_w, height, name_h = sizes[key]
            blocks.append(_Block(message, top, bubble_w, height, name_h))
            top += height + self.pad
        self._sizes, self._blocks = sizes, blocks
        content = top if blocks else pixels * 5
        self.height = fixed_height or max(2 * bar + 1, min(max_height, 2 * bar + content))
        self.view_height = self.height - 2 * bar
        self.max_offset = max(0, content - self.view_height) if blocks else 0
        newest = messages[-1].number if messages else 0
        if self._holding:
            self._anchor = self._held
        if self._anchor is None:
            self.offset = self.max_offset
        else:
            if newest > self._newest:
                self.unseen = True
            number, into, was = self._anchor
            found = next((b for b in blocks if b.message.number >= number), None)
            if found is None:
                self.offset = self.max_offset
            elif found.message.number != number:
                self.offset = found.top
            else:  # as far into the message as before, if it now wraps differently
                self.offset = found.top + (into * found.height // was)
            self._settle()
        self._newest = newest
        return self.height

    def _fonts(self) -> tuple[tuple, tuple]:
        return (_FONT, -self.pixels), (_FONT, -max(10, round(self.pixels * 0.75)), "bold")

    def _inner_width(self) -> int:
        return max(1, int((self.content_width - 2 * self.pad) * _BUBBLE_SHARE) - 2 * self.pad)

    def _measure(self, canvas: Any, message: Message) -> tuple[int, int, int]:
        """Bubble width and height, and the height of the line with the name and time."""
        body, small = self._fonts()
        sizes = []
        for text, font in ((_who(message), small), (message.text, body)):
            item = canvas.create_text(
                0, 0, text=text, font=font, width=self._inner_width(), anchor="nw"
            )
            left, top, right, bottom = canvas.bbox(item)
            canvas.delete(item)
            sizes.append((right - left, bottom - top))
        (name_w, name_h), (text_w, text_h) = sizes
        return max(name_w, text_w) + 2 * self.pad, name_h + text_h + self.pad, name_h

    # --- scrolling ---------------------------------------------------------------------------

    def _settle(self) -> None:
        """Keep the offset in range and remember where it is."""
        self.offset = max(0, min(self.offset, self.max_offset))
        if self.offset >= self.max_offset:
            self._anchor, self.unseen = None, False
            return
        block = next(b for b in reversed(self._blocks) if b.top <= self.offset or b.top == self.pad)
        self._anchor = (block.message.number, self.offset - block.top, block.height)

    def scroll(self, distance: float) -> None:
        self.offset += round(distance)
        self._settle()
        if self._holding:  # the wheel, while the grip is held
            self._held = self._anchor

    def wheel(self, delta: int) -> None:
        """A Windows wheel step: 120 is one notch, positive is towards older messages."""
        self.scroll(-delta / 120 * self.view_height * _WHEEL_SHARE)

    def click(self, x: int, y: int) -> bool:
        """A click at x, y in the panel. True if it was on a control."""
        for name, (left, top, right, bottom) in self._regions.items():
            if name != "track" and left <= x < right and top <= y < bottom:
                if name == "newest":
                    self.scroll(self.max_offset)
                else:
                    step = self.view_height * _PAGE_SHARE
                    self.scroll(-step if name == "up" else step)
                return True
        return False

    # --- the scroll bar

    def _track(self) -> tuple[int, int]:
        return self.bar + 3, self.height - self.bar - 3

    def _thumb(self) -> tuple[int, int]:
        """Top and bottom of the thumb: its size is the share of the conversation in view."""
        top, bottom = self._track()
        room = max(1, bottom - top)
        size = round(room * self.view_height / (self.view_height + self.max_offset))
        size = min(room, max(size, 2 * self.rail))
        start = top + round((room - size) * self.offset / max(1, self.max_offset))
        return start, start + size

    def grab(self, x: int, y: int) -> bool:
        """The mouse went down at x, y. True if that took hold of the scroll bar; beside the
        thumb, the thumb jumps there first."""
        self._grip = None
        box = self._regions.get("track")
        if box is None or not (box[0] <= x < box[2] and box[1] <= y < box[3]):
            return False
        start, end = self._thumb()
        self._grip = y - start if start <= y < end else (end - start) // 2
        return self.drag(y)

    def drag(self, y: int) -> bool:
        """The mouse moved with the button down. True if it is moving the scroll bar."""
        if self._grip is None:
            return False
        top, bottom = self._track()
        start, end = self._thumb()
        room = max(1, bottom - top - (end - start))
        self.offset = round((y - self._grip - top) / room * self.max_offset)
        self._settle()
        return True

    def drop(self) -> bool:
        """The mouse button went up. True if it was holding the scroll bar."""
        held, self._grip = self._grip is not None, None
        return held

    def region(self, name: str) -> tuple[int, int, int, int] | None:
        """Where a control was drawn: left, top, right, bottom."""
        return self._regions.get(name)

    # --- drawing -----------------------------------------------------------------------------

    def draw(self, canvas: Any) -> None:
        width, height, bar, pad = self.width, self.height, self.bar, self.pad
        body, small = self._fonts()
        canvas.delete("all")
        canvas.configure(width=width, height=height)
        if not self._blocks:
            canvas.create_text(
                width // 2, bar + self.view_height // 2, text=EMPTY_TEXT, font=body,
                fill=theme.MUTED, width=max(1, width - 4 * pad), justify="center",
                anchor="center",
            )
        for block in self._blocks:
            y = bar + block.top - self.offset
            if y + block.height <= bar or y >= height - bar:
                continue
            mine = block.message.speaker == PLAYER
            x = self.content_width - pad - block.width if mine else pad
            canvas.create_rectangle(
                x, y, x + block.width, y + block.height,
                fill=theme.PLAYER_BG if mine else theme.COACH_BG, outline="",
            )
            canvas.create_text(
                x + pad, y + pad // 2, text=_who(block.message), font=small, fill=theme.MUTED,
                width=self._inner_width(), anchor="nw",
            )
            canvas.create_text(
                x + pad, y + pad // 2 + block.name_height, text=block.message.text, font=body,
                fill=theme.FG, width=self._inner_width(), anchor="nw",
            )
        for top in (0, height - bar):
            canvas.create_rectangle(0, top, width, top + bar, fill=theme.BG, outline="")
        canvas.create_text(pad, bar // 2, text="Chat", font=small, fill=theme.MUTED, anchor="w")
        self._draw_controls(canvas, small)
        canvas.create_rectangle(1, 1, width - 1, height - 1, outline=theme.EDGE, width=2)

    def _draw_controls(self, canvas: Any, font: tuple) -> None:
        self._regions = {}
        if self.max_offset > 0:
            left, end = self.width - self.rail - 3, self.width - 3
            track_top, track_bottom = self._track()
            self._regions["track"] = (left, track_top, end, track_bottom)
            canvas.create_rectangle(
                left, track_top, end, track_bottom, fill=theme.BUTTON_BG, outline=""
            )
            thumb_top, thumb_bottom = self._thumb()
            canvas.create_rectangle(
                left, thumb_top, end, thumb_bottom, fill=theme.MUTED, outline=""
            )
        top, bottom = self.height - self.bar + 3, self.height - 3
        side = bottom - top
        right = self.width - 3 - self.corner
        for name, mark, usable in (
            ("down", "\u25bc", self.offset < self.max_offset),
            ("up", "\u25b2", self.offset > 0),
        ):
            box = (right - side * 2, top, right, bottom)
            self._regions[name] = box
            canvas.create_rectangle(*box, fill=theme.BUTTON_BG, outline="")
            canvas.create_text(
                right - side, top + side // 2, text=mark, font=font,
                fill=theme.FG if usable else theme.EDGE, anchor="center",
            )
            right -= side * 2 + 3
        if self.unseen:
            box = (3, top, max(4, right - 3), bottom)
            self._regions["newest"] = box
            canvas.create_rectangle(*box, fill=theme.PLAYER_BG, outline="")
            canvas.create_text(
                (box[0] + box[2]) // 2, top + side // 2, text=NEW_HINT, font=font,
                fill=theme.FG, anchor="center",
            )


def _who(message: Message) -> str:
    return f"{'You' if message.speaker == PLAYER else 'Coach'}  {message.at}"
