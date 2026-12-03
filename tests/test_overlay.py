"""Tests for Overlay with a fake tkinter (no windows are opened)."""

from __future__ import annotations

import heapq
import itertools
import threading
import time
from types import SimpleNamespace
from typing import ClassVar

import pytest

from gamecoach_mcp.sidekick import overlay


class FakeLabel:
    def __init__(self, root, **kw):
        self.opts = dict(kw)
        root.label = self

    def pack(self, **kw):
        pass

    def configure(self, **kw):
        self.opts.update(kw)

    def winfo_reqwidth(self):
        return 400

    def winfo_reqheight(self):
        return 60


class FakeTk:
    """Single-threaded scheduler standing in for a Tk root."""

    instances: ClassVar[list[FakeTk]] = []

    def __init__(self):
        self.thread = threading.current_thread()
        self.attrs: dict[str, object] = {}
        self.alpha_history: list[float] = []
        self.geom = None
        self.label = None
        self._jobs: list = []
        self._ids = itertools.count()
        self._cancelled: set = set()
        self._quit = False
        self.destroyed = False
        FakeTk.instances.append(self)

    def _check_thread(self):
        assert threading.current_thread() is self.thread, "Tk touched from another thread"

    def withdraw(self):
        self._check_thread()

    def deiconify(self):
        self._check_thread()

    def title(self, _):
        pass

    def overrideredirect(self, _):
        pass

    def configure(self, **kw):
        pass

    def attributes(self, name, value):
        self._check_thread()
        self.attrs[name] = value
        if name == "-alpha":
            self.alpha_history.append(value)

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080

    def update_idletasks(self):
        self._check_thread()

    def wm_frame(self):
        return "0x1234"

    def geometry(self, g):
        self._check_thread()
        self.geom = g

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

    @property
    def alpha(self):
        return self.attrs.get("-alpha")


@pytest.fixture
def fake_tk(monkeypatch):
    FakeTk.instances.clear()
    calls = {"click_through": [], "raise": [], "restore": []}
    monkeypatch.setattr(overlay, "tk", SimpleNamespace(Tk=FakeTk, Label=FakeLabel))
    monkeypatch.setattr(overlay, "_set_click_through", calls["click_through"].append)
    monkeypatch.setattr(overlay, "_raise_topmost", calls["raise"].append)
    monkeypatch.setattr(overlay, "_foreground_window", lambda: 0xBEEF)
    monkeypatch.setattr(
        overlay, "_restore_foreground", lambda prev, ours: calls["restore"].append((prev, ours))
    )
    return calls


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_shows_then_hides_and_is_never_busy(fake_tk):
    ov = overlay.Overlay(seconds=0.3)
    try:
        root = FakeTk.instances[0]
        assert root.thread is not threading.current_thread()
        assert 0x1234 in fake_tk["click_through"]
        assert wait_for(lambda: (0xBEEF, 0x1234) in fake_tk["restore"])
        assert root.alpha == 0.0  # mapped but invisible until a line arrives
        ov.say("  Nice   flick shot!  ")
        assert ov.busy() is False
        assert wait_for(lambda: root.alpha == overlay._ALPHA)
        assert root.label.opts["text"] == "Nice flick shot!"
        assert root.label.opts["wraplength"] == int(1920 * overlay._MAX_WIDTH_FRACTION)
        w, rest = root.geom.split("x")
        h, x, y = (int(v) for v in rest.split("+"))
        assert int(w) == 400 and h == 60 and x == (1920 - 400) // 2
        assert y + h < 1080 and y > 1080 // 2  # bottom half of the screen
        assert fake_tk["raise"]
        assert wait_for(lambda: root.alpha == 0.0, timeout=2)
    finally:
        ov.close()


def test_new_line_replaces_current_and_restarts_timer(fake_tk):
    ov = overlay.Overlay(seconds=0.4)
    try:
        root = FakeTk.instances[0]
        ov.say("first")
        assert wait_for(lambda: root.label.opts.get("text") == "first")
        time.sleep(0.25)
        ov.say("second")
        assert wait_for(lambda: root.label.opts.get("text") == "second")
        time.sleep(0.25)  # first line's timer would have fired by now
        assert root.alpha == overlay._ALPHA
        assert wait_for(lambda: root.alpha == 0.0, timeout=2)
    finally:
        ov.close()


def test_close_stops_tk_thread(fake_tk):
    ov = overlay.Overlay()
    root = FakeTk.instances[0]
    ov.close()
    assert not ov._thread.is_alive()
    assert root.destroyed
    ov.say("ignored")
    ov.close()  # idempotent


def test_window_creation_failure_is_survivable(monkeypatch, caplog):
    def boom():
        raise RuntimeError("no display")

    monkeypatch.setattr(overlay, "tk", SimpleNamespace(Tk=boom, Label=FakeLabel))
    ov = overlay.Overlay()
    ov.say("hello")
    assert ov.busy() is False
    ov.close()
    assert "could not create the overlay window" in caplog.text
