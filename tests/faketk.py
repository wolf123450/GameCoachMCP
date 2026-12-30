"""A fake tkinter and fake win32 calls for the on-screen windows: nothing is ever opened."""

from __future__ import annotations

import heapq
import itertools
import threading
import time
from types import SimpleNamespace
from typing import ClassVar

from gamecoach_mcp.sidekick import indicator, overlay, tkhost


class FakeWidget:
    size = (400, 60)

    def __init__(self, parent, **kw):
        parent.window._check_thread()
        self.window = parent.window
        self.opts = dict(kw)
        self.items: dict = {}
        parent.window.children.append(self)

    def pack(self, **kw):
        pass

    def configure(self, **kw):
        self.window._check_thread()
        self.opts.update(kw)

    def create_oval(self, *coords, **kw):
        self.items[1] = dict(kw)
        return 1

    def itemconfigure(self, item, **kw):
        self.window._check_thread()
        self.items[item].update(kw)

    def winfo_reqwidth(self):
        return self.size[0]

    def winfo_reqheight(self):
        return self.size[1]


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
        pass

    def attributes(self, name, value):
        self._check_thread()
        self.attrs[name] = value

    def update_idletasks(self):
        self._check_thread()

    def wm_frame(self):
        return "0x1234"

    def geometry(self, g):
        self._check_thread()
        self.geom = g

    def after(self, ms, fn):
        return self.root.after(ms, fn)

    def after_cancel(self, job):
        self.root.after_cancel(job)

    def destroy(self):
        self.destroyed = True

    @property
    def alpha(self):
        return self.attrs.get("-alpha")

    def text(self):
        return [c.opts["text"] for c in self.children if "text" in c.opts]


class FakeTk:
    """Single-threaded scheduler standing in for the Tk root."""

    instances: ClassVar[list[FakeTk]] = []

    def __init__(self):
        self.thread = threading.current_thread()
        self.windows: list[FakeWindow] = []
        self._jobs: list = []
        self._ids = itertools.count()
        self._cancelled: set = set()
        self._quit = False
        self.destroyed = False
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
    calls: dict[str, list] = {"click_through": [], "exclude": [], "raise": [], "restore": []}
    fake = SimpleNamespace(
        Tk=FakeTk, Toplevel=FakeWindow, Label=FakeWidget, Frame=FakeWidget, Canvas=FakeWidget
    )
    for module in (tkhost, overlay, indicator):
        monkeypatch.setattr(module, "tk", fake)

    def exclude(hwnd):
        calls["exclude"].append(hwnd)
        return True

    monkeypatch.setattr(tkhost, "_ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(tkhost, "_set_click_through", calls["click_through"].append)
    monkeypatch.setattr(tkhost, "_exclude_from_capture", exclude)
    monkeypatch.setattr(tkhost, "_raise_topmost", calls["raise"].append)
    monkeypatch.setattr(tkhost, "_foreground_window", lambda: 0xBEEF)
    monkeypatch.setattr(
        tkhost, "_restore_foreground", lambda prev, ours: calls["restore"].append((prev, ours))
    )
    return calls


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False
