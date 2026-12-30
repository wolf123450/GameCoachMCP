"""Screenshot cue, watching badge and their wiring into the server (all fakes)."""

from __future__ import annotations

import asyncio
import io
import sys
import threading
import wave
from types import SimpleNamespace

import pytest
from faketk import FakeTk, install, wait_for

from gamecoach_mcp import capture, server
from gamecoach_mcp.sidekick import indicator, shutter, tkhost
from gamecoach_mcp.sidekick.config import (
    POSITIONS,
    IndicatorConfig,
    load_config,
    normalize_position,
)


@pytest.fixture
def fake_tk(monkeypatch):
    yield install(monkeypatch)
    tkhost.shutdown_shared_host()


@pytest.fixture
def sounds(monkeypatch):
    played: list[float] = []
    monkeypatch.setattr(shutter, "play_shutter", played.append)
    return played


@pytest.fixture
def make(tmp_path):
    made: list[indicator.Indicator] = []

    def _make(supported=True, **cfg):
        ind = indicator.Indicator(IndicatorConfig(**cfg), tmp_path / "state.json", supported)
        made.append(ind)
        return ind

    yield _make
    for ind in made:
        ind.close()


def windows(name):
    return [w for r in FakeTk.instances for w in r.windows if w.name == name]


def settle(ind):
    ind._host.submit(lambda root: None).result(timeout=2)


def xy(win):
    _, x, y = win.geom.split("+")
    return int(x), int(y)


# ---- configuration -----------------------------------------------------------------------------


def test_config_defaults_on_and_independent_of_output(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text("[output]\nvoice = false\noverlay = false\n")
    cfg = load_config(path).indicator
    assert (cfg.sound, cfg.flash, cfg.badge, cfg.position) == (True, True, True, "top-center")
    assert 0 < cfg.volume < 0.5


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ("colour = 1", "unknown IndicatorConfig keys"),
        ("sound = 'yes'", "sound must be true or false"),
        ("volume = 2", "volume must be a number from 0 to 1"),
        ("volume = true", "volume"),
        ("position = 'middle'", "unknown position"),
    ],
)
def test_config_rejects_bad_values(tmp_path, toml, message):
    path = tmp_path / "s.toml"
    path.write_text(f"[indicator]\n{toml}\n")
    with pytest.raises(ValueError, match=message):
        load_config(path)


def test_position_spellings():
    assert normalize_position("Top Left") == "top-left"
    assert normalize_position("bottom_right") == "bottom-right"
    assert normalize_position("top-centre") == normalize_position("top") == "top-center"
    for bad in ("left", "", 3, None):
        with pytest.raises(ValueError):
            normalize_position(bad)


def test_corner_places_inside_the_area():
    area = (-1920, 100, 1920, 1000)  # a monitor left of the primary one
    for position in POSITIONS:
        x, y = indicator.corner(position, area, 200, 40)
        assert -1920 <= x <= -200 and 100 <= y <= 1060
    assert indicator.corner("top-left", area, 200, 40) == (-1904, 116)
    assert indicator.corner("bottom-right", area, 200, 40, offset=10) == (-216, 1034)


# ---- state file --------------------------------------------------------------------------------


def test_position_is_remembered_and_can_be_forgotten(make, fake_tk):
    assert make().set_position("Bottom Left") is True
    again = make(position="top-right")
    assert again.position == "bottom-left"
    again.set_position(None)
    assert again.position == "top-right" and not again.state_path.exists()


@pytest.mark.parametrize(
    "content", [b"not json", b"[]", b"{}", b'{"position": "nowhere"}', b"\xff\xfe"]
)
def test_corrupt_state_falls_back_to_config(make, tmp_path, content):
    (tmp_path / "state.json").write_bytes(content)
    ind = make(position="top-right")
    assert ind.position == "top-right"
    ind.set_position("top-left")
    assert make().position == "top-left"


def test_unwritable_state_still_applies(make, tmp_path):
    ind = make()
    ind.state_path = tmp_path / "missing" / "state.json"
    assert ind.set_position("top-left") is False
    assert ind.position == "top-left"


# ---- windows and sound -------------------------------------------------------------------------


def test_toast_flashes_hides_and_is_excluded(make, fake_tk, sounds, monkeypatch):
    monkeypatch.setattr(indicator, "FLASH_MS", 150)
    monkeypatch.setattr(indicator, "TOAST_MS", 400)
    ind = make()
    ind.screenshot_taken({"left": 100, "top": 50, "width": 800, "height": 600})
    assert sounds == [0.3]
    settle(ind)
    [toast] = windows("GameCoach toast")
    [label] = toast.children
    assert label.opts["text"] == "GameCoach took a screenshot"
    assert toast.alpha == indicator._TOAST_ALPHA and label.opts["bg"] == indicator._FLASH_BG
    assert xy(toast) == (300, 66)  # top centre of the captured rectangle
    assert fake_tk["exclude"] and fake_tk["click_through"]
    assert wait_for(lambda: label.opts["bg"] == indicator._BG)
    assert wait_for(lambda: toast.alpha == 0.0)
    ind.screenshot_taken(None)  # the window is reused
    settle(ind)
    assert len(windows("GameCoach toast")) == 1 and xy(toast) == (760, 16)


def test_badge_shows_follows_moves_and_hides(make, fake_tk, sounds, monkeypatch):
    monkeypatch.setattr(indicator, "FOLLOW_MS", 10)
    area = {"left": 0, "top": 0, "width": 1000, "height": 800}
    ind = make()
    ind.show_watching(lambda: dict(area))
    settle(ind)
    [badge] = windows("GameCoach badge")
    assert "GameCoach is watching" in badge.text()
    assert badge.alpha == indicator._BADGE_ALPHA and xy(badge) == (300, 16)
    assert sounds == []
    area["left"] = 500  # the game window moved
    assert wait_for(lambda: xy(badge) == (800, 16))
    dot = next(c for c in badge.children if c.items)
    assert wait_for(lambda: dot.items[1]["fill"] == indicator._DOT_DIM)
    ind.set_position("bottom-left")
    settle(ind)
    assert xy(badge) == (516, 724)
    ind.screenshot_taken(dict(area))  # the toast keeps clear of the badge
    settle(ind)
    assert xy(windows("GameCoach toast")[0]) == (516, 800 - 60 - 16 - 68)
    ind.hide_watching()
    settle(ind)
    assert badge.alpha == 0.0
    area["left"] = 0
    settle(ind)
    assert xy(badge) == (516, 724)  # no longer following
    ind.show_watching(None)
    settle(ind)
    assert badge.alpha == indicator._BADGE_ALPHA and len(windows("GameCoach badge")) == 1
    ind.close()
    assert badge.destroyed


@pytest.mark.parametrize("switch", ["sound", "flash", "badge"])
def test_each_switch(make, fake_tk, sounds, switch):
    ind = make(**{switch: False})
    ind.screenshot_taken(None)
    ind.show_watching(None)
    settle(ind)
    assert bool(sounds) == (switch != "sound")
    assert bool(windows("GameCoach toast")) == (switch != "flash")
    assert bool(windows("GameCoach badge")) == (switch != "badge")


def test_nothing_happens_on_other_systems_or_when_all_off(make, fake_tk, sounds):
    for ind in (make(supported=False), make(sound=False, flash=False, badge=False)):
        ind.screenshot_taken(None)
        ind.show_watching(None)
        ind.hide_watching()
        ind.close()
    assert not sounds and not FakeTk.instances


def test_broken_tk_and_sound_are_only_logged(make, fake_tk, monkeypatch, caplog):
    def boom(*a):
        raise RuntimeError("no display")

    monkeypatch.setattr(tkhost.tk, "Tk", boom)
    monkeypatch.setattr(shutter, "play_shutter", boom)
    ind = make()
    ind.screenshot_taken(None)
    ind.show_watching(None)
    ind.hide_watching()
    ind.close()
    assert wait_for(lambda: "on-screen windows are unavailable" in caplog.text)
    assert "could not play the shutter sound" in caplog.text


def test_failed_capture_exclusion_still_shows(make, fake_tk, sounds, monkeypatch, caplog):
    monkeypatch.setattr(tkhost, "_exclude_from_capture", lambda hwnd: False)
    ind = make()
    ind.screenshot_taken(None)
    settle(ind)
    assert windows("GameCoach toast")[0].alpha == indicator._TOAST_ALPHA
    assert caplog.text.count("could not hide this indicator") == 1


def test_calls_do_not_wait_for_the_ui(make, fake_tk, sounds):
    release = threading.Event()
    host = tkhost.shared_host()
    host.submit(lambda root: release.wait(5))
    ind = make()
    ind.screenshot_taken(None)  # would hang here if it waited for the UI thread
    assert not windows("GameCoach toast")
    release.set()
    assert wait_for(lambda: windows("GameCoach toast"))


def test_shutter_wav_is_short_and_quiet():
    with wave.open(io.BytesIO(shutter.shutter_wav(0.3))) as w:
        frames = w.readframes(w.getnframes())
        assert w.getnchannels() == 1 and w.getnframes() / w.getframerate() < 0.2
    import numpy as np

    peak = np.abs(np.frombuffer(frames, "<i2")).max()
    assert 0 < peak <= 0.3 * 0.7 * 32767 + 1


def test_play_shutter_uses_memory_sound_off_the_main_thread(monkeypatch):
    release = threading.Event()
    seen = []

    def play(data, flags):
        seen.append((data[:4], flags, threading.current_thread().name))
        release.wait(5)

    fake = SimpleNamespace(PlaySound=play, SND_MEMORY=4, SND_NODEFAULT=2, SND_ASYNC=1)
    monkeypatch.setitem(sys.modules, "winsound", fake)
    first = shutter.play_shutter(0.5)
    assert shutter.play_shutter(0.5) is None  # still playing
    assert shutter.play_shutter(0) is None
    release.set()
    first.join(5)
    assert seen == [(b"RIFF", 6, "gamecoach-shutter")]
    again = shutter.play_shutter(0.5)
    again.join(5)
    assert len(seen) == 2


# ---- server ------------------------------------------------------------------------------------


def test_screenshot_cues_after_capture_only_on_success(monkeypatch, quiet_indicator):
    area = {"left": 1, "top": 2, "width": 3, "height": 4}

    def grab(**kw):
        assert quiet_indicator.calls == []  # captured before the cue
        return b"jpeg", area

    monkeypatch.setattr(capture, "grab_with_area", grab)
    assert server.screenshot().data == b"jpeg"
    assert quiet_indicator.calls == [("screenshot_taken", area)]

    def fail(*a, **kw):
        raise ValueError("no such window")

    monkeypatch.setattr(capture, "grab_window_with_area", fail)
    with pytest.raises(ValueError):
        server.screenshot(window_title="x")
    assert len(quiet_indicator.calls) == 1


def test_screenshot_survives_a_broken_indicator(monkeypatch):
    monkeypatch.setattr(capture, "grab_with_area", lambda **kw: (b"jpeg", None))
    monkeypatch.setattr(server, "_indicator", object())  # every method is missing
    assert server.screenshot().data == b"jpeg"


class FakeSession:
    def __init__(self, fail=None, capturing=True):
        self.fail, self.capturing, self.capturer = fail, capturing, None

    def capture_area(self):
        return None

    @property
    def running(self):
        return self.capturer is not None

    async def start(self, window_title):
        self.capturer = SimpleNamespace(running=self.capturing)
        if self.fail:
            raise self.fail
        return "capturing" if self.capturing else "error: no capture"

    async def stop(self):
        self.capturer = None
        return {"highlights": 0}


async def test_badge_spans_watching(monkeypatch, quiet_indicator):
    monkeypatch.setattr(server, "_session", FakeSession())
    assert (await server.start_watching()).startswith("Watching")
    assert quiet_indicator.calls == [("show_watching",)]
    assert (await server.stop_watching()).startswith("Stopped")
    assert quiet_indicator.calls[-1] == ("hide_watching",)


@pytest.mark.parametrize("error", [RuntimeError("boom"), asyncio.CancelledError()])
async def test_failed_start_removes_the_badge(monkeypatch, quiet_indicator, error):
    session = FakeSession(fail=error)
    monkeypatch.setattr(server, "_session", session)
    with pytest.raises(type(error)):
        await server.start_watching()
    assert not session.running and quiet_indicator.calls[-1] == ("hide_watching",)


async def test_capture_that_never_starts_removes_the_badge(monkeypatch, quiet_indicator):
    session = FakeSession(capturing=False)
    monkeypatch.setattr(server, "_session", session)
    assert (await server.start_watching()).startswith("Not watching")
    assert not session.running and quiet_indicator.calls[-1] == ("hide_watching",)


def test_position_tool(monkeypatch, make):
    ind = make()
    monkeypatch.setattr(server, "_indicator", ind)
    assert "top-left" in server.set_indicator_position("top left")
    assert ind.position == "top-left"
    assert server.set_indicator_position("sideways").startswith("Not moved")
    assert "top-center" in server.set_indicator_position("default")


def test_tool_registered_and_titles_ignored():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert "set_indicator_position" in names
    for title in ("GameCoach badge", "GameCoach toast", "GameCoach host"):
        assert title in capture.IGNORED_TITLES


def test_bad_config_still_gives_a_default_indicator(monkeypatch, tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text("[nope]\n")
    monkeypatch.setenv("GAMECOACH_CONFIG", str(path))
    monkeypatch.setattr(server, "_indicator", None)
    assert server._cues().cfg == IndicatorConfig()
