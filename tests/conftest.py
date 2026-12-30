"""No test may draw on the screen or make a sound through the server's indicator."""

from __future__ import annotations

import pytest

from gamecoach_mcp import server


class RecordingIndicator:
    def __init__(self):
        self.calls: list[tuple] = []

    def screenshot_taken(self, area=None, title=None):
        self.calls.append(("screenshot_taken", area))

    def show_watching(self, area=None, title=None):
        self.calls.append(("show_watching",))

    def hide_watching(self):
        self.calls.append(("hide_watching",))


@pytest.fixture(autouse=True)
def quiet_indicator(monkeypatch):
    fake = RecordingIndicator()
    monkeypatch.setattr(server, "_indicator", fake)
    return fake
