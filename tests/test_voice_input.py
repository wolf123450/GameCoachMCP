import asyncio

import numpy as np

from gamecoach_mcp.sidekick.config import SidekickConfig, VoiceInputConfig
from gamecoach_mcp.sidekick.hotkey import vk_code, watch_key
from gamecoach_mcp.sidekick.live import LiveSession
from gamecoach_mcp.sidekick.trigger import PLAYER_ASKED, PLAYER_SAID, Trigger
from gamecoach_mcp.sidekick.voice_input import WHISPER_RATE, MicRecorder, VoiceInput, resample


def test_resample_length_and_dtype():
    audio = np.sin(np.linspace(0, 100, 44_100)).astype(np.float32)
    out = resample(audio, 44_100)
    assert out.dtype == np.float32
    assert abs(out.size - WHISPER_RATE) <= 1


class _FakeRecorder(MicRecorder):
    """A recorder fed by hand instead of a sound card."""

    def open(self) -> None:
        self.rate = WHISPER_RATE

    def feed(self, seconds: float) -> None:
        self._callback(np.zeros((int(WHISPER_RATE * seconds), 1), np.float32), 0, None, None)


def test_recorder_keeps_preroll_and_take():
    cfg = VoiceInputConfig(preroll_seconds=0.25)
    rec = _FakeRecorder(cfg)
    rec.open()
    for _ in range(10):
        rec.feed(0.1)  # 1s of idle audio: only ~0.25s of pre-roll is kept
    rec.begin()
    rec.feed(1.0)
    audio = rec.end()
    assert 1.2 * WHISPER_RATE <= audio.size <= 1.4 * WHISPER_RATE
    assert rec.end().size == 0  # nothing buffered after the take


class _FakeTranscriber:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, audio: np.ndarray) -> str:
        self.calls += 1
        return self.text


async def test_push_to_talk_transcribes_on_release():
    cfg = VoiceInputConfig(enabled=True, min_seconds=0.2, preroll_seconds=0.3)
    rec = _FakeRecorder(cfg)
    heard: list[str] = []
    vi = VoiceInput(cfg, heard.append, transcriber=_FakeTranscriber("push or hold?"), recorder=rec)
    rec.open()
    vi._pressed()
    rec.feed(0.5)
    vi._released()
    await asyncio.sleep(0.05)
    assert heard == ["push or hold?"]


async def test_short_tap_is_a_request_not_a_take():
    cfg = VoiceInputConfig(enabled=True, min_seconds=0.3, preroll_seconds=0)
    rec = _FakeRecorder(cfg)
    fake = _FakeTranscriber("x")
    taps: list[bool] = []
    vi = VoiceInput(
        cfg, lambda _t: None, on_tap=lambda: taps.append(True), transcriber=fake, recorder=rec
    )
    rec.open()
    vi._pressed()
    rec.feed(0.1)
    vi._released()
    await asyncio.sleep(0.05)
    assert fake.calls == 0 and taps == [True]


async def test_watch_key_press_and_release():
    states = iter([False, True, True, False, False])
    events: list[str] = []

    def is_down(vk: int) -> bool:
        assert vk == vk_code("F10")
        return next(states, False)

    task = asyncio.create_task(
        watch_key(
            "F10",
            lambda: events.append("down"),
            lambda: events.append("up"),
            poll_s=0.001,
            is_down=is_down,
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    assert events == ["down", "up"]


def test_said_request_is_not_replaced_by_hotkey():
    t = Trigger(SidekickConfig().trigger)
    t.request(PLAYER_SAID)
    t.request(PLAYER_ASKED)
    assert t._pending == PLAYER_SAID


def _cfg() -> SidekickConfig:
    cfg = SidekickConfig()
    cfg.output.voice = False
    cfg.trigger.hotkey = None
    cfg.trigger.heartbeat_seconds = 1000
    return cfg


async def test_live_session_delivers_what_the_player_said():
    session = LiveSession(_cfg())
    await session.start(None)
    try:
        session._on_heard("where is their Mercy?")
        moment = await session.wait_for_moment(timeout=5)
        assert moment is not None
        assert moment.reason == PLAYER_SAID and moment.said == "where is their Mercy?"
        long = " ".join(["word"] * 25)
        assert session.say(long) == f"Spoken: {long}"  # answers get the bigger word budget
    finally:
        await session.stop()


async def test_repeated_hotkey_presses_merge():
    session = LiveSession(_cfg())
    await session.start(None)
    try:
        session._on_hotkey()
        session._on_hotkey()
        session._on_hotkey()
        assert await session.wait_for_moment(timeout=5) is not None
        assert session.stats["asks_merged"] == 2
        session.say("Here you go")
        session._on_hotkey()  # answered, so a new press counts again
        assert session.stats["asks_merged"] == 2
    finally:
        await session.stop()


def test_vk_codes():
    assert vk_code("F10") == 0x79
    assert vk_code("mouse5") == 0x06
    assert vk_code("Num 3") == 0x63
    assert vk_code("g") == ord("G")
    assert vk_code("`") == vk_code("backtick") == 0xC0
    import pytest

    with pytest.raises(ValueError):
        vk_code("Hyper")


def test_echo_detection():
    from gamecoach_mcp.sidekick.live import is_echo

    spoken = ["Final: thirty-four elims, three deaths."]
    assert is_echo("Final", spoken)
    assert is_echo("three deaths.", spoken)
    assert not is_echo("What do you think of my stats?", spoken)
    assert not is_echo("", spoken)


async def test_live_session_drops_its_own_voice():
    session = LiveSession(_cfg())
    await session.start(None)
    try:
        session._spoken = [(__import__("time").monotonic(), "Round one is yours.")]
        session._press_overlapped = True
        session._on_heard("round one")
        assert session.stats["echo_dropped"] == 1 and session._said is None
        session._on_heard("should I swap?")
        assert session._said == "should I swap?"
    finally:
        await session.stop()


def test_speaker_interrupt_cuts_and_drops_pending():
    import threading

    from gamecoach_mcp.sidekick import speaker

    sp = speaker.Speaker.__new__(speaker.Speaker)
    sp._cond = threading.Condition()
    sp._interrupt = threading.Event()
    sp._pending, sp._speaking = "next line", True
    sp.interrupt()
    assert sp._pending is None and sp._interrupt.is_set()
