"""Tests for the Kokoro TTS engine and backend selection, with fake model and audio (no sound)."""

from __future__ import annotations

import threading

import numpy as np
import pytest

from gamecoach_mcp.sidekick import kokoro_tts, speaker


class FakeKokoro:
    def __init__(self):
        self.calls: list[tuple[str, str, float]] = []
        self.langs: list[str] = []

    def get_voices(self):
        return ["af_heart", "am_michael", "bf_emma"]

    def create(self, text, voice, speed, lang="en-us"):
        self.calls.append((text, voice, speed))
        self.langs.append(lang)
        return np.ones(240, dtype=np.float32), kokoro_tts.SAMPLE_RATE


class FakeStream:
    def __init__(self, sd):
        self.sd = sd
        self.polls = 0

    @property
    def active(self):
        self.polls += 1
        return self.polls <= self.sd.active_polls and not self.sd.stopped


class FakeSd:
    def __init__(self, active_polls=0):
        self.active_polls = active_polls
        self.played: list[int] = []
        self.stopped = False
        self.stream = None

    def play(self, audio, rate):
        assert rate == kokoro_tts.SAMPLE_RATE
        self.played.append(len(audio))
        self.stream = FakeStream(self)

    def get_stream(self):
        return self.stream

    def stop(self):
        self.stopped = True


def make_engine(sd=None):
    eng = kokoro_tts.KokoroEngine.__new__(kokoro_tts.KokoroEngine)
    eng._sd = sd or FakeSd()
    eng._kokoro = FakeKokoro()
    eng._voice = kokoro_tts.DEFAULT_VOICE
    eng._speed = 1.0
    eng._queue = []
    eng.interrupt_event = threading.Event()
    return eng


def test_speaks_each_sentence_with_a_gap_between():
    eng = make_engine()
    eng.say("Nice shot! Watch the flank.")
    eng.runAndWait()
    assert [c[0] for c in eng._kokoro.calls] == ["Nice shot!", "Watch the flank."]
    gap = int(kokoro_tts._SENTENCE_GAP * kokoro_tts.SAMPLE_RATE)
    assert eng._sd.played == [240 + gap, 240]


def test_voice_and_rate_properties():
    eng = make_engine()
    names = [v.name for v in eng.getProperty("voices")]
    assert names == ["af_heart", "am_michael", "bf_emma"]
    eng.setProperty("voice", "am_michael")
    eng.setProperty("rate", 285)
    eng.say("Go.")
    eng.runAndWait()
    assert eng._kokoro.calls == [("Go.", "am_michael", 1.5)]
    with pytest.raises(ValueError):
        eng.setProperty("voice", "Microsoft Zira")


def test_british_voices_get_british_pronunciation():
    eng = make_engine()
    eng.setProperty("voice", "bf_emma")
    eng.say("Brilliant.")
    eng.setProperty("voice", "am_michael")
    eng.runAndWait()  # voice is read at speak time
    eng._voice = "bf_emma"
    eng.say("Lovely.")
    eng.runAndWait()
    assert eng._kokoro.langs == ["en-us", "en-gb"]
    assert kokoro_tts.voice_lang("bm_fable") == "en-gb"
    assert kokoro_tts.voice_lang("af_heart") == "en-us"


def test_interrupt_cuts_playback_and_skips_rest():
    sd = FakeSd(active_polls=10**6)  # playback never finishes on its own
    eng = make_engine(sd)
    threading.Timer(0.1, eng.interrupt_event.set).start()
    eng.say("One. Two. Three.")
    eng.runAndWait()
    assert sd.stopped
    assert len(sd.played) == 1


def test_speed_mapping_and_sentence_split():
    assert kokoro_tts.kokoro_speed(190) == 1.0
    assert kokoro_tts.kokoro_speed(10) == 0.5
    assert kokoro_tts.kokoro_speed(10_000) == 2.0
    assert kokoro_tts.split_sentences("  Hi. Is that you?  Yes!") == ["Hi.", "Is that you?", "Yes!"]
    assert kokoro_tts.split_sentences("   ") == []


def test_missing_files_without_download(tmp_path):
    settings = kokoro_tts.KokoroSettings(folder=str(tmp_path), download=False)
    with pytest.raises(FileNotFoundError):
        kokoro_tts.ensure_models(settings)


# --- backend selection ------------------------------------------------------------------------


@pytest.fixture
def backends(monkeypatch):
    made = []

    class FakeKokoroEngine:
        fail = False

        def __init__(self, settings=None):
            if FakeKokoroEngine.fail:
                raise RuntimeError("no model")
            made.append("kokoro")

    monkeypatch.setattr(kokoro_tts, "KokoroEngine", FakeKokoroEngine)
    monkeypatch.setattr(speaker, "_SapiEngine", lambda: made.append("system") or "sapi")
    monkeypatch.setattr(speaker.sys, "platform", "win32")
    return made, FakeKokoroEngine


def test_auto_prefers_kokoro_when_installed(backends, monkeypatch):
    made, _ = backends
    monkeypatch.setattr(kokoro_tts, "available", lambda: True)
    speaker._create_engine("auto")
    monkeypatch.setattr(kokoro_tts, "available", lambda: False)
    speaker._create_engine("auto")
    assert made == ["kokoro", "system"]


def test_auto_falls_back_when_kokoro_fails(backends, monkeypatch, caplog):
    _made, fake = backends
    fake.fail = True
    monkeypatch.setattr(kokoro_tts, "available", lambda: True)
    assert speaker._create_engine("auto") == "sapi"
    assert "using the system voice" in caplog.text
    with pytest.raises(RuntimeError):
        speaker._create_engine("kokoro")  # asked for explicitly: no silent fallback


def test_unknown_backend(backends):
    with pytest.raises(ValueError):
        speaker._create_engine("tinytts")
