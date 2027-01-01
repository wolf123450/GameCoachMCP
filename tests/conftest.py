"""No test may draw on the screen or make a sound through the server's indicator."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from gamecoach_mcp import server
from gamecoach_mcp.sidekick import tkhost


class RecordingIndicator:
    def __init__(self):
        self.calls: list[tuple] = []

    def screenshot_taken(self, area=None, title=None):
        self.calls.append(("screenshot_taken", area))

    def show_watching(self, area=None, title=None, waiting=None):
        self.calls.append(("show_watching",))

    def screen_checked(self):
        self.calls.append(("screen_checked",))

    def hide_watching(self):
        self.calls.append(("hide_watching",))


@pytest.fixture(autouse=True)
def quiet_indicator(monkeypatch):
    fake = RecordingIndicator()
    monkeypatch.setattr(server, "_indicator", fake)
    return fake


@pytest.fixture(autouse=True)
def no_real_screen_or_sound(monkeypatch):
    """A test that forgets its fakes gets an error in the log instead of a window or a noise."""

    def refuse(*args, **kw):
        raise RuntimeError("no real windows in tests")

    monkeypatch.setattr(tkhost, "tk", SimpleNamespace(Tk=refuse, Toplevel=refuse))
    monkeypatch.setattr(tkhost, "_ensure_dpi_aware", lambda: None)
    silent = SimpleNamespace(PlaySound=lambda *args: None, SND_MEMORY=4, SND_NODEFAULT=2)
    monkeypatch.setitem(sys.modules, "winsound", silent)
