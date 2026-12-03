from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from gamecoach_mcp.frames import THUMB_SIZE, Frame
from gamecoach_mcp.sidekick.config import TriggerConfig
from gamecoach_mcp.sidekick.trigger import Trigger

DT = 0.25  # 4 fps


def frame(t: float, level: int) -> Frame:
    """A uniform grey thumb: motion between two such frames is |a - b| / 255."""
    thumb = Image.new("L", THUMB_SIZE, level)
    return Frame(t, jpeg=b"", width=64, height=36, thumb=thumb)


def cfg(**kw: float) -> TriggerConfig:
    base = {
        "scene_change_threshold": 0.25,
        "action_threshold": 0.06,
        "action_seconds": 1.0,
        "heartbeat_seconds": 1000.0,
        "min_gap_seconds": 5.0,
        "max_lines_per_hour": 100,
    }
    base.update(kw)
    return TriggerConfig(**base)  # type: ignore[arg-type]


SCENE = 100  # level jump of 100/255 ~= 0.39 -> scene change
ACT = 26  # level jump of 26/255 ~= 0.10 -> action, not a scene change


def test_motion_is_mean_abs_diff_normalised() -> None:
    trig = Trigger(cfg())
    assert trig.last_motion == 0.0
    trig.observe(frame(0.0, 0))
    a = np.zeros((36, 64), dtype=np.uint8)
    a[:, :32] = 255  # half the pixels change fully -> 0.5
    trig.observe(Frame(DT, b"", 64, 36, Image.fromarray(a, "L")))
    assert trig.last_motion == pytest.approx(0.5)


def test_first_frame_never_fires() -> None:
    trig = Trigger(cfg(heartbeat_seconds=0.0))
    trig.request()
    assert trig.observe(frame(0.0, 255)) is None
    # The pending request is honoured on the next frame.
    assert trig.observe(frame(DT, 255)) == "player asked"


def test_scene_change() -> None:
    trig = Trigger(cfg())
    assert trig.observe(frame(0.0, 0)) is None
    assert trig.observe(frame(DT, 50)) is None  # ~0.2, below 0.25
    assert trig.observe(frame(2 * DT, 50 + SCENE)) == "scene change"
    assert trig.last_motion == pytest.approx(SCENE / 255)


def test_sustained_action_fires_once_per_streak() -> None:
    trig = Trigger(cfg(min_gap_seconds=0.0))
    out = []
    for i in range(12):
        out.append(trig.observe(frame(i * DT, ACT * (i % 2))))
    # Motion from frame 1 on covers t=0..; 1.0 s of action is reached at frame 4 (t=1.0).
    assert out[:4] == [None] * 4
    assert out[4] == "sustained action"
    # The streak restarts at frame 4, so the next fire is another full second later.
    assert out[5:8] == [None] * 3
    assert out[8] == "sustained action"


def test_action_streak_broken_by_calm_frame() -> None:
    trig = Trigger(cfg())
    levels = [0, ACT, 0, 0, ACT, 0, ACT, 0]  # calm at index 3 (t=0.75)
    out = [trig.observe(frame(i * DT, lv)) for i, lv in enumerate(levels)]
    # Without the calm frame it would fire at t=1.0; the new run starts at t=0.75.
    assert out[:7] == [None] * 7
    assert out[7] == "sustained action"


def test_heartbeat_starts_at_first_frame() -> None:
    trig = Trigger(cfg(heartbeat_seconds=10.0, min_gap_seconds=0.0))
    t0 = 100.0
    assert trig.observe(frame(t0, 50)) is None
    assert trig.observe(frame(t0 + 9.75, 50)) is None
    assert trig.observe(frame(t0 + 10.0, 50)) == "heartbeat"
    # Fired -> the heartbeat clock restarts from that fire.
    assert trig.observe(frame(t0 + 19.75, 50)) is None
    assert trig.observe(frame(t0 + 20.0, 50)) == "heartbeat"


def test_spoke_resets_heartbeat() -> None:
    trig = Trigger(cfg(heartbeat_seconds=10.0, min_gap_seconds=0.0))
    trig.observe(frame(0.0, 50))
    trig.spoke(8.0)
    assert trig.observe(frame(10.0, 50)) is None
    assert trig.observe(frame(17.75, 50)) is None
    assert trig.observe(frame(18.0, 50)) == "heartbeat"


def test_min_gap_blocks_automatic_fires() -> None:
    trig = Trigger(cfg(min_gap_seconds=5.0))
    trig.observe(frame(0.0, 0))
    assert trig.observe(frame(0.25, SCENE)) == "scene change"
    assert trig.observe(frame(0.5, 0)) is None  # scene change, but within the gap
    assert trig.observe(frame(5.0, SCENE)) is None  # gap > 1 s is not motion
    assert trig.observe(frame(5.25, 0)) == "scene change"  # 5.0 s after the last fire


def test_action_streak_waits_for_min_gap() -> None:
    trig = Trigger(cfg(min_gap_seconds=5.0))
    trig.observe(frame(0.0, 0))
    assert trig.observe(frame(0.25, SCENE)) == "scene change"
    out = [trig.observe(frame(0.25 + i * DT, SCENE - ACT * (i % 2))) for i in range(1, 21)]
    # Action is sustained well before 5 s, but it only fires once the gap allows (t=5.25).
    assert out[:-1] == [None] * 19
    assert out[-1] == "sustained action"


def test_manual_bypasses_min_gap_and_heartbeat() -> None:
    trig = Trigger(cfg(min_gap_seconds=60.0))
    trig.observe(frame(0.0, 0))
    assert trig.observe(frame(0.25, SCENE)) == "scene change"
    trig.request("what now?")
    assert trig.observe(frame(0.5, SCENE)) == "what now?"
    assert trig.observe(frame(0.75, SCENE)) is None  # request consumed


def test_priority() -> None:
    # Manual, scene change and sustained action can all apply on the last frame.
    def run(manual: bool, scene: bool, action: bool) -> str | None:
        trig = Trigger(cfg(heartbeat_seconds=1.0, min_gap_seconds=0.0, action_seconds=0.75))
        levels = [0, ACT, 0] if action else [0, 0, 0]
        for i, lv in enumerate(levels):
            trig.spoke(i * DT)  # keep the heartbeat quiet during setup
            assert trig.observe(frame(i * DT, lv)) is None
        if manual:
            trig.request()
        last = levels[-1] + (SCENE if scene else ACT if action else 0)
        return trig.observe(frame(3 * DT, last))

    # Heartbeat vs. the others is covered by the two tests below.
    assert run(manual=True, scene=True, action=True) == "player asked"
    assert run(manual=False, scene=True, action=True) == "scene change"
    assert run(manual=False, scene=False, action=True) == "sustained action"


def test_action_beats_heartbeat() -> None:
    trig = Trigger(cfg(heartbeat_seconds=1.0, min_gap_seconds=0.0))
    out = [trig.observe(frame(i * DT, ACT * (i % 2))) for i in range(5)]
    assert out[4] == "sustained action"  # heartbeat was also due at t=1.0


def test_scene_beats_heartbeat() -> None:
    trig = Trigger(cfg(heartbeat_seconds=1.0, min_gap_seconds=0.0))
    for i in range(4):
        trig.observe(frame(i * DT, 0))
    assert trig.observe(frame(1.0, SCENE)) == "scene change"


def test_hourly_cap_counts_manual_and_rolls() -> None:
    trig = Trigger(cfg(max_lines_per_hour=2, min_gap_seconds=0.0))
    trig.observe(frame(0.0, 0))
    assert trig.observe(frame(0.25, SCENE)) == "scene change"
    trig.request()
    assert trig.observe(frame(0.5, SCENE)) == "player asked"
    trig.request()
    assert trig.observe(frame(0.75, 0)) is None  # capped, request dropped
    assert trig.observe(frame(1.0, SCENE)) is None  # capped
    assert trig.observe(frame(1.25, 0)) is None  # request was not kept for later
    assert trig.observe(frame(3600.0, SCENE)) is None  # after a long gap: not motion
    assert trig.observe(frame(3600.125, 0)) is None  # scene change, but still capped
    # The first fire (t=0.25) leaves the rolling window at t=3600.25.
    assert trig.observe(frame(3600.25, SCENE)) == "scene change"
    assert trig.observe(frame(3600.5, 0)) == "scene change"  # the t=0.5 fire left too
    assert trig.observe(frame(3600.75, SCENE)) is None  # two fires in the last hour


def test_time_gap_is_not_motion() -> None:
    trig = Trigger(cfg())
    trig.observe(frame(0.0, 0))
    assert trig.observe(frame(30.0, 255)) is None  # minimised, came back to a new picture
    assert trig.last_motion == 0.0
    assert trig.observe(frame(30.25, 255)) is None


def test_time_gap_breaks_action_streak() -> None:
    trig = Trigger(cfg())
    levels = [0, ACT, 0, ACT]
    out = [trig.observe(frame(i * DT, lv)) for i, lv in enumerate(levels)]  # 0.75 s of action
    out.append(trig.observe(frame(10.0, 0)))  # gap
    out.append(trig.observe(frame(10.25, ACT)))
    out.append(trig.observe(frame(10.5, 0)))
    assert out == [None] * 7
