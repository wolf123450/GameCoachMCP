"""Drag mode: the player moves and resizes the pop-ups with the mouse. UI thread only."""

from __future__ import annotations

import logging
from typing import Any

from .drag import Draggable, Grip, grip_side, hide_grip, show_grip
from .layout import SCALED
from .placement import drag_scale, drag_size, to_box, to_custom

log = logging.getLogger("gamecoach.output")

DONE_ALPHA = 0.97
DONE_MARGIN = 0.02
"""How far the Done button is from the right edge, as a share of the width. Games take most
clicks near the middle, and one of those on the button would end drag mode at once."""


class DragMode:
    """`ui` is the Indicator that owns the windows, places and sizes."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.forget()

    def forget(self) -> None:
        """Reset the window state (the windows are gone)."""
        self.drags: dict[str, Draggable] = {}  # not empty only in drag mode
        self.timeout_job: Any = None
        self.raise_job: Any = None
        self.done_pressed = False

    def begin(self, root: Any, kinds: tuple[str, ...]) -> None:
        ui = self.ui
        try:
            if not self.drags:
                ui.chat_box.begin_drag(root)
                for kind in kinds:
                    win = ui.window(kind)
                    self.drags[kind] = Draggable(
                        win,
                        lambda: ui.area_rect(root),
                        lambda kind=kind: self._save(root, kind),
                        self._grip(root, kind, win),
                    )
                for kind in kinds:  # in KINDS order: the badge first, the others may dodge it
                    ui.show_sample(root, kind)
                    self._show_grip(root, kind)
                done = ui.window("done")
                done.set_mouse(
                    press=self._press_done,
                    release=lambda x, y: self._release_done(root, x, y),
                    cursor="hand2",
                )
                width, height = done.size(done.widgets["label"])
                left, top, area_w, area_h = ui.area_rect(root)
                x = left + area_w - width - round(area_w * DONE_MARGIN)
                y = top + (area_h - height) // 2
                done.place(x, y, width, height)
                done.show(DONE_ALPHA)
                self.raise_job = done.after(ui.follow_ms, self._keep_up)
            ui.moving_popups = True
            self._restart_timeout(root)
        except Exception:
            self.end(root)  # never leave a window taking the mouse
            raise

    def _press_done(self, x: int, y: int) -> None:
        self.done_pressed = True

    def _release_done(self, root: Any, x: int, y: int) -> None:
        """Only a whole click on the button counts, not one that began or ended elsewhere."""
        pressed, self.done_pressed = self.done_pressed, False
        left, top, width, height = self.ui.windows["done"].rect
        if pressed and left <= x < left + width and top <= y < top + height:
            self.end(root)

    def end(self, root: Any) -> None:
        """Save, go back to click-through, and show only what was up without drag mode."""
        ui = self.ui
        ui.moving_popups = False
        for drag in list(self.drags.values()):
            try:
                drag.stop()
            except Exception:
                log.warning("could not save a dragged pop-up", exc_info=True)
        kinds, self.drags = list(self.drags), {}
        done = ui.windows.get("done")
        if done is not None:
            for job in (self.timeout_job, self.raise_job):
                if job is not None:
                    done.after_cancel(job)
            self.timeout_job = self.raise_job = None
            done.set_mouse()
            done.hide()
        for kind in kinds:
            hide_grip(ui.windows[kind])
            ui.end_sample(root, kind)
        ui.reposition(root)

    def keep_done_on_top(self) -> None:
        """A pop-up that was just raised must not cover the way out of drag mode."""
        if self.drags and "done" in self.ui.windows:
            self.ui.windows["done"].raise_()

    def _keep_up(self) -> None:
        """Clicking the game beside the pop-ups can put it in front of them."""
        for kind in self.drags:
            self.ui.windows[kind].raise_()
        self.keep_done_on_top()
        self.raise_job = self.ui.windows["done"].after(self.ui.follow_ms, self._keep_up)

    def _restart_timeout(self, root: Any) -> None:
        done = self.ui.windows.get("done")
        if done is None:
            return
        if self.timeout_job is not None:
            done.after_cancel(self.timeout_job)
        self.timeout_job = done.after(self.ui.drag_timeout_ms, lambda: self.end(root))

    # --- moving ------------------------------------------------------------------------------

    def _save(self, root: Any, kind: str, sizes: dict | None = None) -> None:
        """Save where it is (and its new size). Pop-ups that were dodging the badge stay where
        they are."""
        ui = self.ui
        pinned = [kind]
        if kind == "badge":
            pinned += [k for k in self.drags if k != "badge" and ui.dodge(k)]
        area = ui.area_rect(root)
        places = {k: to_custom(area, *ui.windows[k].rect) for k in pinned}
        if sizes or kind != "text":  # only moving the text itself takes the history along
            chat = ui._layout.places.get("chat")
            if chat is not None:
                places["chat"] = chat
        ui._update_places(places, sizes)
        self._restart_timeout(root)
        self.keep_done_on_top()

    # --- resizing ----------------------------------------------------------------------------

    def _grip(self, root: Any, kind: str, win: Any) -> Grip:
        ui = self.ui
        start = [1.0]  # the badge's or toast's scale at the press

        def begin() -> None:
            start[0] = win.widgets.get("scale", 1.0)

        def resize(width: int, height: int, dx: int, dy: int) -> None:
            if kind in SCALED:
                wanted = drag_scale(start[0], width, height, dx, dy)
                if wanted == ui.pending.get(kind):
                    return
                ui.pending[kind] = wanted
                ui.place_popup(root, kind)
                if kind == "badge":
                    for other in self.drags:
                        if other != "badge" and ui.dodge(other):
                            ui.place_popup(root, other)
            else:
                area = ui.area_rect(root)
                left, top, area_w, area_h = area
                x, y = win.rect[:2]
                size = drag_size(
                    (width, height),
                    (dx, dy),
                    ui.chat_box.min_text_size(area_h),
                    (left + area_w - x, top + area_h - y),
                )
                box = to_box(area, *size)
                if box == ui.pending.get(kind):
                    return
                ui.pending[kind] = box
                ui.chat_box.render_text(root)
            self._show_grip(root, kind)

        def done() -> None:
            size = ui.pending.get(kind)
            if size is None:
                return
            if kind in SCALED:
                # What fitted, which near an edge is less than was pulled for. Fonts come in
                # whole sizes, so never let a blocked pull to grow end up below the start.
                size = max(win.widgets["scale"], min(size, start[0]))
            try:
                self._save(root, kind, {kind: size})
            finally:
                ui.pending.pop(kind, None)

        return Grip(win, lambda: self._side(root, kind), begin, resize, done)

    def _side(self, root: Any, kind: str) -> int:
        side = grip_side(self.ui.area_rect(root)[3])
        if kind in SCALED:  # a small badge gets a smaller grip
            side = max(14, round(side * min(1.0, self.ui.windows[kind].widgets.get("scale", 1.0))))
        return side

    def _show_grip(self, root: Any, kind: str) -> None:
        show_grip(self.ui.windows[kind], self._side(root, kind))
