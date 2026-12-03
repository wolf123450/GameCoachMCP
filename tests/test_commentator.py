import itertools
from collections.abc import Sequence

import pytest
from PIL import Image

from gamecoach_mcp.frames import THUMB_SIZE, Frame
from gamecoach_mcp.providers.base import ProviderError
from gamecoach_mcp.sidekick.commentator import Commentator, clean_line, pick_frames
from gamecoach_mcp.sidekick.config import ModelConfig, PersonaConfig

THUMB = Image.new("L", THUMB_SIZE)


def frame(t: float) -> Frame:
    return Frame(t=t, jpeg=f"jpeg@{t:.2f}".encode(), width=768, height=432, thumb=THUMB)


def frames_at_fps(start: float, end: float, fps: float = 4.0) -> list[Frame]:
    n = round((end - start) * fps) + 1
    return [frame(start + i / fps) for i in range(n)]


class RecordingModel:
    name = "fake:recording"

    def __init__(self, reply: str = "Nice shot!", error: Exception | None = None) -> None:
        self.reply = reply
        self.error = error
        self.calls: list[dict] = []

    async def complete(
        self, system: str, images: Sequence[bytes], text: str, max_output_tokens: int
    ) -> str:
        self.calls.append(
            {"system": system, "images": list(images), "text": text, "max": max_output_tokens}
        )
        if self.error:
            raise self.error
        return self.reply


# ---- pick_frames ---------------------------------------------------------------------------


def test_pick_frames_spread_and_newest():
    fs = frames_at_fps(0.0, 10.0)  # 41 frames
    picked = pick_frames(fs, 4, 2.5)
    assert len(picked) == 4
    assert picked[-1] is fs[-1]
    assert picked[0].t == pytest.approx(7.5)
    assert [f.t for f in picked] == sorted(f.t for f in picked)
    gaps = [b.t - a.t for a, b in itertools.pairwise(picked)]
    assert max(gaps) - min(gaps) <= 0.25 + 1e-9


def test_pick_frames_fewer_than_n():
    fs = [frame(1.0), frame(1.25)]
    assert pick_frames(fs, 4, 2.5) == fs


def test_pick_frames_ignores_old_frames():
    fs = [frame(0.0), frame(9.0), frame(10.0)]
    assert pick_frames(fs, 4, 2.5) == fs[1:]


def test_pick_frames_edge_cases():
    fs = frames_at_fps(0.0, 3.0)
    assert pick_frames([], 4, 2.5) == []
    assert pick_frames(fs, 0, 2.5) == []
    assert pick_frames(fs, 1, 2.5) == [fs[-1]]
    picked = pick_frames(fs, 2, 2.5)
    assert picked[-1] is fs[-1] and picked[0].t == pytest.approx(0.5)


def test_pick_frames_uneven_timing_no_duplicates():
    fs = [frame(t) for t in (0.0, 0.1, 0.2, 2.4, 2.5)]
    picked = pick_frames(fs, 4, 2.5)
    assert len(picked) == 4
    assert len({id(f) for f in picked}) == 4
    assert picked[-1] is fs[-1]


# ---- clean_line ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["SKIP", "skip", "Skip.", " SKIP! ", '"SKIP"', "**SKIP**", "", "   \n  ", None, "``"],
)
def test_clean_line_silence(raw):
    assert clean_line(raw, 15) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('"Nice flick!"', "Nice flick!"),
        ("“Clean headshot.”", "Clean headshot."),
        ("**Reload, now!**", "Reload, now!"),
        ("\n\n  Watch the left door.\nSecond line ignored", "Watch the left door."),
        ("- Back off, you're one shot.", "Back off, you're one shot."),
        ("Sidekick: That was rough.", "That was rough."),
        ("Line: Push now!", "Push now!"),
        ("Wow: what a shot", "Wow: what a shot"),
        ("Skip that reload next time.", "Skip that reload next time."),
    ],
)
def test_clean_line_cleanup(raw, expected):
    assert clean_line(raw, 15, speaker="Sidekick") == expected


def test_clean_line_hard_cap():
    raw = " ".join(f"w{i}" for i in range(50))
    out = clean_line(raw, 5)
    assert out is not None
    assert len(out.split()) == 10
    assert out.endswith("...")


# ---- Commentator ---------------------------------------------------------------------------


def make(reply="Nice shot!", **persona_kw):
    model = RecordingModel(reply)
    persona = PersonaConfig(**persona_kw)
    cfg = ModelConfig(frames_per_comment=4, frame_window_seconds=2.5, max_output_tokens=777)
    return model, Commentator(model, persona, cfg)


async def test_comment_sends_picked_frames_and_returns_line():
    model, c = make('"Nice shot!"')
    fs = frames_at_fps(0.0, 10.0)
    out = await c.comment(fs, "scene change")
    assert out == "Nice shot!"
    (call,) = model.calls
    assert call["images"] == [f.jpeg for f in pick_frames(fs, 4, 2.5)]
    assert call["images"][-1] == fs[-1].jpeg
    assert call["max"] == 777
    assert "scene change" in call["text"]
    assert "SKIP" in call["text"]


async def test_system_prompt_content_and_stability():
    model, c = make(name="Vex", game="Valorant", style="Dry wit.", max_words=12)
    fs = frames_at_fps(0.0, 5.0)
    await c.comment(fs, "heartbeat")
    c.record_spoken("First line", 4.0)
    await c.comment(fs, "sustained action")
    s1, s2 = model.calls[0]["system"], model.calls[1]["system"]
    assert s1 == s2  # stable, so it caches
    for needle in ("Vex", "Valorant", "Dry wit.", "12 words", "SKIP", "oldest first", "2.5"):
        assert needle in s1
    assert "First line" not in s1


async def test_system_prompt_without_game():
    model, c = make(game="")
    await c.comment(frames_at_fps(0.0, 3.0), "heartbeat")
    assert "The game is" not in model.calls[0]["system"]


async def test_memory_in_user_text():
    model, c = make()
    c.record_spoken("Old line", 1.0)
    c.record_spoken("Newer line", 6.0)
    await c.comment(frames_at_fps(0.0, 10.0), "heartbeat")
    text = model.calls[0]["text"]
    assert "9s ago: Old line" in text
    assert "4s ago: Newer line" in text
    assert text.index("Old line") < text.index("Newer line")


async def test_memory_is_bounded():
    model = RecordingModel()
    c = Commentator(model, PersonaConfig(), ModelConfig(), memory_lines=2)
    for i in range(5):
        c.record_spoken(f"line{i}", float(i))
    await c.comment(frames_at_fps(0.0, 5.0), "heartbeat")
    text = model.calls[0]["text"]
    assert "line0" not in text and "line2" not in text
    assert "line3" in text and "line4" in text


async def test_player_asked_must_answer():
    model, c = make()
    await c.comment(frames_at_fps(0.0, 3.0), "player asked")
    text = model.calls[0]["text"]
    assert "player asked" in text
    assert "do not reply SKIP" in text
    assert "or exactly SKIP" not in text


async def test_skip_and_empty_return_none():
    for reply in ("SKIP", "skip.", ""):
        _, c = make(reply)
        assert await c.comment(frames_at_fps(0.0, 3.0), "heartbeat") is None


async def test_no_frames_returns_none_without_call():
    model, c = make()
    assert await c.comment([], "heartbeat") is None
    assert model.calls == []


async def test_provider_error_propagates():
    model = RecordingModel(error=ProviderError("down"))
    c = Commentator(model, PersonaConfig(), ModelConfig())
    with pytest.raises(ProviderError):
        await c.comment(frames_at_fps(0.0, 3.0), "heartbeat")


def test_clean_line_strips_label_inside_quotes():
    assert clean_line('"Sidekick: Nice flick!"', 15, "Sidekick") == "Nice flick!"
