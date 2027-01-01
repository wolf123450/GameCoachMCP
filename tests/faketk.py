"""A fake tkinter and fake win32 calls for the on-screen windows: nothing is ever opened."""

from __future__ import annotations

import heapq
import itertools
import threading
import time
from types import SimpleNamespace
from typing import ClassVar

from gamecoach_mcp.sidekick import chatbox, drag, drawbox, notices, overlay, tkhost


class FakeWidget:
    size = (400, 60)
    chars_per_line: ClassVar[int | None] = None
    """Set it to make wrapped labels grow by LINE_HEIGHT for every such run of characters."""
    wrap_by_width: ClassVar[bool] = False
    """Set it to make wrapped labels break by their wraplength, CHAR_WIDTH per character."""
    font_sizes: ClassVar[dict[str, int]] = {}
    """Window name to the font size at which its widgets have `size`; they scale with it."""
    LINE_HEIGHT = 30
    CHAR_WIDTH, TEXT_LINE = 10, 20
    """The size of canvas text."""

    def __init__(self, parent, **kw):
        parent.window._check_thread()
        self.window = parent.window
        self.opts = dict(kw)
        self.items: dict = {}
        self.placed: dict | None = None  # set by place(), as the resize grip uses it
        self._ids = itertools.count(1)
        parent.window.children.append(self)

    def pack(self, **kw):
        pass

    def pack_configure(self, **kw):
        self.window._check_thread()

    def place(self, **kw):
        self.window._check_thread()
        self.placed = kw

    def place_forget(self):
        self.window._check_thread()
        self.placed = None

    def coords(self, item, *coords):
        self.window._check_thread()
        self.items[item]["coords"] = coords

    def create_line(self, *coords, **kw):
        return self._create("line", coords, kw)

    def configure(self, **kw):
        self.window._check_thread()
        self.opts.update(kw)

    def create_polygon(self, *coords, **kw):
        return self._create("polygon", coords, kw)

    def _create(self, shape, coords, kw):
        self.window._check_thread()
        item = next(self._ids)
        self.items[item] = {"shape": shape, "coords": coords, **kw}
        return item

    def create_oval(self, *coords, **kw):
        return self._create("oval", coords, kw)

    def create_rectangle(self, *coords, **kw):
        return self._create("rectangle", coords, kw)

    def create_text(self, x, y, **kw):
        return self._create("text", (x, y), kw)

    def bbox(self, item):
        """Like real Tk's for wrapped text: CHAR_WIDTH per character, TEXT_LINE per line."""
        info = self.items[item]
        x, y = info["coords"]
        per_line = max(1, info["width"] // self.CHAR_WIDTH)
        length = len(info["text"])
        lines = -(-length // per_line) or 1
        return x, y, x + min(length, per_line) * self.CHAR_WIDTH, y + lines * self.TEXT_LINE

    def delete(self, item):
        self.window._check_thread()
        if item == "all":
            self.items.clear()
        else:
            del self.items[item]

    def texts(self):
        """The text items drawn on this canvas, in drawing order."""
        return [i for i in self.items.values() if i["shape"] == "text"]

    def itemconfigure(self, item, **kw):
        self.window._check_thread()
        self.items[item].update(kw)

    def _zoom(self):
        base = self.font_sizes.get(self.window.name)
        if not base:
            return 1
        fonts = [c.opts["font"][1] for c in self.window.children if "font" in c.opts]
        return abs(fonts[0]) / base if fonts else 1

    def winfo_reqwidth(self):
        return round(self.size[0] * self._zoom())

    def winfo_reqheight(self):
        height = self.size[1]
        per_line = self.chars_per_line
        if self.wrap_by_width and "wraplength" in self.opts:
            per_line = max(1, self.opts["wraplength"] // self.CHAR_WIDTH)
        if per_line and "wraplength" in self.opts:
            lines = -(-len(self.opts["text"]) // per_line) or 1
            height += (lines - 1) * self.LINE_HEIGHT
        return round(height * self._zoom())


class FakeWindow:
    """Stands in for a Toplevel; timers go to the root's scheduler."""

    def __init__(self, root):
        self.root = root
        self.window = self
        self.children: list[FakeWidget] = []
        self.attrs: dict[str, object] = {}
        self.name = ""
        self.geom = None
        self.destroyed = False
        self.pending: set = set()
        self.opts: dict = {}
        self.bindings: dict = {}
        self.hwnd = 0x1234 + len(root.windows)
        root.windows.append(self)

    def _check_thread(self):
        assert threading.current_thread() is self.root.thread, "Tk touched from another thread"
        assert not self.destroyed, "used after destroy"

    def withdraw(self):
        self._check_thread()

    def deiconify(self):
        self._check_thread()

    def title(self, name):
        self.name = name

    def overrideredirect(self, _):
        pass

    def configure(self, **kw):
        self._check_thread()
        self.opts.update(kw)

    def bind(self, event, handler):
        self._check_thread()
        self.bindings[event] = handler

    def unbind(self, event):
        self._check_thread()
        self.bindings.pop(event, None)

    def attributes(self, name, value):
        self._check_thread()
        self.attrs[name] = value

    def update_idletasks(self):
        self._check_thread()

    def wm_frame(self):
        return hex(self.hwnd)

    def geometry(self, g):
        self._check_thread()
        self.geom = g

    def after(self, ms, fn):
        self._check_thread()

        def run():
            self.pending.discard(job)
            fn()

        job = self.root.after(ms, run)
        self.pending.add(job)
        return job

    def after_cancel(self, job):
        self._check_thread()
        self.pending.discard(job)
        self.root.after_cancel(job)

    def destroy(self):
        # Real Tk deletes the callback but not the timer, which then raises a Tcl error.
        FakeTk.leaked_timers += len(self.pending)
        self.destroyed = True

    @property
    def alpha(self):
        return self.attrs.get("-alpha")

    def text(self):
        return [c.opts["text"] for c in self.children if "text" in c.opts]


class FakeTk:
    """Single-threaded scheduler standing in for the Tk root."""

    instances: ClassVar[list[FakeTk]] = []
    leaked_timers: ClassVar[int] = 0

    def __init__(self):
        self.thread = threading.current_thread()
        self.windows: list[FakeWindow] = []
        self._jobs: list = []
        self._ids = itertools.count()
        self._cancelled: set = set()
        self._quit = False
        self.destroyed = False
        self.commands: dict = {}
        self.tk = SimpleNamespace(createcommand=self.commands.__setitem__)
        FakeTk.instances.append(self)

    def withdraw(self):
        pass

    def title(self, _):
        pass

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080

    def after(self, ms, fn):
        job = next(self._ids)
        heapq.heappush(self._jobs, (time.monotonic() + ms / 1000, job, fn))
        return job

    def after_cancel(self, job):
        self._cancelled.add(job)

    def quit(self):
        self._quit = True

    def mainloop(self):
        while not self._quit:
            if self._jobs and self._jobs[0][0] <= time.monotonic():
                _, job, fn = heapq.heappop(self._jobs)
                if job not in self._cancelled:
                    fn()
            else:
                time.sleep(0.002)

    def destroy(self):
        self.destroyed = True


def install(monkeypatch) -> dict[str, list]:
    """Swap tkinter and the win32 calls for fakes; returns what the fakes were called with."""
    tkhost.shutdown_shared_host()
    FakeTk.instances.clear()
    FakeTk.leaked_timers = 0
    calls: dict = {"click_through": [], "exclude": [], "raise": [], "under": [], "restore": []}
    calls["draggable"] = {}  # hwnd -> whether it takes the mouse right now
    fake = SimpleNamespace(
        Tk=FakeTk, Toplevel=FakeWindow, Label=FakeWidget, Frame=FakeWidget, Canvas=FakeWidget
    )
    for module in (tkhost, overlay, notices, drag, chatbox, drawbox):
        monkeypatch.setattr(module, "tk", fake)

    def exclude(hwnd):
        calls["exclude"].append(hwnd)
        return True

    monkeypatch.setattr(tkhost, "_ensure_dpi_aware", lambda: None)
    def click_through(hwnd):
        calls["click_through"].append(hwnd)
        calls["draggable"][hwnd] = False

    monkeypatch.setattr(tkhost, "_set_click_through", click_through)
    monkeypatch.setattr(
        tkhost, "_set_draggable", lambda hwnd: calls["draggable"].__setitem__(hwnd, True)
    )
    monkeypatch.setattr(tkhost, "_exclude_from_capture", exclude)

    def raise_topmost(hwnd, under=0):
        calls["raise"].append(hwnd)
        calls["under"].append((hwnd, under))

    monkeypatch.setattr(tkhost, "_raise_topmost", raise_topmost)
    monkeypatch.setattr(tkhost, "_pointer", lambda: None)  # use the event's coordinates
    monkeypatch.setattr(tkhost, "_window_origin", lambda hwnd: None)
    monkeypatch.setattr(tkhost, "_foreground_window", lambda: 0xBEEF)
    monkeypatch.setattr(
        tkhost, "_restore_foreground", lambda prev, ours: calls["restore"].append((prev, ours))
    )
    return calls


def z_order(calls: dict) -> list[int]:
    """The raised windows from front to back, after all the calls so far."""
    order: list[int] = []
    for hwnd, under in list(calls["under"]):
        if hwnd in order:
            order.remove(hwnd)
        order.insert(order.index(under) + 1 if under in order else 0, hwnd)
    return order


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False
