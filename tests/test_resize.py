"""Resizing pop-ups with their corner grips, text size, and remembered sizes (all fakes)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from faketk import FakeTk, FakeWidget, install, wait_for

from gamecoach_mcp import server
from gamecoach_mcp.sidekick import chatbox, indicator, placement, shutter, tkhost
from gamecoach_mcp.sidekick.config import IndicatorConfig
from gamecoach_mcp.sidekick.layout import Layout, Layouts, load_layouts, save_layouts
from gamecoach_mcp.sidekick.placement import Box, Custom, Preset

AREA = {"left": 0, "top": 0, "width": 1920, "height": 1080}
W, H = 400, 60  # every fake pop-up at its usual font size
GRIP = 22  # the grip's side on a 1080-line area
SIDE = 40  # a text button's side at text size 20
BAR = SIDE + 6
PRESS, MOTION, RELEASE = "<ButtonPress-1>", "<B1-Motion>", "<ButtonRelease-1>"


@pytest.fixture
def fake_tk(monkeypatch):
    monkeypatch.setattr(shutter, "play_shutter", lambda volume: None)
    monkeypatch.setattr(FakeWidget, "wrap_by_width", True)
    monkeypatch.setattr(
        FakeWidget, "font_sizes", {"GameCoach badge": 16, "GameCoach toast": 14}
    )
    yield install(monkeypatch)
    tkhost.shutdown_shared_host()
    assert FakeTk.leaked_timers == 0


@pytest.fixture
def make(tmp_path, fake_tk, monkeypatch):
    monkeypatch.setattr(chatbox, "CLICK_GUARD_SECONDS", 0)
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


def run(ind, fn):
    return ind._host.submit(lambda root: fn()).result(timeout=2)


def win(kind):
    [found] = [w for r in FakeTk.instances for w in r.windows if w.name == f"GameCoach {kind}"]
    return found


def rect(ind, kind):
    return ind._wins[kind].rect


def clickable(ind):
    return {k for k, w in ind._wins.items() if w.interactive}


def label(kind):
    return next(c for c in win(kind).children if "text" in c.opts)


def grip(kind):
    return next((c for c in win(kind).children if c.opts.get("cursor") == "size_nw_se"), None)


def fire(ind, kind, event, x, y):
    handler = win(kind).bindings[event]
    run(ind, lambda: handler(SimpleNamespace(x_root=x, y_root=y)))


def corner(ind, kind):
    x, y, width, height = rect(ind, kind)
    return x + width - 4, y + height - 4


def pull(ind, kind, dx, dy, release=True):
    """Take the grip and move it by dx, dy."""
    x, y = corner(ind, kind)
    fire(ind, kind, PRESS, x, y)
    fire(ind, kind, MOTION, x + dx, y + dy)
    if release:
        fire(ind, kind, RELEASE, x + dx, y + dy)


def state(ind):
    if not ind.state_path.exists():
        return {}
    return json.loads(ind.state_path.read_text())


def saved(ind, kind):
    return state(ind).get("popups", {}).get(kind, {})


def dragging(make, **cfg):
    ind = make(**cfg)
    ind.start_drag()
    settle(ind)
    return ind


def history(make, count=60):
    ind = make()
    for i in range(count):
        ind.show_text(f"msg {i:03}")
    ind.show_chat()
    settle(ind)
    return ind


def reading(ind):
    """The first message in view."""
    canvas = win("chat").children[0]
    return next(i["text"] for i in canvas.texts() if i["text"].startswith("msg"))


# ---- arithmetic and the state file -------------------------------------------------------------


def test_scale_follows_the_diagonal_within_limits():
    assert placement.drag_scale(1, 400, 60, 200, 30) == 1.5
    assert placement.drag_scale(1.5, 600, 90, -200, -30) == 1.0
    assert placement.drag_scale(1, 400, 60, 9999, 9999) == placement.SCALE_MAX
    assert placement.drag_scale(1, 400, 60, -9999, -9999) == placement.SCALE_MIN


def test_sizes_survive_the_state_file(tmp_path):
    path = tmp_path / "state.json"
    layout = Layout(
        {"badge": Preset("top-left", 3), "chat": Custom(0.1, 0.2)},
        {"badge": 1.4, "toast": 0.8, "text": Box(0.3, 0.2), "chat": Box(0.4, 0.5)},
        24.0,
    )
    assert save_layouts(path, Layouts(layout, {})) and load_layouts(path).shared == layout
    assert save_layouts(path, Layouts(Layout({}, {}), {})) and not path.exists()


def test_bad_sizes_fall_back_one_by_one_and_keep_the_place(tmp_path, caplog):
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "text_size": "huge",
                "popups": {
                    "badge": {"position": "top-left", "scale": "big"},
                    "toast": {"x": 0.5, "y": 0, "scale": 99},
                    "text": {"x": "no", "y": 0, "width": 0.3, "height": 0.2},
                    "chat": {"width": 0.4},
                },
            }
        )
    )
    layout = load_layouts(path).shared
    assert layout.places == {"badge": Preset("top-left", 0), "toast": Custom(0.5, 0)}
    assert layout.sizes == {"toast": 2.5, "text": Box(0.3, 0.2)}
    assert layout.text_size is None
    for what in ("badge size", "text place", "chat size", "text_size"):
        assert f"ignoring the bad {what}" in caplog.text


@pytest.mark.parametrize("width", ["0", "-1", "NaN", "true", "9" * 400])
def test_an_impossible_box_is_ignored(tmp_path, width):
    path = tmp_path / "state.json"
    path.write_text('{"popups": {"text": {"width": ' + width + ', "height": 0.2}}}')
    assert load_layouts(path).shared.sizes == {}


def test_the_first_state_format_still_loads(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"position": "top-left", "offset_percent": 5}')
    assert load_layouts(path).shared == Layout(dict.fromkeys(("badge", "toast"), Preset("top-left", 5)), {})


# ---- the badge and screenshot notice -----------------------------------------------------------


def test_grips_show_only_in_drag_mode(make, fake_tk):
    ind = dragging(make)
    for kind in ("badge", "toast", "text"):
        assert grip(kind).placed == {"relx": 1.0, "rely": 1.0, "anchor": "se"}
        assert grip(kind).opts["width"] == GRIP
    ind.finish_drag()
    settle(ind)
    assert all(grip(k).placed is None for k in ("badge", "toast", "text"))


@pytest.mark.parametrize("kind", ["badge", "toast"])
def test_the_grip_scales_the_popup_about_its_top_left(make, kind):
    ind = dragging(make)
    x, y, width, height = rect(ind, kind)
    pull(ind, kind, width // 2, height // 2, release=False)
    assert rect(ind, kind) == (x, y, 600, 90)  # at once, while held
    assert saved(ind, kind) == {}
    fire(ind, kind, RELEASE, x + 596, y + 86)
    assert saved(ind, kind)["scale"] == 1.5
    assert rect(ind, kind) == (x, y, 600, 90)
    ind.finish_drag()
    ind.screenshot_taken(AREA)
    ind.show_watching(None)
    settle(ind)
    assert rect(ind, kind)[2:] == (600, 90)
    again = make()
    assert again.size_of(kind) == 1.5


def test_badge_scales_text_padding_and_dot(make):
    ind = dragging(make)
    box, dot, text = (ind._wins["badge"].widgets[n] for n in ("box", "dot", "text"))
    before = (text.opts["font"][1], box.opts["padx"], dot.opts["width"])
    assert before == (16, 18, 20)
    pull(ind, "badge", 9999, 9999)
    assert (text.opts["font"][1], box.opts["padx"], dot.opts["width"]) == (40, 45, 50)
    pull(ind, "badge", -9999, -9999)
    assert (text.opts["font"][1], box.opts["padx"], dot.opts["width"]) == (10, 11, 12)
    assert saved(ind, "badge")["scale"] == 0.6


def test_pulling_elsewhere_still_moves_and_a_click_on_the_grip_saves_nothing(make):
    ind = dragging(make)
    pull(ind, "badge", 1, 1)
    assert state(ind) == {}
    x, y = rect(ind, "badge")[:2]
    fire(ind, "badge", PRESS, x + 10, y + 10)
    fire(ind, "badge", RELEASE, x + 60, y + 110)
    assert rect(ind, "badge") == (x + 50, y + 100, W, H)
    assert "scale" not in saved(ind, "badge")


def test_growing_stops_at_the_edge_of_the_screen(make):
    ind = make()
    ind._update_places({"badge": Custom(1, 0)})  # top right corner
    ind.start_drag()
    settle(ind)
    pull(ind, "badge", 500, 500)
    assert rect(ind, "badge") == (1920 - W, 0, W, H)
    assert saved(ind, "badge")["scale"] == 1.0


def test_a_large_scale_still_fits_a_small_window(make, tmp_path):
    (tmp_path / "state.json").write_text('{"popups": {"badge": {"scale": 2.5}}}')
    ind = make()
    area = {"left": 0, "top": 0, "width": 800, "height": 600}
    ind.screenshot_taken(area)
    ind.show_watching(lambda: area)
    settle(ind)
    x, _, width, _ = rect(ind, "badge")
    assert x >= 0 and width <= 800 and width > 700
    assert ind.size_of("badge") == 2.5  # still what the player chose


def test_the_toast_under_a_growing_badge_moves_down_and_stays(make):
    ind = dragging(make)
    assert rect(ind, "toast")[1] == 16 + H + 8
    pull(ind, "badge", W // 2, H // 2)
    assert rect(ind, "toast")[1] == 16 + 90 + 8
    assert {"x", "y"} <= set(saved(ind, "toast"))


def test_a_resize_under_way_is_saved_when_mode_ends(make):
    ind = dragging(make)
    pull(ind, "badge", W // 2, H // 2, release=False)
    ind.close()
    assert saved(ind, "badge")["scale"] == 1.5


def test_drag_timeout_mid_resize_saves(make, monkeypatch):
    monkeypatch.setattr(indicator, "DRAG_TIMEOUT_MS", 200)
    ind = dragging(make)
    pull(ind, "toast", W // 2, H // 2, release=False)
    assert wait_for(lambda: not ind.moving_popups and saved(ind, "toast").get("scale") == 1.5)


def test_following_screenshots_and_watching_do_not_fight_a_resize(make, fake_tk, monkeypatch):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    monkeypatch.setattr(indicator, "TOAST_MS", 20)
    ind = dragging(make)
    spots = {k: rect(ind, k)[:2] for k in ("badge", "toast")}
    pull(ind, "badge", W // 2, H // 2, release=False)
    ind.show_watching(lambda: dict(AREA))
    ind.screenshot_taken(AREA)
    ind.show_text("hello")
    settle(ind)
    ticks = ind.bar._ticks
    assert wait_for(lambda: ind.bar._ticks > ticks + 1)
    ind.hide_watching()
    settle(ind)
    assert rect(ind, "badge") == (*spots["badge"], 600, 90)
    assert fake_tk["draggable"][ind._wins["badge"].hwnd]
    x, y = spots["badge"]
    fire(ind, "badge", RELEASE, x + 596, y + 86)
    assert saved(ind, "badge")["scale"] == 1.5


def test_a_preset_keeps_the_size_and_default_resets_both(make):
    ind = dragging(make)
    pull(ind, "badge", W // 2, H // 2)
    ind.finish_drag()
    ind.set_position("bottom-left")
    settle(ind)
    assert ind.size_of("badge") == 1.5 and ind.place_of("badge") == Preset("bottom-left", 0)
    assert "position" in saved(ind, "badge")
    ind.set_position(None)
    settle(ind)
    assert ind.size_of("badge") is None and saved(ind, "badge") == {}


def test_a_failed_save_mid_resize_still_gives_the_clicks_back(make, monkeypatch, caplog):
    ind = dragging(make)
    pull(ind, "badge", 100, 15, release=False)

    def boom(*a):
        raise RuntimeError("no")

    monkeypatch.setattr(ind, "_update_places", boom)
    ind.finish_drag()
    settle(ind)
    assert "could not save a dragged pop-up" in caplog.text
    assert clickable(ind) == {"bar"} and not ind.pending


# ---- the text pop-up ---------------------------------------------------------------------------


def default_box():
    return int(1920 * 0.45) + 2 * 2 * (SIDE + 3) + 6, int(1080 * 0.3)


def test_drag_mode_shows_the_whole_box(make):
    ind = dragging(make)
    assert rect(ind, "text")[2:] == default_box()
    ind.show_text("short")
    settle(ind)
    assert rect(ind, "text")[2:] == default_box()
    ind.finish_drag()
    settle(ind)
    assert rect(ind, "text")[2:] == (W, H)  # outside drag mode: only what the words need


def test_the_text_grip_sets_the_box_and_the_words_wrap_to_it(make):
    ind = dragging(make)
    words = " ".join(f"word{i}" for i in range(200))
    ind.show_text(words)
    settle(ind)
    x, y, width, height = rect(ind, "text")
    font = label("text").opts["font"]
    pull(ind, "text", -400, -150)
    assert rect(ind, "text") == (x, y, width - 400, height - 150)
    assert label("text").opts["wraplength"] == width - 400 - 4 * 43 - 6
    assert label("text").opts["font"] == font
    assert label("text").opts["text"].endswith("\u2026")
    assert label("text").winfo_reqheight() <= height - 150
    box = saved(ind, "text")
    assert box["width"] == pytest.approx((width - 400) / 1920, abs=1e-4)
    assert box["height"] == pytest.approx((height - 150) / 1080, abs=1e-4)
    ind.finish_drag()
    settle(ind)
    bx, by, bw, bh = rect(ind, "text")
    assert bw <= width - 400 and bh <= height - 150
    assert x <= bx and bx + bw <= x + width - 400 and y <= by and by + bh <= y + height - 150


def test_the_box_keeps_room_for_the_buttons_and_a_line(make):
    ind = dragging(make)
    pull(ind, "text", -9999, -9999)
    width, height = rect(ind, "text")[2:]
    assert width == 4 * 43 + 6 + 6 * 27 and height == H
    ind.show_text("hi")
    ind.finish_drag()
    settle(ind)
    assert label("text").opts["text"]
    assert rect(ind, "close")[2] == SIDE


def test_the_box_is_a_share_of_the_screen_at_any_resolution(make, tmp_path):
    (tmp_path / "state.json").write_text(
        '{"popups": {"text": {"width": 0.5, "height": 0.25}}}'
    )
    ind = dragging(make)
    assert rect(ind, "text")[2:] == (960, 270)
    ind.finish_drag()
    ind.screenshot_taken({"left": 0, "top": 0, "width": 3840, "height": 2160})
    ind.start_drag()
    settle(ind)
    assert rect(ind, "text")[2:] == (1920, 540)


# ---- the chat history --------------------------------------------------------------------------


def test_the_history_has_its_own_grip_clear_of_the_controls(make):
    ind = history(make)
    wheel = win("chat").bindings["<MouseWheel>"]
    run(ind, lambda: wheel(SimpleNamespace(delta=360)))
    ind.show_text("msg new")
    settle(ind)
    _, _, width, height = rect(ind, "chat")
    left, top = width - GRIP, height - GRIP
    for name in ("up", "down", "newest", "track"):
        _, _, x1, y1 = ind.chat_box.panel.region(name)
        assert x1 <= left or y1 <= top, name
    assert grip("chat").placed and grip("chat").opts["width"] == GRIP


def test_resizing_the_history_saves_a_size_of_its_own(make):
    ind = history(make)
    x, y, width, height = rect(ind, "chat")
    pull(ind, "chat", -200, -100, release=False)
    assert rect(ind, "chat") == (x, y, width - 200, height - 100)
    assert win("chat").children[0].opts["width"] == width - 200
    assert saved(ind, "chat") == {}
    fire(ind, "chat", RELEASE, x + width - 204, y + height - 104)
    assert saved(ind, "chat")["width"] == pytest.approx((width - 200) / 1920, abs=1e-4)
    assert ind.size_of("text") is None
    close = rect(ind, "close")
    assert close[0] + close[2] == x + width - 200 - 3
    ind.show_text("msg new")  # a new message does not move or resize it
    settle(ind)
    assert rect(ind, "chat") == (x, y, width - 200, height - 100)
    ind.show_chat(False)
    ind.show_chat()
    settle(ind)
    assert rect(ind, "chat") == (x, y, width - 200, height - 100)


def test_moving_the_text_takes_the_history_along_and_keeps_its_size(make):
    ind = history(make)
    pull(ind, "chat", -200, -100)
    ind.set_position("top-left", target="text")
    settle(ind)
    assert rect(ind, "chat")[:2] == (16, 16) and ind.size_of("chat") is not None
    ind.set_position(None, target="text")
    settle(ind)
    assert ind.size_of("chat") is None and rect(ind, "chat")[2] == int(1920 * 0.45)


def test_the_history_stays_within_its_limits(make):
    ind = history(make, 2)
    x, y = rect(ind, "chat")[:2]
    pull(ind, "chat", -9999, -9999)
    width, height = rect(ind, "chat")[2:]
    assert width >= 4 * SIDE + GRIP and height == 2 * BAR + 4 * 22
    pull(ind, "chat", 9999, 9999)
    assert rect(ind, "chat") == (x, y, 1920 - x, 1080 - y)


def test_the_message_being_read_stays_in_view_while_the_width_changes(make):
    ind = history(make, 0)
    for i in range(60):
        ind.show_text(f"msg {i:03} " + "long words here " * 12)
    settle(ind)
    ind.show_chat()
    settle(ind)
    wheel = win("chat").bindings["<MouseWheel>"]
    for _ in range(6):
        run(ind, lambda: wheel(SimpleNamespace(delta=120)))
    first, offset = reading(ind), ind.chat_box.panel.offset
    x, y = corner(ind, "chat")
    fire(ind, "chat", PRESS, x, y)
    fire(ind, "chat", MOTION, x - 500, y)
    assert reading(ind) == first and ind.chat_box.panel.offset > offset  # taller bubbles
    fire(ind, "chat", MOTION, x - 250, y)
    assert reading(ind) == first
    fire(ind, "chat", MOTION, x, y)
    fire(ind, "chat", RELEASE, x, y)
    assert reading(ind) == first and ind.chat_box.panel.offset == offset


@pytest.mark.parametrize("how", ["close", "drag mode", "shutdown", "show_chat"])
def test_the_history_going_away_mid_resize_keeps_the_size(make, how):
    ind = history(make)
    width = rect(ind, "chat")[2]
    pull(ind, "chat", -200, -100, release=False)
    if how == "close":
        fire(ind, "close", RELEASE, 0, 0)
    elif how == "drag mode":
        ind.start_drag()
    elif how == "show_chat":
        ind.show_chat(False)
    else:
        ind.close()
    if how != "shutdown":
        settle(ind)
        assert not ind._wins["chat"].interactive and win("chat").alpha == 0.0
    assert saved(ind, "chat")["width"] == pytest.approx((width - 200) / 1920, abs=1e-4)
    assert not ind.pending


def test_a_drawing_failure_mid_resize_leaves_nothing_clickable(make, monkeypatch):
    ind = history(make)
    pull(ind, "chat", -50, -50, release=False)

    def boom(*a):
        raise RuntimeError("boom")

    monkeypatch.setattr(ind.chat_box.panel, "draw", boom)
    with pytest.raises(RuntimeError):
        fire(ind, "chat", MOTION, 100, 100)
    assert clickable(ind) == {"bar"}
    assert not ind.history_open and not ind.pending


# ---- text size ---------------------------------------------------------------------------------


def test_text_size_applies_to_the_popup_and_is_remembered(make):
    ind = make()
    ind.show_text("hello")
    assert ind.set_text_size("bigger")
    settle(ind)
    assert ind.text_size == 24 and label("text").opts["font"][1] == -32
    assert rect(ind, "close")[2] == 48
    assert make().text_size == 24 and state(ind)["text_size"] == 24
    ind.set_text_size("smaller")
    assert ind.text_size == 20
    ind.set_text_size(500)
    assert ind.text_size == 72
    ind.set_text_size("1")
    assert ind.text_size == 8
    ind.set_text_size("Default")
    assert ind.text_size == 20 and not ind.state_path.exists()


def test_text_size_applies_to_the_open_history(make):
    ind = history(make, 3)
    ind.set_text_size(40)
    settle(ind)
    fonts = [i["font"][1] for i in win("chat").children[0].texts() if i["text"].startswith("msg")]
    assert fonts == [-42] * 3


@pytest.mark.parametrize("bad", ["huge", "", "nan", True, None])
def test_bad_text_sizes_are_refused(make, bad):
    with pytest.raises(ValueError, match="use a number"):
        make().set_text_size(bad)


def test_set_text_size_tool(make, monkeypatch):
    ind = make()
    monkeypatch.setattr(server, "_indicator", ind)
    assert server.set_text_size("bigger") == "Text size is now 24."
    assert server.set_text_size(30) == "Text size is now 30."
    assert server.set_text_size("enormous").startswith("Not changed")
    ind.cfg.text = False
    assert "turned off" in server.set_text_size("default")
    for args in ({"size": 30}, {"size": "bigger"}):
        asyncio.run(server.mcp.call_tool("set_text_size", args))
    assert ind.text_size == 36
    monkeypatch.setattr(server, "_indicator", object())
    assert server.set_text_size(20).startswith("Not changed")


# ---- found in review ---------------------------------------------------------------------------


def test_only_moving_the_text_makes_the_history_follow_it(make):
    ind = make()
    spot = Custom(0.1, 0.2)
    ind._update_places({"chat": spot})
    ind.start_drag()
    settle(ind)
    pull(ind, "text", -60, -20)
    assert ind._layout.places["chat"] == spot
    pull(ind, "badge", 40, 6)
    assert ind._layout.places["chat"] == spot
    x, y, _, _ = rect(ind, "text")
    fire(ind, "text", PRESS, x + 5, y + 5)
    fire(ind, "text", RELEASE, x + 65, y - 55)
    assert "chat" not in ind._layout.places


def test_a_failure_on_release_lets_go_of_the_grip(make, monkeypatch):
    ind = dragging(make)
    pull(ind, "badge", 40, 6, release=False)

    def boom(*a):
        raise RuntimeError("no")

    with monkeypatch.context() as patch:
        patch.setattr(ind._wins["badge"], "place", boom)
        with pytest.raises(RuntimeError):
            x, y = corner(ind, "badge")
            fire(ind, "badge", RELEASE, x + 90, y + 14)
    x, y, width, height = rect(ind, "badge")
    fire(ind, "badge", PRESS, x + 5, y + 5)
    fire(ind, "badge", RELEASE, x + 105, y + 45)
    assert rect(ind, "badge")[2:] == (width, height)
