import asyncio
from collections.abc import Sequence

from gamecoach_mcp import server
from gamecoach_mcp.sidekick.app import Sidekick
from gamecoach_mcp.sidekick.config import PersonaConfig, SidekickConfig, SummaryConfig
from gamecoach_mcp.sidekick.highlights import (
    SESSION_END,
    Highlight,
    HighlightReel,
    summary_guide,
    summary_path,
)
from gamecoach_mcp.sidekick.live import LiveSession


def hl(t: float, reason: str = "heartbeat", size: int = 10, **kw) -> Highlight:
    return Highlight(t, b"x" * size, reason, **kw)


def reel(**kw) -> HighlightReel:
    r = HighlightReel(SummaryConfig(**kw))
    r.reset()
    return r


# ---- HighlightReel ---------------------------------------------------------------------------


def test_count_cap_evicts_least_interesting_oldest_first():
    r = reel(max_highlights=3)
    r.add(hl(1, note="final scoreboard"))
    r.add(hl(2, "heartbeat"))
    r.add(hl(3, "scene change", line="Nice triple!"))
    r.add(hl(4, "heartbeat"))
    r.add(hl(5, "heartbeat"))
    kept = [h.t for h in r.items()]
    # The two oldest heartbeats go; the noted frame and the spoken-about one stay.
    assert kept == [1, 3, 5]


def test_byte_cap():
    r = reel(max_highlight_mb=100 / (1024 * 1024))  # 100 bytes
    for t in range(5):
        r.add(hl(t, size=40))
    assert r.nbytes <= 100 and len(r) == 2
    assert [h.t for h in r.items()] == [3, 4]


def test_select_prefers_notes_and_lines_and_returns_oldest_first():
    r = reel()
    for t in range(20):
        r.add(hl(t))
    r.add(hl(20.5, "scene change", line="Got him"))
    r.add(hl(21, "marked", note="Victory 2-0"))
    picked = r.select(4)
    assert [h.t for h in picked] == sorted(h.t for h in picked)
    assert {20.5, 21} <= {h.t for h in picked}
    assert len(picked) == 4
    assert picked[-1].t == 21


def test_select_after_and_spread():
    r = reel()
    for t in range(10):
        r.add(hl(t))
    assert [h.t for h in r.select(3)] == [0, 4, 9]  # spread, newest kept
    assert [h.t for h in r.select(10, after=7)] == [8, 9]
    assert r.select(0) == []


def test_label():
    r = reel()
    r.started_at = 100.0
    h = hl(100.0 + 192, "player said", said="what killed me?", line="Ana sleep dart.")
    assert r.label(h) == (
        '[03:12] player said; player said: "what killed me?"; you said: "Ana sleep dart."'
    )
    assert "note: final scoreboard" in r.label(hl(101, "marked", note="final scoreboard"))



def test_summary_path_and_guide(tmp_path):
    cfg = SummaryConfig(folder=str(tmp_path))
    persona = PersonaConfig(game="Overwatch 2")
    p = summary_path(cfg, persona, 0.0)
    assert p.parent == tmp_path and p.name.endswith("-overwatch-2.md")
    guide = summary_guide(persona)
    for section in ("Result", "Stats", "Key moments", "Lessons learned", "Work on next time"):
        assert section in guide
    assert "Overwatch 2" in guide


# ---- LiveSession -----------------------------------------------------------------------------


def _cfg(tmp_path=None) -> SidekickConfig:
    cfg = SidekickConfig()
    cfg.output.voice = False
    cfg.trigger.hotkey = None
    cfg.trigger.heartbeat_seconds = 1.0
    cfg.trigger.min_gap_seconds = 0.5
    cfg.persona.game = "Overwatch 2"
    if tmp_path is not None:
        cfg.summary.folder = str(tmp_path)
    return cfg


async def test_live_session_keeps_highlights_and_summarizes():
    session = LiveSession(_cfg())
    await session.start(None)
    try:
        assert session.keep_highlight("too early").startswith("Nothing")
        m1 = await session.wait_for_moment(timeout=5)
        assert m1 is not None
        assert session.say("First line").startswith("Spoken")
        m2 = await session.wait_for_moment(timeout=5)
        assert m2 is not None
        assert session.keep_highlight("final  scoreboard: 24 elims", frame=0).startswith("Kept")
        assert session.keep_highlight("x", frame=99).startswith("No frame")
        items = session.highlights.items()
        assert [h.reason for h in items] == ["heartbeat", "heartbeat", "marked"]
        assert items[0].line == "First line" and items[1].line is None
        assert items[2].note == "final scoreboard: 24 elims"
        assert items[2].jpeg == m2.frames[0].jpeg

        chosen = session.summary(12)
        assert [h.t for h in chosen] == sorted(h.t for h in chosen) and len(chosen) == 3
        # The recap's spoken line is never dropped as late.
        await asyncio.sleep(0.2)
        session.cfg.mcp.say_stale_seconds = 0.1
        assert session.say("You won two nil. Work on staying grouped.").startswith("Spoken")
        # Nothing new since that recap.
        assert session.summary(12) == []
    finally:
        stats = await session.stop()
    assert stats["highlights"] == 4
    assert session.highlights.items()[-1].reason == SESSION_END
    # Only the closing frame is new, so there's nothing left to recap...
    assert session.summary(12) == []
    # ...unless the whole session is asked for. Highlights outlive stop().
    assert len(session.summary(12, whole_session=True)) == 4


async def test_game_summary_tool(monkeypatch, tmp_path):
    session = LiveSession(_cfg(tmp_path))
    monkeypatch.setattr(server, "_session", session)
    assert server.game_summary()[0].startswith("No new highlights")
    await session.start(None)
    try:
        assert await session.wait_for_moment(timeout=5) is not None
        session.say("Nice one")
        server.keep_highlight("Victory 2-0")
    finally:
        stopped = await server.stop_watching()
    assert "game_summary" in stopped
    out = server.game_summary(max_frames=12)
    header, rest = out[0], out[1:]
    assert "Work on next time" in header and str(tmp_path) in header
    labels = rest[0::2]
    images = rest[1::2]
    # The note lands on the moment's own frame rather than a duplicate of it.
    assert len(labels) == len(images) == 2
    assert 'note: Victory 2-0; you said: "Nice one"' in labels[0]
    assert SESSION_END in labels[1]
    assert all(isinstance(i, server.Image) for i in images)


def test_instructions_mention_summary_tools():
    from gamecoach_mcp.sidekick.live import sidekick_instructions

    text = sidekick_instructions(_cfg())
    assert "game_summary" in text and "keep_highlight" in text


# ---- standalone program ----------------------------------------------------------------------


class RecordingModel:
    name = "fake:recording"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[dict] = []

    async def complete(
        self, system: str, images: Sequence[bytes], text: str, max_output_tokens: int
    ) -> str:
        self.calls.append({"images": list(images), "text": text})
        return self.reply


async def test_app_write_summary(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.model.provider = "fake"
    sidekick = Sidekick(cfg)
    assert await sidekick.write_summary() is None  # nothing kept yet
    sidekick.model = RecordingModel("## Result\nVictory 2-0.")
    t = sidekick.highlights.started_at
    sidekick.highlights.add(hl(t + 5, "scene change", line="Triple kill!"))
    sidekick.highlights.add(hl(t + 65, SESSION_END))
    path = await sidekick.write_summary()
    assert path is not None and path.parent == tmp_path
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Overwatch 2 recap") and "Victory 2-0." in text
    call = sidekick.model.calls[0]
    assert len(call["images"]) == 2
    assert '[00:05] scene change; you said: "Triple kill!"' in call["text"]
    assert "[01:05] session end" in call["text"]
    sidekick.outputs.close()

