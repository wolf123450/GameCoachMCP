"""The chat history: what is kept, the panel, its buttons and scrolling (all fakes)."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from faketk import FakeTk, install, wait_for, z_order

from gamecoach_mcp import server
from gamecoach_mcp.sidekick import chatbox, chatlog, chatpanel, indicator, shutter, tkhost
from gamecoach_mcp.sidekick.config import IndicatorConfig
from gamecoach_mcp.sidekick.placement import Custom

AREA_W, AREA_H = 1920, 1080  # the fake screen
W, H = 400, 60  # every fake label
PANEL_W, PANEL_MAX_H = int(AREA_W * 0.45), int(AREA_H * 0.6)


@pytest.fixture
def fake_tk(monkeypatch):
    monkeypatch.setattr(shutter, "play_shutter", lambda volume: None)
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


def canvas():
    return win("chat").children[0]


def drawn():
    """The message texts on the panel, top first."""
    return [i["text"] for i in canvas().texts() if i["text"].startswith("msg")]


def click(ind, kind, x=0, y=0):
    bindings = win(kind).bindings
    for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
        if event in bindings:
            handler = bindings[event]
            run(ind, lambda h=handler: h(SimpleNamespace(x_root=x, y_root=y)))


def press_control(ind, name):
    left, top, right, bottom = ind.chat_box.panel.region(name)
    x, y = ind._wins["chat"].rect[:2]
    click(ind, "chat", x + (left + right) // 2, y + (top + bottom) // 2)


def wheel(ind, delta):
    handler = win("chat").bindings["<MouseWheel>"]
    run(ind, lambda: handler(SimpleNamespace(delta=delta)))


BAR = {"badge", "bar"}  # always there; see test_control_bar.py
PANEL = {"chat", "close", "history", "move", "gear"}


def clickable(ind):
    return {kind for kind, w in ind._wins.items() if w.interactive} - BAR


def visible(ind):
    return {kind for kind in ind._wins if win(kind).alpha} - BAR


def filled(ind, count=60):
    for i in range(count):
        ind.show_text(f"msg {i:03}")
    ind.show_chat()
    settle(ind)


# ---- what is kept ------------------------------------------------------------------------------


def test_the_log_keeps_both_speakers_capped_and_cut():
    log = chatlog.ChatLog(limit=3)
    log.add("  Use   the\nflask ", "am I ok?")
    assert [(m.speaker, m.text) for m in log.messages()] == [
        ("player", "am I ok?"),
        ("coach", "Use the flask"),
    ]
    assert len(log.messages()[0].at) == 5
    log.add("x" * 5000, "   ")
    log.add("", "bye")
    assert [m.number for m in log.messages()] == [2, 3, 4]
    assert len(log.messages()[1].text) == chatlog.MAX_CHARS
    assert log.messages()[1].text.endswith("\u2026")
    assert log.latest_coach() == log.messages()[1].text
    assert chatlog.ChatLog().latest_coach() == ""


def test_the_log_takes_concurrent_writers():
    log = chatlog.ChatLog()
    threads = [
        threading.Thread(target=lambda: [log.add("a", "b") for _ in range(100)]) for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    numbers = [m.number for m in log.messages()]
    assert numbers == list(range(numbers[0], numbers[0] + chatlog.MAX_MESSAGES))
    assert [m.speaker for m in log.messages()[:2]] == ["player", "coach"]


def test_nothing_is_written_to_disk(make, tmp_path):
    ind = make()
    ind.show_text("secret", "also secret")
    ind.show_chat()
    settle(ind)
    assert list(tmp_path.iterdir()) == []


# ---- compact view ------------------------------------------------------------------------------


def test_compact_view_has_two_buttons_and_click_through_text(make, fake_tk):
    ind = make()
    ind.show_text("hello", "hi coach")
    settle(ind)
    assert clickable(ind) == {"close", "history"}
    assert visible(ind) == {"text", "close", "history"}
    text, close, history = (ind._wins[k] for k in ("text", "close", "history"))
    x, y, width, _ = text.rect
    side = close.rect[2]
    assert history.rect == (x + width - 2 * side - 6, y + 3, side, side)
    assert history.rect[0] + side < close.rect[0]
    label = win("text").children[0]
    assert label.opts["text"] == "hello"  # only the coach's words
    assert label.opts["padx"] >= 2 * side
    for kind in ("close", "history"):
        assert win(kind).hwnd in fake_tk["exclude"]


def test_empty_text_hides_but_keeps_the_history(make):
    ind = make()
    ind.show_text("hello")
    assert ind.show_text("", "one more thing") == 0
    settle(ind)
    assert not visible(ind) and not clickable(ind)
    assert [m.text for m in ind.chat.messages()] == ["hello", "one more thing"]


# ---- the history view --------------------------------------------------------------------------


def test_history_button_opens_and_closes_the_panel(make, fake_tk):
    ind = make()
    ind.show_text("msg coach", "msg player")
    settle(ind)
    compact = ind._wins["text"].rect
    click(ind, "history")
    assert ind.history_open and visible(ind) == PANEL
    assert clickable(ind) == PANEL
    assert ind.chat_box.expiry is None  # no time limit
    assert win("chat").hwnd in fake_tk["exclude"]
    assert drawn() == ["msg player", "msg coach"]
    items = {i["text"]: i["coords"] for i in canvas().texts()}
    assert items["msg player"][0] > items["msg coach"][0]  # the player is on the right
    assert any(t.startswith("You  ") for t in items) and any(t.startswith("Coach  ") for t in items)
    px, _, width, height = ind._wins["chat"].rect
    assert width == PANEL_W and height < PANEL_MAX_H
    assert ind._wins["close"].rect[0] + ind._wins["close"].rect[2] == px + width - 3
    click(ind, "history")
    assert not ind.history_open and visible(ind) == {"text", "close", "history"}
    assert clickable(ind) == {"close", "history"}
    assert ind._wins["text"].rect == compact and ind.chat_box.expiry is not None


def test_the_x_closes_the_history_and_show_chat_brings_it_back(make):
    ind = make()
    filled(ind, 3)
    click(ind, "close")
    assert not visible(ind) and not clickable(ind)
    assert ind.chat_box.raiser is None and ind.chat_box.expiry is None
    assert not win("chat").bindings
    assert ind.show_chat() is True
    settle(ind)
    assert ind.history_open and len(drawn()) == 3
    assert ind.show_chat(False) is True
    settle(ind)
    assert not ind.history_open and not visible(ind) and not clickable(ind)


def test_an_empty_history_says_so(make):
    ind = make()
    ind.show_chat()
    settle(ind)
    assert any(i["text"] == chatpanel.EMPTY_TEXT for i in canvas().texts())
    click(ind, "history")  # nothing to show compact
    assert not visible(ind) and not clickable(ind)


def test_the_panel_is_capped_scrolled_to_the_end_and_on_screen(make):
    ind = make()
    filled(ind)
    x, y, width, height = ind._wins["chat"].rect
    assert height == PANEL_MAX_H
    assert x >= 0 and y >= 0 and x + width <= AREA_W and y + height <= AREA_H
    assert drawn()[-1] == "msg 059" and "msg 000" not in drawn()
    assert ind.chat_box.panel.at_end


@pytest.mark.parametrize("spot", [Custom(0, 0), Custom(1, 1), Custom(0.8, 0.3)])
def test_the_panel_grows_from_the_saved_place_and_back(make, spot):
    ind = make()
    ind._update_places({"text": spot})
    ind.show_text("msg 1")
    settle(ind)
    compact = ind._wins["text"].rect
    filled(ind)
    x, y, width, height = ind._wins["chat"].rect
    assert x >= 0 and y >= 0 and x + width <= AREA_W and y + height <= AREA_H
    cx, cy = compact[:2]
    assert x <= cx and cx + W <= x + width and y <= cy and cy + H <= y + height
    ind.show_text("msg 1")  # the same words, to compare the box
    click(ind, "history")
    assert ind._wins["text"].rect[:2] == (cx, cy)
    assert ind.place_of("text") == spot


def test_wheel_and_buttons_scroll(make):
    ind = make()
    filled(ind)
    panel = ind.chat_box.panel
    end = panel.offset
    wheel(ind, 120)
    assert panel.offset == end - round(panel.view_height * 0.25) and not panel.at_end
    wheel(ind, -120)
    assert panel.offset == end and panel.at_end
    press_control(ind, "up")
    assert panel.offset < end - panel.view_height // 2
    press_control(ind, "down")
    assert panel.at_end
    for _ in range(40):
        press_control(ind, "up")
    assert panel.offset == 0 and drawn()[0] == "msg 000"
    click(ind, "chat", 0, 0)  # not a control
    assert panel.offset == 0


def test_a_new_message_follows_the_end_or_shows_a_hint(make):
    ind = make()
    filled(ind)
    ind.show_text("msg new")
    settle(ind)
    assert drawn()[-1] == "msg new" and ind.chat_box.panel.region("newest") is None
    wheel(ind, 360)
    reading = drawn()
    ind.show_text("msg later", "msg asked")
    settle(ind)
    assert drawn() == reading
    assert any(i["text"] == chatpanel.NEW_HINT for i in canvas().texts())
    press_control(ind, "newest")
    assert drawn()[-1] == "msg later" and ind.chat_box.panel.region("newest") is None


def test_dropping_old_messages_keeps_the_view(make):
    ind = make()
    filled(ind, chatlog.MAX_MESSAGES)
    press_control(ind, "up")
    reading = drawn()
    ind.show_text("msg extra")
    settle(ind)
    assert drawn() == reading
    wheel(ind, 120 * 1000)
    for i in range(50):
        ind.show_text(f"msg more {i}")
    settle(ind)
    assert drawn()[0] == "msg 051"  # what was on top is gone: the oldest kept


def test_history_stays_up_and_in_front(make, fake_tk, monkeypatch):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    monkeypatch.setattr(chatbox, "text_seconds", lambda text: 0.02)
    ind = make()
    filled(ind, 1)
    fake_tk["raise"].clear()
    fake_tk["under"].clear()
    order = [ind._wins[k].hwnd for k in ("bar", "badge", "close", "gear", "move", "history", "chat")]
    assert wait_for(lambda: len(fake_tk["raise"]) >= 30)
    assert run(ind, lambda: z_order(fake_tk)) == order
    assert ind.history_open and win("chat").alpha


@pytest.mark.parametrize("kind", ["text", "chat"])
def test_the_buttons_are_never_covered_by_what_they_sit_on(make, fake_tk, monkeypatch, kind):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    ind = make()
    ind.show_text("msg one")
    settle(ind)
    fake_tk["under"].clear()
    ind.show_text("msg two")  # new words while the buttons are showing
    if kind == "chat":
        ind.show_chat()
    settle(ind)
    base, lower = ind._wins[kind].hwnd, ind._wins["history"].hwnd

    def raises():
        return [under for hwnd, under in list(fake_tk["under"]) if hwnd == base]

    assert wait_for(lambda: len(raises()) >= 4)
    assert set(raises()) == {lower}


def test_drag_mode_returns_history_to_compact(make):
    ind = make()
    filled(ind, 2)
    ind.start_drag()
    settle(ind)
    assert not ind.history_open and win("chat").alpha == 0.0
    assert not ind._wins["chat"].interactive
    assert not ind._wins["close"].interactive and not ind._wins["history"].interactive
    assert win("text").children[0].opts["text"] == "msg 001"
    assert ind.show_chat() is False
    ind.finish_drag()
    settle(ind)
    assert clickable(ind) == {"close", "history"}


def test_done_stays_on_top_when_drag_mode_has_no_history(make, fake_tk):
    ind = make()
    ind.start_drag()
    ind.show_chat()
    ind.show_text("hi")
    settle(ind)
    assert not ind.history_open
    assert z_order(fake_tk)[0] == ind._wins["done"].hwnd


@pytest.mark.parametrize("stage", ["open", "message", "scroll"])
def test_a_drawing_failure_leaves_nothing_clickable(make, monkeypatch, caplog, stage):
    ind = make()
    ind.show_text("msg")
    settle(ind)

    def boom(*a):
        raise RuntimeError("boom")

    if stage == "open":
        monkeypatch.setattr(chatpanel.Panel, "draw", boom)
        ind.show_chat()
    else:
        ind.show_chat()
        settle(ind)
        monkeypatch.setattr(chatpanel.Panel, "draw", boom)
        if stage == "message":
            ind.show_text("another")
        else:
            with pytest.raises(RuntimeError):
                wheel(ind, 120)
    settle(ind)
    assert not clickable(ind) and not visible(ind) and not ind.history_open
    assert ind.chat_box.raiser is None and ind.chat_box.expiry is None


def test_close_with_the_history_open(make):
    ind = make()
    filled(ind, 2)
    ind.close()
    assert win("chat").destroyed and not ind.history_open
    assert len(ind.chat.messages()) == 2


# ---- server tools ------------------------------------------------------------------------------


def test_chat_tools(make, monkeypatch):
    ind = make()
    monkeypatch.setattr(server, "_indicator", ind)
    assert server.show_text("Go left", "where now?") == "Showing it for 34 s."
    assert server.show_chat() == "Chat history opened."
    settle(ind)
    assert "history, which is open" in server.show_text("Now right")
    assert server.show_chat(show=False) == "Chat closed."
    ind.start_drag()
    assert server.show_chat().startswith("Not opened")
    ind.cfg.text = False
    assert "turned off" in server.show_chat()
    monkeypatch.setattr(server, "_indicator", object())
    assert server.show_chat().startswith("Not done")


def test_chat_off_windows(tmp_path, fake_tk):
    ind = indicator.Indicator(IndicatorConfig(), tmp_path / "x.json", supported=False)
    assert ind.show_chat() is None and ind.show_text("a", "b") is None
    assert not FakeTk.instances and not ind.chat.messages()


# ---- the scroll bar ----------------------------------------------------------------------------


def mouse(ind, event, x, y):
    left, top = ind._wins["chat"].rect[:2]
    handler = win("chat").bindings[event]
    run(ind, lambda: handler(SimpleNamespace(x_root=left + x, y_root=top + y)))


def test_the_scroll_bar_shows_where_you_are_and_drags(make):
    ind = make()
    filled(ind)
    panel = ind.chat_box.panel
    left, top, right, bottom = panel.region("track")
    x = (left + right) // 2
    start, end = panel._thumb()
    assert end == bottom and start > top  # at the newest message
    assert (end - start) < (bottom - top) / 2  # most of it is out of view
    mouse(ind, "<ButtonPress-1>", x, start + 2)
    assert panel.at_end  # taking hold does not move it
    mouse(ind, "<B1-Motion>", x, (top + bottom) // 2)
    assert 0 < panel.offset < panel.max_offset
    mouse(ind, "<B1-Motion>", 5, top - 500)  # off the bar, past the top
    assert panel.offset == 0 and panel._thumb()[0] == top and "msg 000" in drawn()
    mouse(ind, "<ButtonRelease-1>", x, bottom + 5)  # over a button: the drag just ends
    assert panel.offset == 0
    mouse(ind, "<ButtonPress-1>", x, bottom - 1)  # beside the thumb: jumps there
    mouse(ind, "<ButtonRelease-1>", x, bottom - 1)
    assert panel.at_end
    wheel(ind, 120)
    assert panel._thumb()[1] < bottom


def test_no_scroll_bar_when_everything_fits(make):
    ind = make()
    filled(ind, 2)
    assert ind.chat_box.panel.region("track") is None
    mouse(ind, "<ButtonPress-1>", PANEL_W - 5, 100)
    mouse(ind, "<B1-Motion>", PANEL_W - 5, 50)
    mouse(ind, "<ButtonRelease-1>", PANEL_W - 5, 50)
    assert ind.chat_box.panel.offset == 0


def test_the_second_half_of_a_double_click_does_not_scroll(make, monkeypatch):
    ind = make()
    monkeypatch.setattr(chatbox, "CLICK_GUARD_SECONDS", 60)
    filled(ind)
    press_control(ind, "up")
    assert ind.chat_box.panel.at_end
    monkeypatch.setattr(chatbox, "CLICK_GUARD_SECONDS", 0)
    press_control(ind, "up")
    assert not ind.chat_box.panel.at_end
