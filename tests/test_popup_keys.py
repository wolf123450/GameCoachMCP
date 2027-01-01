"""The keys that open the chat and clear the drawing. No real key or window is read."""

from __future__ import annotations

import pytest

from gamecoach_mcp import capture, server
from gamecoach_mcp.sidekick import indicator, popupkeys
from gamecoach_mcp.sidekick.config import IndicatorConfig
from gamecoach_mcp.sidekick.hotkey import vk_code
from gamecoach_mcp.sidekick.popupkeys import PopupKeys, game_in_front


class Keyboard:
    def __init__(self):
        self.down: set[int] = set()

    def is_down(self, vk):
        return vk in self.down

    def press(self, keys, name):
        self.down.add(vk_code(name))
        keys.poll()
        keys.poll()  # held for a while
        self.down.clear()
        keys.poll()


def test_each_press_acts_once_and_only_with_the_game_in_front():
    board, calls, front = Keyboard(), [], [True]
    keys = PopupKeys(
        {"F7": lambda: calls.append("chat"), "F8": lambda: calls.append("clear")},
        lambda: front[0],
        board.is_down,
    )
    keys.poll()
    board.press(keys, "F7")
    board.press(keys, "F8")
    board.press(keys, "F7")
    assert calls == ["chat", "clear", "chat"]
    front[0] = False
    board.press(keys, "F7")
    assert len(calls) == 3


def test_a_key_held_from_before_is_not_a_press_and_a_failure_does_not_stop_it():
    board, calls = Keyboard(), []

    def fail():
        calls.append(1)
        raise RuntimeError

    keys = PopupKeys({"F7": fail}, lambda: True, board.is_down)
    board.down.add(vk_code("F7"))
    keys.poll()
    assert calls == []
    board.down.clear()
    keys.poll()
    board.press(keys, "F7")
    board.press(keys, "F7")
    assert calls == [1, 1]


def test_game_in_front():
    assert game_in_front("  path of  Exile 2 ", {"Path of Exile 2"})
    assert not game_in_front("Path of Exile 2 - wiki", {"Path of Exile 2"})
    assert not game_in_front(None, {"Path of Exile 2"})
    assert game_in_front("anything", set())


def test_config_checks_the_keys():
    assert IndicatorConfig(chat_key="", clear_key="").chat_key == ""
    with pytest.raises(ValueError, match="chat_key: unsupported hotkey"):
        IndicatorConfig(chat_key="banana")
    with pytest.raises(ValueError, match="must be a key name"):
        IndicatorConfig(clear_key=8)
    with pytest.raises(ValueError, match="different keys"):
        IndicatorConfig(chat_key="f8")


def test_toggle_chat_opens_then_closes(tmp_path, monkeypatch):
    ind = indicator.Indicator(IndicatorConfig(), tmp_path / "s.json", supported=True)
    shown = []
    monkeypatch.setattr(ind, "show_chat", shown.append)
    ind.toggle_chat()
    ind.chat_box.history_open = True
    ind.toggle_chat()
    assert shown == [True, False]
    ind.layouts.use("Halo")
    assert ind.known_games == {"Halo"}


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [({}, {"F7", "F8"}), ({"text": False}, {"F8"}), ({"drawing": False, "chat_key": ""}, set())],
)
def test_server_wires_the_keys(tmp_path, monkeypatch, cfg, expected):
    monkeypatch.setattr(PopupKeys, "start", lambda self: None)
    monkeypatch.setattr(capture, "foreground_title", lambda: "Halo")
    board, done = Keyboard(), []
    monkeypatch.setattr(server, "_clear_drawing", lambda: done.append("F8"))
    monkeypatch.setattr(indicator.Indicator, "toggle_chat", lambda self: done.append("F7"))
    ind = indicator.Indicator(IndicatorConfig(**cfg), tmp_path / "s.json", supported=True)
    ind.layouts.use("Halo")
    keys = server._start_keys(ind)
    keys._is_down = board.is_down
    keys.poll()
    for name in ("F7", "F8"):
        board.press(keys, name)
    assert set(done) == expected


def test_no_keys_off_windows(tmp_path):
    ind = indicator.Indicator(IndicatorConfig(), tmp_path / "s.json", supported=False)
    assert server._start_keys(ind) is None
    assert popupkeys.POLL_SECONDS < 0.1
