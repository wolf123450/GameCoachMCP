"""The text pop-up, drag mode and per-pop-up places (all fakes: nothing is opened)."""

from __future__ import annotations

import asyncio
import ctypes
import json
import sys
from types import SimpleNamespace

import pytest
from faketk import FakeTk, FakeWidget, install, wait_for, z_order

from gamecoach_mcp import capture, server
from gamecoach_mcp.sidekick import chatbox, indicator, placement, shutter, tkhost
from gamecoach_mcp.sidekick.config import IndicatorConfig, load_config
from gamecoach_mcp.sidekick.placement import Custom, Preset

AREA = {"left": 0, "top": 0, "width": 1000, "height": 800}
REAL_WINDOW_ORIGIN = tkhost._window_origin  # before fake_tk replaces it
W, H = 400, 60  # every fake pop-up
PRESS, MOTION, RELEASE = "<ButtonPress-1>", "<B1-Motion>", "<ButtonRelease-1>"


@pytest.fixture
def fake_tk(monkeypatch):
    monkeypatch.setattr(shutter, "play_shutter", lambda volume: None)
    yield install(monkeypatch)
    tkhost.shutdown_shared_host()
    assert FakeTk.leaked_timers == 0


@pytest.fixture
def make(tmp_path, fake_tk):
    made: list[indicator.Indicator] = []

    def _make(**cfg):
        ind = indicator.Indicator(IndicatorConfig(**cfg), tmp_path / "state.json", True)
        made.append(ind)
        return ind

    yield _make
    for ind in made:
        ind.close()


def settle(ind):
    ind._host.submit(lambda root: None).result(timeout=2)


def win(kind):
    [found] = [w for r in FakeTk.instances for w in r.windows if w.name == f"GameCoach {kind}"]
    return found


def exists(kind):
    return any(w.name == f"GameCoach {kind}" for r in FakeTk.instances for w in r.windows)


def xy(kind):
    _, x, y = win(kind).geom.split("+")
    return int(x), int(y)


def label(kind):
    return next(c for c in win(kind).children if "text" in c.opts)


def fire(ind, kind, event, x=0, y=0):
    handler = win(kind).bindings[event]
    ind._host.submit(lambda root: handler(SimpleNamespace(x_root=x, y_root=y))).result(timeout=2)


def drag(ind, kind, dx, dy):
    fire(ind, kind, PRESS, 100, 100)
    fire(ind, kind, MOTION, 100 + dx // 2, 100 + dy // 2)
    fire(ind, kind, RELEASE, 100 + dx, 100 + dy)


def click_done(ind):
    x, y = xy("done")
    fire(ind, "done", PRESS, x + 5, y + 5)
    fire(ind, "done", RELEASE, x + 5, y + 5)


def saved(ind):
    if not ind.state_path.exists():
        return {}
    return json.loads(ind.state_path.read_text())["popups"]


def watching(ind, area=AREA):
    ind.screenshot_taken(area)  # also sets the last captured area
    ind.show_watching(lambda: dict(area))


# ---- configuration and places ------------------------------------------------------------------


def test_text_settings_have_defaults():
    cfg = IndicatorConfig()
    assert (cfg.text, cfg.text_position, cfg.text_offset_percent) == (True, "bottom-center", 18)
    assert cfg.text_size == 20


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ("text = 1", "text must be true or false"),
        ("text_size = 4", "text_size must be a number"),
        ("text_size = true", "text_size must be a number"),
        ("text_position = 'left'", "text_position: unknown position"),
        ("text_offset_percent = 41", "text_offset_percent must be"),
    ],
)
def test_bad_text_settings_are_rejected(tmp_path, toml, message):
    path = tmp_path / "s.toml"
    path.write_text(f"[indicator]\n{toml}\n")
    with pytest.raises(ValueError, match=message):
        load_config(path)


def test_custom_places_stay_inside_and_survive_a_resize():
    small, big = (0, 0, 1000, 800), (-3840, 0, 3840, 2160)
    spot = placement.to_custom(small, 300, 370, W, H)
    assert spot == Custom(0.5, 0.5)
    assert placement.locate(spot, big, 800, 100) == (-3840 + 1520, 1030)  # still centred
    for x, y in ((-50, -50), (5000, 5000)):
        x, y = placement.locate(placement.to_custom(small, x, y, W, H), small, W, H)
        assert 0 <= x <= 600 and 0 <= y <= 740
    assert placement.to_custom((0, 0, 100, 40), 0, 0, W, H) == Custom(0.5, 0.5)
    assert placement.locate(Custom(1, 1), (10, 20, 100, 40), W, H) == (10, 20)  # too big
    assert placement.locate(Preset("top-left"), (0, 0, 300, 50), W, H) == (0, 0)


def test_state_file_entries_fall_back_one_by_one(make, tmp_path, caplog):
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "popups": {
                    "badge": {"position": "top-left"},
                    "toast": {"x": "left", "y": 0},
                    "text": {"x": 7, "y": 0.25},
                },
            }
        )
    )
    ind = make()
    assert ind.place_of("badge") == Preset("top-left", 0)
    assert ind.place_of("toast") == Preset("top-center", 0)
    assert ind.place_of("text") == Custom(1, 0.25)
    assert "ignoring the bad toast place" in caplog.text


@pytest.mark.parametrize(
    "content",
    ['{"popups": 3}', '{"popups": {"badge": []}}', '{"popups": {"badge": {"x": NaN, "y": 0}}}'],
)
def test_corrupt_new_state_uses_the_config(make, tmp_path, content):
    (tmp_path / "state.json").write_text(content)
    assert make().place_of("badge") == Preset("top-center", 0)


def test_old_state_file_applies_to_badge_and_toast_only(make, tmp_path):
    (tmp_path / "state.json").write_text('{"position": "top-left", "offset_percent": 5}')
    ind = make()
    assert ind.place_of("badge") == ind.place_of("toast") == Preset("top-left", 5)
    assert ind.place_of("text") == Preset("bottom-center", 18)


def test_set_position_targets(make):
    ind = make()
    ind.set_position("top-left", target="text")
    assert ind.place_of("text") == Preset("top-left", 0) and list(saved(ind)) == ["text"]
    ind.set_position("bottom-left", target="text")
    assert ind.place_of("text") == Preset("bottom-left", 18)  # same edge keeps the HUD gap
    ind.set_position("", 10, "text")
    assert ind.place_of("text") == Preset("bottom-left", 10)
    ind.set_position("top-right", target="all")
    assert set(saved(ind)) == {"badge", "toast", "text"}
    ind.set_position(None)
    assert set(saved(ind)) == {"text"}
    ind.set_position(None, target="text")
    assert not ind.state_path.exists() and ind.place_of("text") == Preset("bottom-center", 18)
    with pytest.raises(ValueError, match="unknown popup"):
        ind.set_position("top-left", target="clock")


def test_empty_position_keeps_each_popups_own_preset(make):
    ind = make()
    ind.set_position("", 12, "all")
    assert ind.place_of("badge") == ind.place_of("toast") == Preset("top-center", 12)
    assert ind.place_of("text") == Preset("bottom-center", 12)


def test_a_preset_replaces_a_dragged_place(make, tmp_path):
    (tmp_path / "state.json").write_text('{"popups": {"badge": {"x": 0.1, "y": 0.1}}}')
    ind = make()
    assert ind.position == "custom" and ind.offset_percent == 0
    for position in ("", "  "):
        with pytest.raises(ValueError, match="dragging"):
            ind.set_position(position, 5)
    ind.set_position("top-left")
    assert ind.place_of("badge") == ind.place_of("toast") == Preset("top-left", 0)


# ---- the text pop-up ---------------------------------------------------------------------------


def test_reading_time_is_bounded():
    assert chatbox.text_seconds("hi") == 34
    assert chatbox.text_seconds("x" * 150) == 45
    assert chatbox.text_seconds("x" * 5000) == 180


def test_text_shows_replaces_and_hides(make, fake_tk):
    ind = make()
    assert ind.show_text("  Rotate   to B\nnow  ") == 34
    settle(ind)
    text = win("text")
    assert label("text").opts["text"] == "Rotate to B now"
    assert text.alpha == indicator._TEXT_ALPHA and fake_tk["draggable"][text.hwnd] is False
    assert text.hwnd in fake_tk["exclude"]
    assert xy("text") == (760, 1080 - H - 16 - round(1080 * 0.18))  # bottom centre, above the HUD
    assert label("text").opts["wraplength"] == int(1920 * 0.45)
    assert label("text").opts["font"] == ("Segoe UI", -27, "bold")
    ind.show_text("Second line")
    settle(ind)
    assert label("text").opts["text"] == "Second line" and len(text.pending) <= 4
    assert ind.show_text("   ") == 0
    settle(ind)
    assert text.alpha == 0.0


def test_text_expires_and_a_new_one_restarts_the_clock(make, monkeypatch):
    monkeypatch.setattr(chatbox, "TEXT_MIN_SECONDS", 0.3)
    monkeypatch.setattr(chatbox, "TEXT_LEAD_SECONDS", 0)
    ind = make()
    ind.show_text("one")
    ind.show_text("two")
    settle(ind)
    assert win("text").alpha == indicator._TEXT_ALPHA
    assert wait_for(lambda: win("text").alpha == 0.0)


def test_text_scales_with_the_captured_area_at_4k(make):
    ind = make()
    ind.screenshot_taken({"left": 0, "top": 0, "width": 3840, "height": 2160})
    ind.show_text("big")  # not watching: the last captured area
    settle(ind)
    assert label("text").opts["font"][1] == -53
    assert xy("text") == ((3840 - W) // 2, 2160 - H - 16 - round(2160 * 0.18))


def test_long_text_is_cut_to_the_height_limit(make, monkeypatch):
    monkeypatch.setattr(FakeWidget, "chars_per_line", 40)
    ind = make()
    words = " ".join(f"word{i}" for i in range(2000))
    assert ind.show_text(words) == 180
    settle(ind)
    shown = label("text").opts["text"]
    assert shown.endswith("\u2026") and words.startswith(shown[:-1])
    assert words[len(shown) - 1] == " "  # cut between words
    assert label("text").winfo_reqheight() <= 1080 * 0.3
    assert len(shown) > 300  # and as much as fits
    ind.show_text("x" * 3000)  # one endless word
    settle(ind)
    assert label("text").opts["text"].endswith("\u2026")


def test_text_turned_off_or_unsupported(make, tmp_path):
    assert make(text=False).show_text("hi") is None
    other = indicator.Indicator(IndicatorConfig(), tmp_path / "x.json", supported=False)
    assert other.show_text("hi") is None and other.start_drag() == ()
    assert not FakeTk.instances


def test_text_dodges_a_badge_on_the_same_preset(make):
    ind = make()
    ind.set_position("top-center", 0, "text")
    watching(ind)
    ind.show_text("hi")
    settle(ind)
    assert xy("text") == (300, 16 + H + 8)


# ---- drag mode ---------------------------------------------------------------------------------


def test_drag_mode_shows_all_three_and_done_restores(make, fake_tk):
    ind = make()
    assert ind.start_drag() == ("badge", "toast", "text")
    settle(ind)
    assert ind.moving_popups
    for kind in ("badge", "toast", "text", "done"):
        w = win(kind)
        assert w.alpha > 0 and fake_tk["draggable"][w.hwnd] is True
        assert w.hwnd in fake_tk["exclude"]
    assert all("drag me" in label(k).opts["text"].lower() for k in ("badge", "toast", "text"))
    assert win("badge").opts["cursor"] == "fleur"
    assert label("toast").opts["highlightbackground"] == indicator._DRAG
    assert xy("toast") == (760, 16 + H + 8)  # below the sample badge
    click_done(ind)
    assert not ind.moving_popups
    for kind in ("badge", "toast", "text", "done"):
        w = win(kind)
        assert w.alpha == (indicator._BADGE_ALPHA if kind == "badge" else 0.0)
        assert fake_tk["draggable"][w.hwnd] is False and not w.bindings
        assert w.opts["cursor"] == ""
    assert label("toast").opts["text"] == "GameCoach took a screenshot"
    assert saved(ind) == {}  # nothing was moved


def test_a_stray_click_does_not_end_drag_mode(make):
    ind = make()
    ind.start_drag()
    settle(ind)
    x, y = xy("done")
    assert x > AREA["left"] + AREA["width"] * 3 // 4  # clear of the middle, where games are clicked
    fire(ind, "done", RELEASE, x + 5, y + 5)  # pressed somewhere else
    assert ind.moving_popups
    fire(ind, "done", PRESS, x + 5, y + 5)
    fire(ind, "done", RELEASE, x - 50, y + 5)  # let go somewhere else
    assert ind.moving_popups
    click_done(ind)
    assert not ind.moving_popups


def test_each_popup_drags_on_its_own_and_is_saved_at_once(make):
    ind = make()
    ind.start_drag()
    settle(ind)
    before = {k: xy(k) for k in ("badge", "toast", "text")}
    drag(ind, "text", -200, -100)
    assert list(saved(ind)) == ["text"]
    assert xy("text") == (before["text"][0] - 200, before["text"][1] - 100)
    assert (xy("badge"), xy("toast")) == (before["badge"], before["toast"])
    drag(ind, "badge", 100, 300)  # the toast was dodging it: it stays put, not back to the edge
    assert set(saved(ind)) == {"text", "badge", "toast"}
    assert xy("badge") == (before["badge"][0] + 100, 316) and xy("toast") == before["toast"]
    drag(ind, "toast", 5000, -5000)  # clamped inside the screen
    assert xy("toast") == (1920 - W, 0) and saved(ind)["toast"] == {"x": 1.0, "y": 0.0}
    ind.finish_drag()
    settle(ind)
    ind.screenshot_taken(None)
    ind.show_watching(None)
    settle(ind)
    assert xy("toast") == (1920 - W, 0) and xy("badge") == (before["badge"][0] + 100, 316)
    again = make()
    assert again.place_of("toast") == Custom(1, 0)


def test_a_click_without_movement_saves_nothing(make):
    ind = make()
    ind.start_drag()
    settle(ind)
    fire(ind, "badge", MOTION, 500, 500)  # no press yet
    drag(ind, "badge", 1, 1)
    assert saved(ind) == {} and xy("badge") == (760, 16)


def test_a_drag_under_way_is_saved_when_mode_ends(make):
    ind = make()
    ind.start_drag()
    settle(ind)
    fire(ind, "badge", PRESS, 0, 0)
    fire(ind, "badge", MOTION, 0, 200)
    assert saved(ind) == {}
    ind.close()
    assert saved(ind)["badge"]["y"] > 0 and win("badge").destroyed


def test_drag_mode_times_out(make, fake_tk, monkeypatch):
    monkeypatch.setattr(indicator, "DRAG_TIMEOUT_MS", 150)
    ind = make()
    ind.start_drag()
    assert wait_for(lambda: exists("done") and win("done").alpha == 0.0 and not ind.moving_popups)
    assert fake_tk["draggable"][win("badge").hwnd] is False
    assert ind.finish_drag() is False


def test_starting_twice_keeps_one_drag_mode(make):
    ind = make()
    ind.start_drag()
    ind.start_drag()
    settle(ind)
    drag(ind, "badge", 50, 50)
    ind.finish_drag()
    settle(ind)
    assert not win("badge").bindings


def test_watching_starts_and_stops_during_drag_mode(make, fake_tk, monkeypatch):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    ind = make()
    ind.start_drag()
    ind.show_watching(lambda: dict(AREA))
    settle(ind)
    badge = win("badge")
    assert label("badge").opts["text"] == "GameCoach watching: drag me"
    fire(ind, "badge", PRESS, 0, 0)
    fire(ind, "badge", MOTION, 30, 40)
    held = xy("badge")
    assert wait_for(lambda: label("badge").opts["bg"] == indicator._BG)
    assert xy("badge") == held  # following does not pull it out of the player's hand
    assert fake_tk["draggable"][badge.hwnd] is True  # show did not make it click-through
    fire(ind, "badge", RELEASE, 30, 40)
    ind.hide_watching()
    settle(ind)
    assert badge.alpha == indicator._BADGE_ALPHA and label("badge").opts["text"] == "GameCoach: drag me to move"
    ind.show_watching(lambda: dict(AREA))
    click_done(ind)
    assert badge.alpha == indicator._BADGE_ALPHA  # capturing: the badge stays
    assert label("badge").opts["text"] == "GameCoach is watching"
    assert fake_tk["draggable"][badge.hwnd] is False
    ind.hide_watching()
    settle(ind)
    assert label("badge").opts["text"] == "GameCoach is not watching"


def test_watching_that_stops_before_drag_mode_ends_is_said_after_it(make, monkeypatch):
    monkeypatch.setattr(indicator, "NOTE_MS", 10)
    ind = make()
    watching(ind)
    ind.start_drag()
    ind.hide_watching()
    ind.finish_drag()
    settle(ind)
    assert wait_for(lambda: label("badge").opts["text"] == "GameCoach is not watching")


def test_screenshot_during_drag_keeps_the_sample_up(make, monkeypatch):
    monkeypatch.setattr(indicator, "TOAST_MS", 30)
    monkeypatch.setattr(indicator, "FLASH_MS", 10)
    ind = make()
    ind.start_drag()
    ind.screenshot_taken(AREA)
    settle(ind)
    assert wait_for(lambda: not ind._toast_visible)
    settle(ind)
    assert win("toast").alpha == indicator._TOAST_ALPHA
    ind.finish_drag()
    settle(ind)
    assert win("toast").alpha == 0.0


def test_text_during_drag_is_shown_and_stays_after(make, monkeypatch):
    monkeypatch.setattr(chatbox, "TEXT_MIN_SECONDS", 0.3)
    monkeypatch.setattr(chatbox, "TEXT_LEAD_SECONDS", 0)
    ind = make()
    ind.start_drag()
    ind.show_text("Push now")
    settle(ind)
    assert label("text").opts["text"] == "Push now"
    assert label("text").opts["highlightbackground"] == indicator._DRAG
    assert wait_for(lambda: "Drag me" in label("text").opts["text"])
    assert win("text").alpha == indicator._TEXT_ALPHA
    ind.show_text("Again")
    ind.finish_drag()
    settle(ind)
    assert win("text").alpha == indicator._TEXT_ALPHA
    assert label("text").opts["highlightbackground"] == indicator._BG
    assert wait_for(lambda: win("text").alpha == 0.0)


def test_only_enabled_popups_are_offered(make):
    ind = make(flash=False)
    assert ind.start_drag() == ("badge", "text")
    settle(ind)
    assert not exists("toast")
    ind.finish_drag()
    assert make(badge=False, flash=False, text=False).start_drag() == ()


def test_a_click_that_takes_focus_gives_it_back(make, fake_tk, monkeypatch):
    ind = make()
    ind.start_drag()
    settle(ind)
    hwnd = win("badge").hwnd
    assert wait_for(lambda: not win("done").pending - {ind._drag_mode.timeout_job, ind._drag_mode.raise_job})  # mapping is over
    monkeypatch.setattr(tkhost, "_foreground_window", lambda: hwnd)
    fake_tk["restore"].clear()
    fire(ind, "badge", PRESS)
    assert fake_tk["restore"] == [(0xBEEF, hwnd)]


def test_a_broken_drag_start_leaves_nothing_clickable(make, fake_tk, monkeypatch, caplog):
    def boom(*a):
        raise RuntimeError("boom")

    ind = make()
    monkeypatch.setattr(indicator.Indicator, "_build_done", boom)
    ind.start_drag()
    settle(ind)
    assert wait_for(lambda: "could not start drag mode" in caplog.text)
    assert not ind.moving_popups
    settle(ind)
    assert {h for h, takes in fake_tk["draggable"].items() if takes} == {win("bar").hwnd}


def test_window_styles_only_drop_click_through_for_dragging(monkeypatch):
    style = [tkhost._WS_EX_APPWINDOW]
    user32 = SimpleNamespace(
        GetWindowLongPtrW=lambda hwnd, index: style[0],
        SetWindowLongPtrW=lambda hwnd, index, value: style.__setitem__(0, value),
    )
    monkeypatch.setattr(tkhost.sys, "platform", "win32")
    monkeypatch.setattr(tkhost, "_user32", lambda: user32)
    tkhost._set_draggable(1)
    assert style[0] & tkhost._WS_EX_NOACTIVATE
    assert not style[0] & (tkhost._WS_EX_TRANSPARENT | tkhost._WS_EX_APPWINDOW)
    tkhost._set_click_through(1)
    assert style[0] & tkhost._WS_EX_TRANSPARENT and style[0] & tkhost._WS_EX_NOACTIVATE


# ---- server tools ------------------------------------------------------------------------------


@pytest.fixture
def served(make, monkeypatch):
    def _served(**cfg):
        ind = make(**cfg)
        monkeypatch.setattr(server, "_indicator", ind)
        return ind

    return _served


def test_show_text_tool(served):
    ind = served()
    assert server.show_text("Nice one") == "Showing it for 34 s."
    settle(ind)
    assert win("text").alpha == indicator._TEXT_ALPHA
    assert server.show_text("") == "Text pop-up hidden."
    served(text=False)
    assert "turned off" in server.show_text("x")


def test_show_text_tool_survives_a_broken_indicator(monkeypatch):
    monkeypatch.setattr(server, "_indicator", object())
    assert server.show_text("x").startswith("Not shown")
    assert server.move_popups().startswith("Drag mode did not start")
    assert server.finish_moving_popups().startswith("Drag mode could not")


def test_move_popups_tools(served):
    ind = served(text=False)
    assert server.finish_moving_popups().startswith("Drag mode was not on")
    reply = server.move_popups()
    assert reply.startswith("Drag mode is on") and "not shown: text" in reply
    settle(ind)
    assert server.finish_moving_popups().startswith("Drag mode ended")
    served(badge=False, flash=False, text=False)
    assert server.move_popups().startswith("Drag mode did not start")


def test_position_tool_with_popup(served):
    ind = served()
    assert server.set_indicator_position("top left", popup="text").startswith(
        "Text pop-up position is now top-left"
    )
    assert "All pop-ups" in server.set_indicator_position("top", popup="all")
    reply = server.set_indicator_position("default", popup="all")
    assert "text pop-up: bottom-center, 18%" in reply
    assert server.set_indicator_position("top", popup="clock").startswith("Not moved")
    ind.cfg.text = False
    assert "turned off" in server.set_indicator_position("top", popup="text")


def test_new_tools_are_registered_and_windows_ignored():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"show_text", "show_chat", "move_popups", "finish_moving_popups"} <= names
    assert {"GameCoach text", "GameCoach done", "GameCoach history", "GameCoach chat"} <= capture.IGNORED_TITLES


# ---- found in review ---------------------------------------------------------------------------


def test_nothing_covers_the_done_button(make, fake_tk, monkeypatch):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    ind = make()
    watching(ind)
    ind.start_drag()
    settle(ind)
    done = ind._wins["done"].hwnd
    for act in (
        lambda: ind.show_text("hello"),
        lambda: ind.screenshot_taken(AREA),
        lambda: ind.show_watching(lambda: AREA),
        lambda: ind._host.submit(ind.bar.update).result(timeout=2),
    ):
        act()
        settle(ind)
        assert z_order(fake_tk)[0] == done


def test_a_failed_save_still_gives_the_clicks_back(make, monkeypatch, caplog):
    ind = make()
    ind.start_drag()
    settle(ind)
    fire(ind, "badge", PRESS, 100, 100)
    fire(ind, "badge", MOTION, 150, 150)

    def boom(*a):
        raise RuntimeError("no")

    monkeypatch.setattr(ind, "_update_places", boom)
    ind.finish_drag()
    settle(ind)
    assert "could not save a dragged pop-up" in caplog.text
    assert {k for k in ind._wins if ind._wins[k].interactive} == {"bar"}


def test_a_huge_number_in_the_state_file_is_ignored(make, tmp_path):
    big = "9" * 400
    (tmp_path / "state.json").write_text('{"popups": {"badge": {"x": ' + big + ', "y": 0}}}')
    assert make().position == "top-center"


# ---- found on a real desktop -------------------------------------------------------------------


def test_popups_come_back_in_front_of_a_clicked_game(make, fake_tk, monkeypatch):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    ind = make()
    ind.start_drag()
    settle(ind)
    fake_tk["raise"].clear()
    everything = {w.hwnd for w in ind._wins.values()}
    assert len(everything) == 5
    assert wait_for(lambda: everything <= set(fake_tk["raise"]))
    ind.finish_drag()
    settle(ind)
    fake_tk["raise"].clear()
    ind.show_text("hello")
    settle(ind)
    assert wait_for(lambda: fake_tk["raise"].count(ind._wins["text"].hwnd) >= 3)
    ind.show_text("")
    settle(ind)
    assert ind.chat_box.raiser is None


def test_a_drag_starts_where_the_window_really_is(make, monkeypatch, caplog):
    ind = make()
    ind.start_drag()
    settle(ind)
    monkeypatch.setattr(tkhost, "_window_origin", lambda hwnd: (200, 300))
    drag(ind, "badge", 10, -50)
    assert xy("badge") == (210, 250)
    assert "was at (200, 300)" in caplog.text


def test_a_drag_follows_the_pointer_not_old_events(make, monkeypatch):
    ind = make()
    ind.set_position("top-left")
    ind.start_drag()
    settle(ind)
    x, y = xy("badge")
    fire(ind, "badge", PRESS, 100, 100)
    monkeypatch.setattr(tkhost, "_pointer", lambda: (180, 260))
    fire(ind, "badge", MOTION, 110, 110)
    assert xy("badge") == (x + 80, y + 160)


def test_the_x_closes_the_text_and_only_the_x_takes_clicks(make):
    ind = make()
    ind.show_text("hello")
    settle(ind)
    text, close = ind._wins["text"], ind._wins["close"]
    assert (text.interactive, close.interactive) == (False, True)
    x, y, width, _ = text.rect
    side = close.rect[2]
    assert close.rect == (x + width - side - 3, y + 3, side, side)
    fire(ind, "close", RELEASE)
    assert win("text").alpha == win("close").alpha == 0.0
    assert not close.interactive and ind.chat_box.expiry is None
    ind.show_text("again")
    settle(ind)
    assert close.interactive and win("close").alpha > 0


def test_the_x_steps_aside_in_drag_mode_and_never_outlives_the_text(make, monkeypatch):
    ind = make()
    ind.show_text("hello")
    ind.start_drag()
    settle(ind)
    close = ind._wins["close"]
    assert not close.interactive and win("close").alpha == 0.0
    ind.show_text("during")
    settle(ind)
    assert not close.interactive
    drag(ind, "text", 0, -100)
    ind.finish_drag()
    settle(ind)
    assert close.interactive and close.rect[1] == ind._wins["text"].rect[1] + 3
    monkeypatch.setattr(indicator, "text_seconds", lambda text: 0.02)
    ind.show_text("brief")
    settle(ind)
    assert wait_for(lambda: win("text").alpha == 0.0)
    settle(ind)
    assert not close.interactive and win("close").alpha == 0.0


def test_a_new_position_is_applied_before_anything_can_raise_the_window():
    calls = []
    win = object.__new__(tkhost.ClickThroughWindow)
    win.top = SimpleNamespace(
        geometry=calls.append, update_idletasks=lambda: calls.append("applied")
    )
    win.place(5, 6, 70, 80)
    assert calls == ["70x80+5+6", "applied"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_dragging_works_while_the_game_is_captured():
    """The capture code sets argument types on the shared user32, which once broke every drag."""
    capture._user32()
    desktop = ctypes.windll.user32.GetDesktopWindow()
    assert REAL_WINDOW_ORIGIN(desktop) is not None
