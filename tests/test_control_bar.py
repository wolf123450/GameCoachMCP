"""The bar that is always there: what it says, its button, and hiding with the game (all fakes)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from faketk import FakeTk, FakeWidget, install, wait_for, z_order

from gamecoach_mcp import capture, server
from gamecoach_mcp.capture import WindowInfo
from gamecoach_mcp.capturer import Capturer
from gamecoach_mcp.sidekick import chatbox, indicator, notices, shapes, shutter, tkhost
from gamecoach_mcp.sidekick.config import CaptureConfig, IndicatorConfig
from gamecoach_mcp.sidekick.placement import Custom

W, H = 400, 60
GAME, OTHER = "Halo", "Doom"
AREA = {"left": 100, "top": 50, "width": 1600, "height": 900}
MONITOR = {"left": 1920, "top": 0, "width": 2560, "height": 1440}
IDLE, WATCHING = "GameCoach is not watching", "GameCoach is watching"
PRESS, MOTION, RELEASE = "<ButtonPress-1>", "<B1-Motion>", "<ButtonRelease-1>"


class Desktop:
    """The open game windows by title, front first."""

    def __init__(self, **windows):
        self.windows = windows

    def area(self, title):
        return self.windows.get(title)

    def front(self, wanted):
        return next((t for t in self.windows if t in wanted), None)


@pytest.fixture
def fake_tk(monkeypatch):
    monkeypatch.setattr(shutter, "play_shutter", lambda volume: None)
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    monkeypatch.setattr(chatbox, "CLICK_GUARD_SECONDS", 0)
    yield install(monkeypatch)
    tkhost.shutdown_shared_host()
    assert FakeTk.leaked_timers == 0


@pytest.fixture
def make(tmp_path, fake_tk):
    made = []

    def _make(desktop=None, clear=None, **cfg):
        where = {"find_game": desktop.front, "window_area": desktop.area} if desktop else {}
        ind = indicator.Indicator(
            IndicatorConfig(**cfg), tmp_path / "state.json", True, clear_drawing=clear, **where
        )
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


def says(ind):
    settle(ind)
    return ind._wins["badge"].widgets["text"].opts["text"]


def rect(ind, kind):
    return ind._wins[kind].rect


def fire(ind, kind, event, x=0, y=0):
    handler = win(kind).bindings[event]
    run(ind, lambda: handler(SimpleNamespace(x_root=x, y_root=y)))


def ticks(ind, count=3):
    settle(ind)
    start = ind.bar._ticks
    assert wait_for(lambda: ind.bar._ticks >= start + count)
    settle(ind)


def shown(ind):
    settle(ind)
    bar, button = win("badge"), win("bar")
    assert bool(bar.alpha) == bool(button.alpha) == ind._wins["bar"].interactive
    assert ind._wins["badge"].interactive is False
    return bool(bar.alpha)


def red(ind):
    bar = ind._wins["badge"].widgets
    dot = bar["dot"].items[bar["oval"]]["fill"]
    return dot in (notices.DOT, notices.DOT_DIM) and bar["box"].opts["highlightcolor"] == notices.DOT


# ---- being there -------------------------------------------------------------------------------


def test_nothing_is_shown_before_the_first_use(make):
    make()
    assert not FakeTk.instances


@pytest.mark.parametrize(
    "use",
    [
        lambda ind: ind.screenshot_taken(AREA),
        lambda ind: ind.show_text("hi"),
        lambda ind: ind.show_chat(),
        lambda ind: ind.show_watching(),
        lambda ind: ind.set_text_size(22),
        lambda ind: ind.set_position("top-left"),
        lambda ind: ind.screen_checked(),
        lambda ind: ind.show_drawing([shapes.Shape("box", ((9, 9), (20, 20)))], (0, 0, 99, 99), 9),
    ],
)
def test_any_use_brings_it_up_and_it_stays_until_closed(make, fake_tk, use):
    ind = make()
    use(ind)
    assert shown(ind)
    for kind in ("badge", "bar"):
        assert win(kind).hwnd in fake_tk["exclude"]
    ticks(ind)
    assert shown(ind)
    ind.close()
    assert win("badge").destroyed and win("bar").destroyed


def test_it_can_be_turned_off(make):
    ind = make(badge=False)
    ind.show_watching()
    ind.show_text("hi")
    ind.screenshot_taken(AREA)
    ind.screen_checked()
    settle(ind)
    assert not {"badge", "bar"} & set(ind._wins)
    ind.hide_watching()
    settle(ind)


def test_one_button_at_the_left_takes_clicks(make):
    ind = make()
    ind.set_position("top-left")
    assert shown(ind)
    x, y, side, _ = rect(ind, "bar")
    assert rect(ind, "badge") == (16, 16, W, H)
    assert 16 < x < 30 and 16 < y and y + side < 16 + H
    dot = ind._wins["badge"].widgets["dot"]
    assert dot.opts["width"] == 20


@pytest.mark.parametrize("scale", [0.6, 1, 2.5])
@pytest.mark.parametrize("size", [(800, 600), (1920, 1080), (3840, 2160)])
@pytest.mark.parametrize("position", ["top-left", "top-center", "bottom-right"])
def test_bar_and_button_stay_on_screen(make, tmp_path, monkeypatch, scale, size, position):
    monkeypatch.setattr(FakeWidget, "font_sizes", {"GameCoach badge": 16})
    place = {"position": position, "offset_percent": 0, "scale": scale}
    (tmp_path / "state.json").write_text(json.dumps({"popups": {"badge": place}}))
    ind = make()
    ind.screenshot_taken({"left": -size[0], "top": 0, "width": size[0], "height": size[1]})
    settle(ind)
    left, top, width, height = rect(ind, "badge")
    assert -size[0] <= left and left + width <= 0 and 0 <= top and top + height <= size[1]
    x, y, side, _ = rect(ind, "bar")
    assert left < x and top < y and y + side < top + height
    assert side >= 0.6 * height


def test_text_on_the_same_preset_goes_below_it(make):
    ind = make()
    ind.set_position("top-center", 0, "text")
    ind.show_text("hi")
    settle(ind)
    assert rect(ind, "text")[1] == 16 + H + 8


# ---- what it says ------------------------------------------------------------------------------


def test_it_follows_what_the_coach_does(make, monkeypatch):
    ind = make()
    ind.show_text("hi")
    assert says(ind) == IDLE and not red(ind)
    ind.show_watching(lambda: AREA)
    assert says(ind) == WATCHING and red(ind)
    ind.show_drawing([shapes.Shape("box", ((9, 9), (20, 20)))], (0, 0, 99, 99), 60)
    assert says(ind) == "GameCoach drew on the screen" and red(ind)
    ind.hide_drawing()
    assert says(ind) == WATCHING
    ind.hide_watching()
    assert says(ind) == IDLE and not red(ind)
    monkeypatch.setattr(indicator, "NOTE_MS", 100)
    ind.screenshot_taken(AREA)
    assert says(ind) == "GameCoach took a screenshot" and not red(ind)
    assert wait_for(lambda: says(ind) == IDLE)


def test_notes_restart_their_time_and_give_way_to_a_drawing(make):
    ind = make()
    ind.screen_checked()
    ind.screen_checked()
    assert says(ind) == "GameCoach checked the screen"
    assert len(win("badge").pending) <= 6  # one note timer, not one each
    ind.show_drawing([shapes.Shape("box", ((9, 9), (20, 20)))], (0, 0, 99, 99), 0.05)
    assert says(ind) == "GameCoach drew on the screen"
    assert wait_for(lambda: says(ind) == IDLE)


def test_it_never_says_not_watching_while_capturing(make):
    """The source is asked each time, whatever the bar was told before."""
    ind = make()
    waiting = [True]
    ind.show_watching(lambda: None, lambda: None, lambda: waiting[0])
    assert says(ind) == "GameCoach waits for the game" and not red(ind)
    waiting[0] = False
    ticks(ind)
    assert says(ind) == WATCHING and red(ind)

    def broken():
        raise OSError

    ind.show_watching(broken, lambda: None, broken)  # if in doubt, it says it is watching
    run(ind, ind.bar.refresh)
    assert ind.bar.state == "watching"


def test_a_restarted_screen_thread_still_says_watching(make):
    ind = make()
    ind.show_watching(lambda: AREA)
    settle(ind)
    tkhost.shutdown_shared_host()
    ind.show_text("hi")
    assert says(ind) == WATCHING


def test_the_width_does_not_change_with_the_words(make, monkeypatch):
    def width(self):
        longest = max((len(line) for line in self.opts.get("text", "").split("\n")), default=0)
        words = [c for c in self.window.children if c.opts.get("text")]
        return longest * 10 if longest else 50 + len(words[0].opts["text"]) * 10

    monkeypatch.setattr(FakeWidget, "winfo_reqwidth", width)
    ind = make()
    seen = set()
    for act in (
        lambda: ind.set_text_size(20),
        lambda: ind.show_watching(lambda: None),
        ind.hide_watching,
        lambda: ind.screenshot_taken(None),
        ind.start_drag,
    ):
        act()
        settle(ind)
        ticks(ind)
        seen.add((rect(ind, "badge")[2], rect(ind, "bar")[:2]))
    assert len(seen) == 1
    assert seen.pop()[0] == 50 + 10 * max(len(t) for t in notices.BAR_TEXTS.values())


# ---- the button --------------------------------------------------------------------------------


def test_the_button_opens_and_closes_the_chat(make):
    ind = make()
    ind.screenshot_taken(AREA)
    settle(ind)
    fire(ind, "bar", RELEASE)
    settle(ind)
    assert ind.history_open and win("chat").alpha
    label = ind._wins["bar"].widgets["label"]
    assert label.opts["bg"] == chatbox.theme.PLAYER_BG
    fire(ind, "bar", RELEASE)
    settle(ind)
    assert not ind.history_open and not win("chat").alpha
    assert label.opts["bg"] == chatbox.theme.BUTTON_BG


def test_a_double_click_counts_once(make, monkeypatch):
    ind = make()
    ind.screenshot_taken(AREA)
    settle(ind)
    monkeypatch.setattr(chatbox, "CLICK_GUARD_SECONDS", 60)
    ind.bar._guard = float("-inf")
    fire(ind, "bar", RELEASE)
    settle(ind)
    fire(ind, "bar", RELEASE)
    settle(ind)
    assert ind.history_open


def test_without_a_text_box_the_button_opens_the_settings(make):
    ind = make(text=False)
    ind.screenshot_taken(AREA)
    settle(ind)
    assert ind._wins["bar"].widgets["label"].opts["text"] == notices.GEAR_MARK
    fire(ind, "bar", RELEASE)
    assert ind.settings.open and "Text size" not in {r.label for r in ind.settings.rows()}
    fire(ind, "bar", RELEASE)
    assert not ind.settings.open


def test_the_button_stays_above_the_bar_the_drawing_and_the_game(make, fake_tk):
    ind = make()
    ind.show_drawing([shapes.Shape("box", ((9, 9), (20, 20)))], (0, 0, 99, 99), 60)
    ind.show_chat()
    settle(ind)
    fake_tk["under"].clear()
    ticks(ind)
    order = run(ind, lambda: z_order(fake_tk))
    assert order[:2] == [win("bar").hwnd, win("badge").hwnd] and order[-1] == win("drawing").hwnd
    assert all(under == win("bar").hwnd for h, under in fake_tk["under"] if h == win("badge").hwnd)


# ---- drag mode ---------------------------------------------------------------------------------


def test_the_button_moves_and_scales_with_the_bar(make, monkeypatch):
    monkeypatch.setattr(FakeWidget, "font_sizes", {"GameCoach badge": 16})
    ind = make()
    ind.start_drag()
    settle(ind)
    assert not ind._wins["bar"].interactive and win("bar").alpha  # clicks go to the bar under it
    (bx, by, width, height), (x, y, side, _) = rect(ind, "badge"), rect(ind, "bar")
    fire(ind, "badge", PRESS, bx + 20, by + 20)
    fire(ind, "badge", MOTION, bx - 80, by + 220)
    assert rect(ind, "bar") == (x - 100, y + 200, side, side)
    fire(ind, "badge", RELEASE, bx - 80, by + 220)
    bx, by = rect(ind, "badge")[:2]
    fire(ind, "badge", PRESS, bx + width - 4, by + height - 4)
    fire(ind, "badge", RELEASE, bx + 2 * width - 4, by + 2 * height - 4)
    assert rect(ind, "badge") == (bx, by, 2 * width, 2 * height)
    assert rect(ind, "bar")[2] > 1.8 * side
    ind.finish_drag()
    settle(ind)
    assert ind._wins["bar"].interactive and rect(ind, "badge")[2] == 2 * width


# ---- hiding with the game ----------------------------------------------------------------------


def test_it_hides_with_the_game_and_comes_back_where_it_is(make):
    desktop = Desktop(Halo=AREA)
    ind = make(desktop)
    ind.screenshot_taken(AREA, GAME)
    assert shown(ind)
    desktop.windows = {}
    ticks(ind)
    assert not shown(ind)
    ind.show_text("still here")  # using it does not put the bar over something else
    ticks(ind)
    assert not shown(ind) and win("text").alpha
    desktop.windows = {GAME: MONITOR}  # back, on another monitor
    ticks(ind)
    assert shown(ind) and rect(ind, "badge")[0] == 1920 + (2560 - W) // 2
    assert rect(ind, "text")[0] >= 1920  # the text goes along


def test_it_shows_while_capturing_even_if_the_game_is_away(make):
    desktop = Desktop(Halo=AREA)
    ind = make(desktop)
    ind.screenshot_taken(AREA, GAME)
    desktop.windows = {}
    ticks(ind)
    assert not shown(ind)
    ind.show_watching(lambda: None, lambda: None, lambda: False)  # the whole monitor
    assert shown(ind)
    ticks(ind)
    assert shown(ind) and says(ind).startswith("GameCoach")
    ind.hide_watching()
    assert not shown(ind)


def test_watching_a_closed_game_hides_it_until_the_game_opens(make):
    desktop = Desktop()
    ind = make(desktop)
    ind.screenshot_taken(AREA, GAME)
    area = [None]
    ind.show_watching(lambda: area[0], lambda: None, lambda: area[0] is None)
    ticks(ind)
    assert not shown(ind)
    desktop.windows = {GAME: MONITOR}  # seen before the capture notices it
    ticks(ind)
    assert shown(ind) and rect(ind, "badge")[0] > 1920
    area[0] = MONITOR
    ticks(ind)
    assert shown(ind) and red(ind)


def test_a_monitor_screenshot_without_the_game_shows_it_there(make):
    desktop = Desktop()
    ind = make(desktop)
    ind.screenshot_taken(AREA, GAME)
    ticks(ind)
    assert not shown(ind)
    ind.screenshot_taken(None)  # all monitors together: no place to go to
    ticks(ind)
    assert not shown(ind)
    ind.screenshot_taken(MONITOR)
    ticks(ind)
    assert shown(ind) and rect(ind, "badge")[0] > 1920
    desktop.windows = {GAME: AREA}
    ticks(ind)
    assert shown(ind) and rect(ind, "badge")[0] < 1700
    desktop.windows = {}
    ticks(ind)
    assert not shown(ind)


def test_a_monitor_screenshot_keeps_it_on_the_open_game(make):
    ind = make(Desktop(Halo=AREA))
    ind.screenshot_taken(AREA, GAME)
    ind.screenshot_taken(MONITOR)
    settle(ind)
    assert rect(ind, "badge")[0] == 100 + (1600 - W) // 2


def test_it_moves_on_to_another_known_game(make):
    desktop = Desktop(Doom=MONITOR)
    ind = make(desktop)
    ind.screenshot_taken(MONITOR, OTHER)
    ind.set_position("bottom-left")
    desktop.windows = {GAME: AREA, OTHER: MONITOR}
    ind.screenshot_taken(AREA, GAME)
    ticks(ind)
    assert rect(ind, "badge")[:2] == (100 + (1600 - W) // 2, 66)
    desktop.windows = {OTHER: MONITOR}
    assert wait_for(lambda: ind.game == OTHER)
    ticks(ind)
    assert shown(ind) and rect(ind, "badge")[:2] == (1936, 1440 - 16 - H)


def test_drag_mode_shows_it_without_the_game_and_hides_it_after(make):
    desktop = Desktop()
    ind = make(desktop)
    ind.screenshot_taken(AREA, GAME)
    ticks(ind)
    ind.start_drag()
    settle(ind)
    assert win("badge").alpha and win("bar").alpha
    ind.finish_drag()
    assert not shown(ind)


# ---- failures ----------------------------------------------------------------------------------


def test_a_failing_update_hides_it_and_it_recovers(make, monkeypatch, caplog):
    ind = make()
    ind.screenshot_taken(AREA)
    settle(ind)

    def boom(*args):
        raise RuntimeError("boom")

    with monkeypatch.context() as patch:
        patch.setattr(ind._wins["badge"], "place", boom)
        ticks(ind, 5)
        assert not shown(ind)
        assert caplog.text.count("could not update the bar") == 1
    ticks(ind)
    assert shown(ind)


def test_a_failing_start_leaves_nothing_and_is_tried_again(make, monkeypatch, caplog):
    ind = make(flash=False)
    with monkeypatch.context() as patch:
        patch.setattr(indicator.Indicator, "place_popup", lambda *a: 1 / 0)
        ind.screenshot_taken(AREA)
        settle(ind)
        assert wait_for(lambda: "could not show the bar" in caplog.text)
        assert not any(w.interactive for w in ind._wins.values()) and not win("badge").alpha
    ind.screenshot_taken(AREA)
    assert shown(ind)


# ---- finding the window, and the server --------------------------------------------------------


def test_window_finder(monkeypatch):
    now, searches = [0.0], []
    wins = {1: WindowInfo(1, "Mail", 0, 0, 9, 9), 2: WindowInfo(2, "HALO ", 5, 6, 70, 80)}
    pids = {1: 10, 2: 20}

    def listed():
        searches.append(now[0])
        return list(wins.values())

    monkeypatch.setattr(capture, "window_info", wins.get)
    monkeypatch.setattr(capture, "list_windows", listed)
    monkeypatch.setattr(capture, "_window_pid", lambda hwnd: pids[hwnd])
    monkeypatch.setattr(capture, "_is_cloaked", lambda hwnd: False)
    find = capture.WindowFinder(lambda: now[0])
    spot = {"left": 5, "top": 6, "width": 70, "height": 80}
    assert find(GAME) == spot and find(GAME) == spot and len(searches) == 1
    wins[2] = WindowInfo(2, "Halo - level 2", 5, 6, 70, 80)  # the same window, renamed
    assert find(GAME) == spot
    gone = wins.pop(2)  # minimized
    now[0] = 5
    assert find(GAME) is None and find(GAME) is None and len(searches) == 2
    wins[2] = gone
    assert find(GAME) == spot and len(searches) == 2  # at once, without a search
    pids[2] = 99  # closed, and its handle belongs to another program now
    now[0] = 7
    assert find(GAME) is None
    assert find("Mail") == {"left": 0, "top": 0, "width": 9, "height": 9}  # no wait for a new title


def test_the_capturer_says_when_it_waits():
    capturer = Capturer(CaptureConfig(), None)
    assert capturer.waiting is False  # the whole monitor: always capturing
    capturer.cfg.window_title = "halo"
    assert capturer.waiting is True
    capturer._win = WindowInfo(1, GAME, 0, 0, 9, 9)
    assert capturer.waiting is False


def test_the_server_gives_the_bar_what_it_needs(monkeypatch):
    monkeypatch.setattr(server, "_indicator", None)
    monkeypatch.setattr(server, "_start_keys", lambda cues: None)
    cues = server._cues()
    assert isinstance(cues.window_area, capture.WindowFinder)
    assert cues.clear_drawing is server._clear_drawing
    for name in ("bar", "settings", "gear", "move"):
        assert f"GameCoach {name}" in capture.IGNORED_TITLES and name in tkhost.STACK


def test_looking_for_a_drawing_is_told(monkeypatch, quiet_indicator):
    import io

    from PIL import Image

    data = io.BytesIO()
    Image.new("RGB", (64, 36)).save(data, "JPEG")
    monkeypatch.setattr(server, "_session", None)
    monkeypatch.setattr(
        capture, "make_frame", lambda *a, **k: SimpleNamespace(jpeg=data.getvalue())
    )
    server._fingerprint((0, 0, 64, 36))
    assert quiet_indicator.calls == [("screen_checked",)]


def test_a_dragged_place_is_kept_for_the_bar(make):
    ind = make()
    ind._update_places({"badge": Custom(1, 1)})
    ind.show_text("hi")
    settle(ind)
    assert rect(ind, "badge") == (1920 - W, 1080 - H, W, H)
