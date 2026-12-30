"""A pop-up layout per game (all fakes; no window title is read from the real desktop)."""

from __future__ import annotations

import json

import pytest
from faketk import FakeTk, install, wait_for

from gamecoach_mcp import capture, server
from gamecoach_mcp.capture import WindowInfo
from gamecoach_mcp.capturer import Capturer
from gamecoach_mcp.sidekick import indicator, shutter, tkhost
from gamecoach_mcp.sidekick.config import IndicatorConfig
from gamecoach_mcp.sidekick.gamelayouts import GameLayouts
from gamecoach_mcp.sidekick.layout import Layout, Layouts, load_layouts, save_layouts
from gamecoach_mcp.sidekick.placement import Box, Custom, Preset

AREA = {"left": 0, "top": 0, "width": 1920, "height": 1080}
POE, HALO = "Path of Exile 2", "Halo"


class Desktop:
    """Which windows are open, front to back."""

    def __init__(self, *titles):
        self.titles = list(titles)

    def __call__(self, wanted):
        return next((t for t in self.titles if t in wanted), None)


@pytest.fixture
def fake_tk(monkeypatch):
    monkeypatch.setattr(shutter, "play_shutter", lambda volume: None)
    yield install(monkeypatch)
    tkhost.shutdown_shared_host()
    assert FakeTk.leaked_timers == 0


@pytest.fixture
def make(tmp_path, fake_tk):
    made = []

    def _make(desktop=None, **cfg):
        ind = indicator.Indicator(
            IndicatorConfig(**cfg), tmp_path / "state.json", True, desktop or Desktop()
        )
        made.append(ind)
        return ind

    yield _make
    for ind in made:
        ind.close()


def settle(ind):
    ind._host.submit(lambda root: None).result(timeout=2)


def places(ind):
    return {k: ind.place_of(k) for k in ("badge", "text")}


# ---- the state file ----------------------------------------------------------------------------


def test_file_round_trip_with_games(tmp_path):
    path = tmp_path / "s.json"
    layouts = Layouts(
        Layout({"badge": Preset("top-left", 5)}, {"badge": 1.5}),
        {POE: Layout({"text": Custom(0.1, 0.2)}, {"text": Box(0.4, 0.3)}, 30), HALO: Layout({}, {})},
    )
    assert save_layouts(path, layouts) and load_layouts(path) == layouts
    assert save_layouts(path, layouts._replace(shared=Layout({}, {}), games={}))
    assert not path.exists()


def test_a_version_2_file_becomes_the_shared_layout(tmp_path):
    path = tmp_path / "s.json"
    path.write_text('{"version": 2, "popups": {"badge": {"x": 0, "y": 0.5}}, "text_size": 24}')
    games = GameLayouts(path)
    games.use(POE)
    assert games.current == Layout({"badge": Custom(0, 0.5)}, {}, 24) and games.games == []


@pytest.mark.parametrize("bad", [5, None, [], {"popups": 3}, "x"])
def test_one_bad_game_does_not_lose_the_others(tmp_path, bad):
    path = tmp_path / "s.json"
    good = {"popups": {"badge": {"x": 0, "y": 1}, "toast": "bad"}, "text_size": "big"}
    path.write_text(json.dumps({"version": 3, "popups": {}, "games": {HALO: bad, POE: good}}))
    assert load_layouts(path).games == {POE: Layout({"badge": Custom(0, 1)}, {})}


@pytest.mark.parametrize("bad", ["[]", "7", '"x"', "null"])
def test_bad_games_keep_the_shared_layout(tmp_path, bad):
    path = tmp_path / "s.json"
    path.write_text('{"popups": {"badge": {"x": 0, "y": 1}}, "games": ' + bad + "}")
    assert load_layouts(path) == Layouts(Layout({"badge": Custom(0, 1)}, {}), {})


# ---- switching ---------------------------------------------------------------------------------


def test_each_game_keeps_its_own_layout(make):
    ind = make()
    ind.set_position("bottom-left", target="all")  # no game yet: shared
    ind.screenshot_taken(AREA, POE)
    assert ind.position == "bottom-left" and ind.layouts.games == []
    ind.set_position("top-left", target="all")
    ind.set_text_size(30)
    ind.screenshot_taken(AREA, HALO)
    assert ind.position == "bottom-left" and ind.text_size == 20
    ind.set_position("top-right")
    ind.screenshot_taken(AREA, "  path of   EXILE 2 ")  # spelling does not matter
    assert ind.game == POE and ind.position == "top-left" and ind.text_size == 30
    ind.close()

    again = make(Desktop(HALO, POE))  # after a restart, by the window in front
    again.show_text("hello")
    assert again.game == HALO and again.position == "top-right"


def test_default_in_a_game_is_the_configured_place_not_the_shared_one(make):
    ind = make()
    ind.set_position("bottom-left")
    ind.screenshot_taken(AREA, POE)
    ind.set_position(None, target="all")
    assert ind.position == "top-center"
    ind.close()
    again = make(Desktop(POE))
    again.show_chat()
    assert again.position == "top-center"


def test_switching_moves_what_is_on_screen(make):
    ind = make()
    ind.screenshot_taken(AREA, POE)
    ind.set_position("bottom-left", 0, "text")
    ind.screenshot_taken(AREA, HALO)
    ind.show_text("hello")
    settle(ind)
    before = ind._wins["text"].rect
    ind.screenshot_taken(AREA, POE)
    settle(ind)
    assert ind._wins["text"].rect[:2] != before[:2] and ind._wins["text"].rect[0] == 16


def test_the_game_in_front_wins_even_without_a_layout(make):
    desktop = Desktop(HALO, POE)
    ind = make(desktop)
    ind.screenshot_taken(AREA, POE)
    ind.set_position("top-left")
    ind.screenshot_taken(AREA, HALO)
    ind.show_text("x")
    assert ind.game == HALO  # POE has a layout, but is behind it
    desktop.titles = [POE, HALO]
    ind.screenshot_taken(AREA)  # the whole monitor
    assert ind.game == POE
    desktop.titles = []
    ind.show_text("x")
    assert ind.game == POE  # nothing known is open: no change


def test_the_watched_window_decides(make, monkeypatch):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 5)
    title = [None]
    ind = make(Desktop(HALO))
    ind.screenshot_taken(AREA, HALO)
    ind.set_position("top-right")
    ind.show_watching(lambda: AREA, lambda: title[0])
    assert ind.game == HALO  # its window is not open yet
    title[0] = POE
    wait_for(lambda: ind.game == POE)
    ind.screenshot_taken(AREA, HALO)
    assert ind.game == POE and ind.position == "top-center"
    ind.hide_watching()
    ind.screenshot_taken(AREA, HALO)
    assert ind.game == HALO


def test_drag_mode_saves_for_the_game_it_started_with(make):
    ind = make()
    ind.screenshot_taken(AREA, POE)
    ind.start_drag()
    settle(ind)
    ind.screenshot_taken(AREA, HALO)
    assert ind.game == POE
    ind._host.submit(lambda root: ind._drag_mode._save(root, "text")).result(timeout=2)
    ind.finish_drag()
    settle(ind)
    assert list(load_layouts(ind.state_path).games) == [POE]
    ind.screenshot_taken(AREA, HALO)
    assert ind.game == HALO


def test_failing_to_find_the_game_is_only_logged(make, caplog):
    def broken(titles):
        raise OSError("no desktop")

    ind = make(broken)
    ind.screenshot_taken(AREA, POE)
    assert ind.show_text("hello") > 0 and ind.game == POE
    assert "could not tell which game" in caplog.text


# ---- capture and tools -------------------------------------------------------------------------


def test_front_window_goes_front_to_back(monkeypatch):
    wins = [WindowInfo(i, t, 0, 0, 9, 9) for i, t in enumerate(["Mail", "HALO ", POE])]
    monkeypatch.setattr(capture, "list_windows", lambda: wins)
    assert capture.front_window([POE, HALO]) == HALO
    assert capture.front_window([POE]) == POE and capture.front_window(["Doom"]) is None


def test_the_capturer_names_its_window():
    capturer = Capturer.__new__(Capturer)
    capturer._win = None
    assert capturer.title is None
    capturer._win = WindowInfo(1, POE, 0, 0, 9, 9)
    assert capturer.title == POE


def test_a_window_screenshot_passes_its_title(monkeypatch, make):
    ind = make()
    monkeypatch.setattr(server, "_indicator", ind)
    info = WindowInfo(1, POE, 0, 0, 1920, 1080)
    monkeypatch.setattr(capture, "grab_window_with_info", lambda *a, **k: (b"jpeg", info))
    assert server.screenshot(window_title="exile").data == b"jpeg"
    assert ind.game == POE and ind._last_area == AREA


def test_layout_tool(monkeypatch, make):
    ind = make()
    monkeypatch.setattr(server, "_indicator", ind)
    assert "none yet" in server.popup_layouts() and "No game" in server.popup_layouts()
    ind.screenshot_taken(AREA, POE)
    assert f"the shared layout, for {POE}" in server.popup_layouts()
    assert f"remembered for {POE}" in server.set_indicator_position("top left")
    assert f"remembered for {POE}" in server.set_text_size(30)
    assert f"In use now: {POE}." in server.popup_layouts()
    assert "Nothing changed" in server.popup_layouts(forget="Doom")
    server.popup_layouts(use_for_new_games=True)
    ind.screenshot_taken(AREA, HALO)
    assert ind.position == "top-left" and ind.text_size == 30
    assert "no longer" in server.popup_layouts(forget=POE.upper())
    assert load_layouts(ind.state_path).games == {}


def test_an_unsaved_layout_says_so(monkeypatch, make, tmp_path):
    ind = make()
    monkeypatch.setattr(server, "_indicator", ind)
    ind.screenshot_taken(AREA, POE)
    ind.layouts.path = tmp_path / "missing" / "s.json"
    assert "could not be saved" in server.set_indicator_position("top left")
    assert "could not be saved" in server.popup_layouts(use_for_new_games=True)
