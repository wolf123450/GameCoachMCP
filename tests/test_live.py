import asyncio

from gamecoach_mcp import env
from gamecoach_mcp.sidekick.config import SidekickConfig
from gamecoach_mcp.sidekick.live import LiveSession, sidekick_instructions


def _cfg() -> SidekickConfig:
    cfg = SidekickConfig()
    cfg.output.voice = False
    cfg.trigger.hotkey = None
    cfg.trigger.heartbeat_seconds = 1.0
    cfg.trigger.min_gap_seconds = 0.5
    return cfg


async def test_live_session_moment_say_stop():
    session = LiveSession(_cfg())
    status = await session.start(None)
    assert "capturing" in status
    moment = await session.wait_for_moment(timeout=5)
    assert moment is not None and moment.reason == "heartbeat" and moment.frames
    assert session.say("Nice one").startswith("Spoken")
    assert session.say("SKIP").startswith("Nothing")
    stats = await session.stop()
    assert stats["moments"] == 1 and stats["spoken"] == 1
    assert not session.running


async def test_say_drops_late_lines():
    cfg = _cfg()
    cfg.mcp.say_stale_seconds = 0.1
    session = LiveSession(cfg)
    await session.start(None)
    try:
        assert await session.wait_for_moment(timeout=5) is not None
        await asyncio.sleep(0.3)
        assert session.say("Too late").startswith("Dropped")
    finally:
        await session.stop()


def test_instructions_mention_tools():
    text = sidekick_instructions(_cfg(), "Game")
    for tool in ("start_watching", "wait_for_moment", "say", "stop_watching"):
        assert tool in text
    assert 'window_title="Game"' in text


def test_load_dotenv_does_not_override(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text('# comment\nGC_TEST_A="from file"\nexport GC_TEST_B=b\nGC_TEST_C=c\n')
    monkeypatch.setenv("GC_TEST_C", "real")
    monkeypatch.delenv("GC_TEST_A", raising=False)
    monkeypatch.delenv("GC_TEST_B", raising=False)
    assert env.load_dotenv([f]) == [f.resolve()]
    import os

    assert os.environ["GC_TEST_A"] == "from file"
    assert os.environ["GC_TEST_B"] == "b"
    assert os.environ["GC_TEST_C"] == "real"
