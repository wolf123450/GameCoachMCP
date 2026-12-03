from gamecoach_mcp import capture


def test_list_monitors_has_entries():
    assert len(capture.list_monitors()) >= 1


def test_grab_returns_jpeg():
    data = capture.grab(monitor=1, max_width=320)
    assert data[:2] == b"\xff\xd8"
