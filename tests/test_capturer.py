import time

from gamecoach_mcp.buffer import FrameBuffer
from gamecoach_mcp.capturer import Capturer
from gamecoach_mcp.sidekick.config import CaptureConfig


def test_capturer_primary_monitor():
    buf = FrameBuffer(10)
    seen = []
    cap = Capturer(CaptureConfig(fps=4, max_width=320), buf, on_frame=seen.append)
    cap.start()
    time.sleep(1.1)
    cap.stop()
    assert 3 <= len(buf) <= 6
    assert len(seen) == len(buf)
    assert buf.latest().width == 320
    times = [f.t for f in buf.window(10)]
    assert times == sorted(times)
    assert cap.status == "stopped"
    assert not cap.running


def test_capturer_status_while_capturing():
    cap = Capturer(CaptureConfig(fps=4, max_width=160), FrameBuffer(5))
    cap.start()
    time.sleep(0.5)
    assert cap.status.startswith("capturing")
    cap.stop()


def test_capturer_missing_window_captures_nothing():
    buf = FrameBuffer(10)
    cfg = CaptureConfig(window_title="no such window ☃ xyzzy 12345", fps=8, max_width=160)
    cap = Capturer(cfg, buf)
    cap.start()
    time.sleep(0.5)
    assert "waiting for window" in cap.status
    cap.stop()
    assert len(buf) == 0


def test_on_frame_exception_keeps_running():
    calls = []

    def boom(frame):
        calls.append(frame)
        raise RuntimeError("boom")

    cap = Capturer(CaptureConfig(fps=8, max_width=160), FrameBuffer(10), on_frame=boom)
    cap.start()
    time.sleep(0.6)
    cap.stop()
    assert len(calls) >= 3
