"""The settings panel, the history's extra buttons, and remembered preferences (all fakes)."""

from __future__ import annotations

import itertools
import json
from types import SimpleNamespace

import pytest
from faketk import FakeTk, install, wait_for, z_order

from gamecoach_mcp import server
from gamecoach_mcp.sidekick import chatbox, indicator, settingspanel, shapes, shutter, tkhost
from gamecoach_mcp.sidekick.config import IndicatorConfig
from gamecoach_mcp.sidekick.layout import Layout, Layouts, Prefs, load_layouts, save_layouts
from gamecoach_mcp.sidekick.placement import Custom, beside

GAME = "Halo"
AREA = {"left": 0, "top": 0, "width": 1920, "height": 1080}
PRESS, RELEASE = "<ButtonPress-1>", "<ButtonRelease-1>"


@pytest.fixture
def played(monkeypatch):
    sounds: list[float] = []
    monkeypatch.setattr(shutter, "play_shutter", sounds.append)
    return sounds


@pytest.fixture
def fake_tk(monkeypatch, played):
    monkeypatch.setattr(chatbox, "CLICK_GUARD_SECONDS", 0)
    yield install(monkeypatch)
    tkhost.shutdown_shared_host()
    assert FakeTk.leaked_timers == 0


@pytest.fixture
def make(tmp_path, fake_tk):
    made = []

    def _make(clear=None, **cfg):
        path = tmp_path / "state.json"
        ind = indicator.Indicator(IndicatorConfig(**cfg), path, True, clear_drawing=clear)
        made.append(ind)
        return ind

    yield _make
    for ind in made:
        ind.close()


def settle(ind):
    for _ in range(3):  # what a click posts may post again
        ind._host.submit(lambda root: None).result(timeout=2)


def run(ind, fn):
    return ind._host.submit(lambda root: fn()).result(timeout=2)


def win(kind):
    [found] = [w for r in FakeTk.instances for w in r.windows if w.name == f"GameCoach {kind}"]
    return found


def fire(ind, kind, event, x=0, y=0):
    handler = win(kind).bindings[event]
    run(ind, lambda: handler(SimpleNamespace(x_root=x, y_root=y)))


def press(ind, kind):
    fire(ind, kind, RELEASE)
    settle(ind)


def click(ind, name, press_only=False):
    left, top, right, bottom = ind.settings.region(name)
    x, y = ind._wins["settings"].rect[:2]
    spot = x + (left + right) // 2, y + (top + bottom) // 2
    fire(ind, "settings", PRESS, *spot)
    if not press_only:
        fire(ind, "settings", RELEASE, *spot)
    settle(ind)


def words():
    return [i["text"] for i in win("settings").children[0].texts()]


def opened(make, **cfg):
    """With the history and the settings open."""
    ind = make(**cfg)
    ind.screenshot_taken(AREA, GAME)
    ind.show_text("msg one")
    ind.show_chat()
    settle(ind)
    press(ind, "gear")
    assert ind.settings.open
    return ind


def clickable(ind):
    return {k for k, w in ind._wins.items() if w.interactive}


# ---- the state file ----------------------------------------------------------------------------


def test_preferences_survive_the_file(tmp_path):
    path = tmp_path / "s.json"
    layouts = Layouts(Layout({}, {}), {}, Prefs(False, None, 0.4))
    assert save_layouts(path, layouts) and load_layouts(path) == layouts
    assert json.loads(path.read_text())["settings"] == {"sound": False, "volume": 0.4}
    assert save_layouts(path, layouts._replace(prefs=Prefs())) and not path.exists()


def test_bad_preferences_fall_back_one_by_one(tmp_path, caplog):
    path = tmp_path / "s.json"
    path.write_text('{"settings": {"sound": 1, "notice": false, "volume": "loud", "new": 3}}')
    assert load_layouts(path).prefs == Prefs(None, False, None)
    assert "ignoring the bad sound" in caplog.text and "ignoring the bad volume" in caplog.text
    path.write_text('{"settings": {"volume": 7}}')
    assert load_layouts(path).prefs.volume == 1
    for bad in ("[]", "null", "3"):
        path.write_text('{"popups": {"badge": {"x": 0, "y": 1}}, "settings": ' + bad + "}")
        assert load_layouts(path) == Layouts(Layout({"badge": Custom(0, 1)}, {}), {})


def test_preferences_win_over_the_config_in_every_game(make, played):
    ind = make(volume=0.5)
    assert ind.choose(volume=0.2, notice=False)
    ind.screenshot_taken(AREA, GAME)
    ind.set_text_size(30)
    again = make(volume=0.5, sound=True)
    assert (again.volume, again.notice, again.sound) == (0.2, False, True)
    again.screenshot_taken(AREA, "Doom")
    settle(again)
    assert played == [0.2, 0.2] and "toast" not in again._wins and again.text_size == 20


# ---- the history's buttons ---------------------------------------------------------------------


def test_the_history_has_four_buttons_and_the_popup_two(make):
    ind = make()
    ind.show_text("msg")
    settle(ind)
    assert clickable(ind) == {"bar", "close", "history"}
    compact = ind._wins["text"].rect
    ind.show_chat()
    settle(ind)
    assert clickable(ind) == {"bar", "close", "history", "move", "gear", "chat"}
    x, y, width, _ = ind._wins["chat"].rect
    spots = [ind._wins[k].rect for k in ("gear", "move", "history", "close")]
    assert all(a[0] + a[2] < b[0] for a, b in itertools.pairwise(spots))
    assert spots[-1][0] + spots[-1][2] == x + width - 3 and all(s[1] == y + 3 for s in spots)
    press(ind, "history")
    assert clickable(ind) == {"bar", "close", "history"} and ind._wins["text"].rect == compact
    assert win("gear").alpha == win("move").alpha == 0


def test_move_starts_drag_mode_and_the_history_comes_back(make):
    ind = make()
    for i in range(60):
        ind.show_text(f"msg {i:03}")
    ind.show_chat()
    settle(ind)
    wheel = win("chat").bindings["<MouseWheel>"]
    run(ind, lambda: wheel(SimpleNamespace(delta=600)))
    offset = ind.chat_box.panel.offset
    press(ind, "move")
    assert ind.moving_popups and not ind.history_open and win("done").alpha
    ind.finish_drag()
    settle(ind)
    assert ind.history_open and win("chat").alpha and ind.chat_box.panel.offset == offset
    assert "gear" in clickable(ind)
    ind.start_drag()  # asked of the coach instead: as before, back to the small pop-up
    ind.finish_drag()
    settle(ind)
    assert not ind.history_open and win("text").alpha


def test_the_history_comes_back_after_the_text_ran_out_but_not_if_closed(make, monkeypatch):
    monkeypatch.setattr(chatbox, "text_seconds", lambda text: 0.02)
    ind = make()
    ind.show_text("msg")
    ind.show_chat()
    settle(ind)
    press(ind, "move")
    assert wait_for(lambda: ind.chat_box.expiry is None)
    ind.finish_drag()
    settle(ind)
    assert ind.history_open
    press(ind, "move")
    ind.show_chat(False)
    ind.finish_drag()
    settle(ind)
    assert not ind.history_open


def test_closing_in_drag_mode_does_not_reopen_anything(make):
    ind = make()
    ind.show_chat()
    settle(ind)
    press(ind, "move")
    ind.close()
    assert not ind.history_open and all(w.destroyed for w in FakeTk.instances[0].windows)


# ---- opening and closing -----------------------------------------------------------------------


def test_the_gear_opens_and_closes_it_beside_the_history(make, fake_tk):
    ind = opened(make)
    box, chat, bar = (ind._wins[k].rect for k in ("settings", "chat", "badge"))
    assert box[0] >= chat[0] + chat[2] and box[0] + box[2] <= 1920 and box[1] + box[3] <= 1080
    assert bar[1] + bar[3] <= box[1]
    assert win("settings").hwnd in fake_tk["exclude"]
    assert z_order(fake_tk)[0] == win("settings").hwnd
    press(ind, "gear")
    assert not ind.settings.open and win("settings").alpha == 0
    assert not ind._wins["settings"].interactive and ind.history_open
    press(ind, "gear")
    click(ind, "close")
    assert not ind.settings.open and ind.history_open


@pytest.mark.parametrize("how", ["close", "history", "bar", "move", "show_chat"])
def test_it_goes_with_the_history(make, how):
    ind = opened(make)
    if how == "show_chat":
        ind.show_chat(False)
        settle(ind)
    else:
        press(ind, how)
    assert not ind.settings.open and "settings" not in clickable(ind)


def test_opening_click_is_not_a_choice_and_only_whole_clicks_count(make, monkeypatch):
    ind = opened(make)
    monkeypatch.setattr(chatbox, "CLICK_GUARD_SECONDS", 60)
    click(ind, "sound")
    assert ind.sound
    monkeypatch.setattr(chatbox, "CLICK_GUARD_SECONDS", 0)
    click(ind, "sound", press_only=True)
    fire(ind, "settings", RELEASE, *ind._wins["settings"].rect[:2])  # let go elsewhere
    assert ind.sound


@pytest.mark.parametrize("size", [(300, 200), (800, 600), (1280, 720), (1920, 1080), (3840, 2160)])
def test_it_fits_any_screen(make, size):
    ind = make()
    ind.screenshot_taken({"left": -50, "top": 10, "width": size[0], "height": size[1]})
    ind.show_chat()
    settle(ind)
    press(ind, "gear")
    x, y, width, height = ind._wins["settings"].rect
    assert x >= -50 and y >= 10 and x + width <= size[0] - 50 and y + height <= size[1] + 10
    for left, top, right, bottom in ind.settings._regions.values():
        assert 0 <= left < right <= width and 0 <= top < bottom <= height


def test_beside_takes_the_first_free_side():
    area, anchor = (0, 0, 1000, 800), (300, 300, 400, 200)
    assert beside(area, anchor, 200, 100) == (708, 300)
    assert beside(area, anchor, 200, 100, [(700, 0, 300, 800)]) == (92, 300)
    assert beside(area, anchor, 600, 100) == (300, 508)
    assert beside(area, anchor, 600, 100, [(0, 500, 1000, 300)]) == (300, 192)
    assert beside(area, anchor, 900, 700, below=40) == (0, 100)
    assert beside(area, (990, 700, 10, 100), 200, 300) == (782, 500)  # slides along the edge


# ---- the choices -------------------------------------------------------------------------------


def test_text_size_buttons_do_not_move_under_the_pointer(make):
    ind = opened(make)
    before, spot = ind._wins["settings"].rect, ind.settings.region("text+")
    click(ind, "text+")
    assert ind.text_size == 24 and "24" in words()
    assert ind._wins["settings"].rect == before and ind.settings.region("text+") == spot
    click(ind, "text-")
    assert ind.text_size == 20
    assert load_layouts(ind.state_path).games[GAME].text_size == 20
    ind.set_text_size(72)  # from elsewhere: shown too
    settle(ind)
    assert "72" in words()
    click(ind, "text+")
    assert ind.text_size == 72


def test_sound_volume_and_notice(make, played):
    ind = opened(make)
    played.clear()
    click(ind, "volume+")
    assert ind.volume == 0.4 and played == [0.4] and "40%" in words()
    click(ind, "sound")
    assert not ind.sound and "Off" in words()
    click(ind, "volume-")
    assert ind.volume == 0.3 and played == [0.4]
    for _ in range(5):
        click(ind, "volume-")
    assert ind.volume == 0 and "0%" in words()
    click(ind, "notice")
    assert not ind.notice and not ind.enabled("toast")
    assert load_layouts(ind.state_path).prefs == Prefs(False, False, 0)
    ind.screenshot_taken(AREA, GAME)
    assert played == [0.4]


@pytest.mark.parametrize(
    ("volume", "up", "down"), [(0.35, 0.4, 0.3), (0.3, 0.4, 0.2), (1, 1, 0.9), (0, 0.1, 0)]
)
def test_volume_steps(volume, up, down):
    assert settingspanel._step(volume, 1) == up and settingspanel._step(volume, -1) == down


def test_clearing_goes_through_the_one_who_drew(make):
    calls = []
    ind = opened(lambda **cfg: make(clear=lambda: calls.append(1), **cfg))
    click(ind, "clear")
    assert calls == [1]


def test_clearing_through_the_server_stops_its_watcher(make, monkeypatch):
    ind = make(clear=server._clear_drawing)
    annotator = server.Annotator(lambda: ind, lambda area: 1 / 0, lambda hwnd: None)
    monkeypatch.setattr(server, "_annotator", annotator)
    drawing = ([shapes.Shape("box", ((9, 9), (20, 20)))], (0, 0, 99, 99), 60)
    ind.show_drawing(*drawing)
    annotator._start(annotate_drawing(drawing, annotator))
    stop = annotator._stop
    ind.show_chat()
    settle(ind)
    press(ind, "gear")
    click(ind, "clear")
    assert stop.is_set() and not annotator.drawn and win("drawing").alpha == 0


def annotate_drawing(drawing, annotator):
    from gamecoach_mcp.sidekick.annotate import _Drawing

    drawn, area, seconds = drawing
    return _Drawing(tuple(drawn), area, 0, True, annotator._clock() + seconds)


def test_default_places_needs_a_second_click(make):
    ind = opened(make)
    ind._update_places({"badge": Custom(0, 1)}, {"badge": 2.0, "chat": None})
    click(ind, "reset")
    assert ind.place_of("badge") == Custom(0, 1)
    assert any("again" in w for w in words())
    click(ind, "sound")  # something else: not meant after all
    click(ind, "reset")
    assert ind.place_of("badge") == Custom(0, 1)
    click(ind, "reset")
    assert ind.position == "top-center" and ind.size_of("badge") is None
    assert not any("again" in w for w in words())


def test_move_from_the_settings(make):
    ind = opened(make)
    click(ind, "move")
    assert ind.moving_popups and not ind.settings.open
    ind.finish_drag()
    settle(ind)
    assert ind.history_open and not ind.settings.open


def test_rows_follow_what_is_turned_on(make):
    names = {r.name for r in make().settings.rows()}
    assert names == {"text", "sound", "volume", "notice", "clear", "move", "reset"}
    bare = make(text=False, badge=False, flash=False, drawing=False).settings.rows()
    assert [r.name for r in bare] == ["sound", "volume", "notice"]


def test_a_failed_save_still_applies_and_says_so(make, tmp_path):
    ind = opened(make)
    path = ind.layouts.path
    ind.layouts.path = tmp_path / "missing" / "s.json"
    click(ind, "sound")
    assert not ind.sound and settingspanel.UNSAVED in words()
    ind.layouts.path = path
    click(ind, "sound")
    assert ind.sound and settingspanel.TITLE in words()


# ---- failures and the rest ---------------------------------------------------------------------


@pytest.mark.parametrize("stage", ["open", "click", "change"])
def test_a_drawing_failure_leaves_nothing_clickable(make, monkeypatch, stage):
    ind = make()
    ind.show_chat()
    settle(ind)
    if stage != "open":
        press(ind, "gear")
        spot = [v + 5 for v in ind.settings.region("sound")[:2]]
        x, y = (a + b for a, b in zip(spot, ind._wins["settings"].rect[:2], strict=True))
    monkeypatch.setattr(ind.settings, "_draw", lambda *a: 1 / 0)
    if stage == "open":
        with pytest.raises(ZeroDivisionError):
            press(ind, "gear")
    elif stage == "click":
        fire(ind, "settings", PRESS, x, y)
        with pytest.raises(ZeroDivisionError):
            fire(ind, "settings", RELEASE, x, y)
    else:
        ind.set_text_size(30)
    settle(ind)
    assert not ind.settings.open and "settings" not in clickable(ind)
    assert win("settings").alpha in (0, 0.0) and ind.settings._raiser is None


def test_it_stays_in_front_without_the_bar(make, fake_tk, monkeypatch):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    ind = opened(make, badge=False)
    fake_tk["raise"].clear()
    hwnd = win("settings").hwnd
    assert wait_for(lambda: fake_tk["raise"].count(hwnd) >= 4)
    assert run(ind, lambda: z_order(fake_tk))[0] == hwnd


def test_it_shows_the_values_of_the_game_in_use(make):
    ind = opened(make)
    click(ind, "text+")
    ind.screenshot_taken({"left": 1920, "top": 0, "width": 1280, "height": 720}, "Doom")
    settle(ind)
    assert "20" in words() and ind._wins["settings"].rect[0] >= 1920


def test_the_position_tool_knows_the_notice_is_off(make, monkeypatch):
    ind = make(badge=False)
    monkeypatch.setattr(server, "_indicator", ind)
    ind.choose(notice=False)
    assert "both turned off" in server.set_indicator_position("top left")
