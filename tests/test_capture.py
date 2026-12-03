import asyncio

import pytest

from gamecoach_mcp import capture, server
from gamecoach_mcp.frames import THUMB_SIZE


def test_list_monitors_has_entries():
    assert len(capture.list_monitors()) >= 1


def test_grab_returns_jpeg():
    data = capture.grab(monitor=1, max_width=320)
    assert data[:2] == b"\xff\xd8"


def test_grab_bad_monitor():
    with pytest.raises(ValueError):
        capture.grab(monitor=99)


def test_make_frame_primary_monitor():
    f = capture.make_frame(None, max_width=320, quality=60)
    assert f.jpeg[:2] == b"\xff\xd8"
    assert f.width == 320 and f.height > 0
    assert f.thumb.mode == "L" and f.thumb.size == THUMB_SIZE
    assert f.t > 0


def test_make_frame_region_small_kept_size():
    f = capture.make_frame({"left": 0, "top": 0, "width": 200, "height": 100}, 768, 60)
    assert (f.width, f.height) == (200, 100)


def test_list_windows_shape():
    wins = capture.list_windows()
    assert isinstance(wins, list)
    for w in wins:
        assert isinstance(w, capture.WindowInfo)
        assert w.title and w.width > 0 and w.height > 0


def test_find_window():
    wins = capture.list_windows()
    if not wins:
        pytest.skip("no visible windows")
    w = wins[0]
    found = capture.find_window(w.title.upper())
    assert found is not None and w.title.casefold() in found.title.casefold()
    assert capture.find_window("no such window ☃ xyzzy 12345") is None


def test_grab_window():
    wins = [w for w in capture.list_windows() if w.width >= 50 and w.height >= 50]
    if not wins:
        pytest.skip("no visible windows")
    data = capture.grab_window(wins[0].title, max_width=200)
    assert data[:2] == b"\xff\xd8"
    with pytest.raises(ValueError):
        capture.grab_window("no such window ☃ xyzzy 12345")


def test_mcp_tools_registered():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"list_monitors", "list_windows", "screenshot"} <= names


def test_mcp_list_windows_tool():
    out = server.list_windows()
    assert all({"title", "width", "height"} <= set(d) for d in out)
