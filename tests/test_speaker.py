"""Tests for Speaker with a fake pyttsx3 engine (no sound)."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from gamecoach_mcp.sidekick import speaker


class FakeEngine:
    """Mimics the pyttsx3 bits Speaker uses. runAndWait blocks until `gate` is set."""

    def __init__(self, voices=None, fail_on=None):
        self.voices = voices or [
            SimpleNamespace(id="v-david", name="Microsoft David Desktop"),
            SimpleNamespace(id="v-zira", name="Microsoft Zira Desktop"),
        ]
        self.props = {"voice": self.voices[0].id, "rate": 200}
        self.queued: list[str] = []
        self.spoken: list[str] = []
        self.started = threading.Event()
        self.gate = threading.Event()
        self.fail_on = fail_on
        self.thread = None
        self.stopped = False

    def getProperty(self, name):
        return self.voices if name == "voices" else self.props[name]

    def setProperty(self, name, value):
        self.props[name] = value

    def say(self, text):
        self.thread = threading.current_thread()
        self.queued.append(text)

    def runAndWait(self):
        text = self.queued.pop(0)
        self.started.set()
        self.gate.wait(5)
        if text == self.fail_on:
            raise RuntimeError("SAPI exploded")
        self.spoken.append(text)
        self.started.clear()

    def endLoop(self):
        pass

    def stop(self):
        self.stopped = True


@pytest.fixture
def engine(monkeypatch):
    eng = FakeEngine()
    monkeypatch.setattr(speaker, "_create_engine", lambda *a, **k: eng)
    monkeypatch.setattr(speaker, "_co_initialize", lambda: False)
    return eng


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_say_does_not_block_and_busy_tracks_speech(engine):
    s = speaker.Speaker()
    try:
        assert not s.busy()
        t0 = time.monotonic()
        s.say("first line")
        assert time.monotonic() - t0 < 0.1
        assert s.busy()
        assert engine.started.wait(2)
        assert s.busy()
        engine.gate.set()
        assert wait_for(lambda: not s.busy())
        assert engine.spoken == ["first line"]
        assert engine.thread is not threading.current_thread()
    finally:
        engine.gate.set()
        s.close()


def test_keeps_only_newest_pending_line(engine):
    s = speaker.Speaker()
    try:
        s.say("one")
        assert engine.started.wait(2)
        s.say("two")
        s.say("three")  # replaces "two"
        assert s.busy()
        engine.gate.set()
        assert wait_for(lambda: not s.busy())
        assert engine.spoken == ["one", "three"]
    finally:
        engine.gate.set()
        s.close()


def test_voice_selection_and_rate(engine, caplog):
    caplog.set_level("INFO", logger="gamecoach.output")
    s = speaker.Speaker(voice_name="ZIRA", rate=175)
    s.close()
    assert engine.props["voice"] == "v-zira"
    assert engine.props["rate"] == 175
    assert "Zira" in caplog.text


def test_unknown_voice_falls_back_to_default(engine, caplog):
    caplog.set_level("INFO", logger="gamecoach.output")
    s = speaker.Speaker(voice_name="nonexistent")
    s.close()
    assert engine.props["voice"] == "v-david"
    assert "no TTS voice matches" in caplog.text


def test_survives_engine_error(monkeypatch, caplog):
    eng = FakeEngine(fail_on="bad")
    monkeypatch.setattr(speaker, "_create_engine", lambda *a, **k: eng)
    monkeypatch.setattr(speaker, "_co_initialize", lambda: False)
    eng.gate.set()
    s = speaker.Speaker()
    try:
        s.say("bad")
        assert wait_for(lambda: not s.busy())
        s.say("good")
        assert wait_for(lambda: eng.spoken == ["good"])
        assert wait_for(lambda: not s.busy())
        assert "TTS engine error" in caplog.text
    finally:
        s.close()


def test_engine_init_failure_is_survivable(monkeypatch, caplog):
    def boom(*a, **k):
        raise OSError("no SAPI")

    monkeypatch.setattr(speaker, "_create_engine", boom)
    monkeypatch.setattr(speaker, "_co_initialize", lambda: False)
    s = speaker.Speaker()
    s.say("hello")
    assert wait_for(lambda: not s.busy())
    s.close()
    assert "could not start the TTS engine" in caplog.text


def test_close_stops_thread_and_ignores_later_says(engine):
    s = speaker.Speaker()
    engine.gate.set()
    s.close()
    assert not s._thread.is_alive()
    assert engine.stopped
    s.say("after close")
    assert not s.busy()
    s.close()  # idempotent


def test_list_voices(engine, tmp_path):
    voices = speaker.list_voices(speaker.KokoroSettings(folder=str(tmp_path)))
    assert voices == {
        "kokoro": [],  # not downloaded
        "system": ["Microsoft David Desktop", "Microsoft Zira Desktop"],
    }


def test_sapi_rate_mapping():
    assert speaker._sapi_rate(200) == 0
    assert speaker._sapi_rate(600) == 10
    assert speaker._sapi_rate(10_000) == 10
    assert speaker._sapi_rate(190) == 0
    assert speaker._sapi_rate(66) == -10
