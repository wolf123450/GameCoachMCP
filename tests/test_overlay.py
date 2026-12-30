"""Tests for Overlay with a fake tkinter (no windows are opened)."""

from __future__ import annotations

import threading
import time

import pytest
from faketk import FakeTk, install, wait_for

from gamecoach_mcp.sidekick import overlay, tkhost


@pytest.fixture
def fake_tk(monkeypatch):
    yield install(monkeypatch)
    tkhost.shutdown_shared_host()


def window():
    return FakeTk.instances[0].windows[0]


def test_shows_then_hides_and_is_never_busy(fake_tk):
    ov = overlay.Overlay(seconds=0.3)
    try:
        root, win = FakeTk.instances[0], window()
        assert root.thread is not threading.current_thread()
        assert 0x1234 in fake_tk["click_through"]
        assert fake_tk["exclude"] == []  # captions are not hidden from captures
        assert wait_for(lambda: (0xBEEF, 0x1234) in fake_tk["restore"])
        assert win.alpha == 0.0  # mapped but invisible until a line arrives
        ov.say("  Nice   flick shot!  ")
        assert ov.busy() is False
        assert wait_for(lambda: win.alpha == overlay._ALPHA)
        label = win.children[0]
        assert label.opts["text"] == "Nice flick shot!"
        assert label.opts["wraplength"] == int(1920 * overlay._MAX_WIDTH_FRACTION)
        w, rest = win.geom.split("x")
        h, x, y = (int(v) for v in rest.split("+"))
        assert int(w) == 400 and h == 60 and x == (1920 - 400) // 2
        assert y + h < 1080 and y > 1080 // 2  # bottom half of the screen
        assert fake_tk["raise"]
        assert wait_for(lambda: win.alpha == 0.0, timeout=2)
    finally:
        ov.close()


def test_new_line_replaces_current_and_restarts_timer(fake_tk):
    ov = overlay.Overlay(seconds=0.4)
    try:
        win = window()
        label = win.children[0]
        ov.say("first")
        assert wait_for(lambda: label.opts.get("text") == "first")
        time.sleep(0.25)
        ov.say("second")
        assert wait_for(lambda: label.opts.get("text") == "second")
        time.sleep(0.25)  # first line's timer would have fired by now
        assert win.alpha == overlay._ALPHA
        assert wait_for(lambda: win.alpha == 0.0, timeout=2)
    finally:
        ov.close()


def test_close_destroys_the_window_and_shutdown_stops_the_thread(fake_tk):
    ov = overlay.Overlay()
    root, win, host = FakeTk.instances[0], window(), ov._host
    ov.close()
    assert win.destroyed and not root.destroyed
    ov.say("ignored")
    ov.close()  # idempotent
    tkhost.shutdown_shared_host()
    assert root.destroyed and not host.alive
    assert isinstance(host.submit(lambda r: 1).exception(timeout=1), RuntimeError)


def test_two_overlays_share_one_tk_thread(fake_tk):
    a, b = overlay.Overlay(), overlay.Overlay()
    try:
        assert len(FakeTk.instances) == 1 and len(FakeTk.instances[0].windows) == 2
    finally:
        a.close()
        b.close()


def test_window_creation_failure_is_survivable(fake_tk, monkeypatch, caplog):
    def boom():
        raise RuntimeError("no display")

    monkeypatch.setattr(tkhost.tk, "Tk", boom)
    ov = overlay.Overlay()
    ov.say("hello")
    assert ov.busy() is False
    ov.close()
    assert "could not create the overlay window" in caplog.text
