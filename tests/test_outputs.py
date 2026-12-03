"""Tests for LogOutput, MultiOutput and build_outputs (no sound, no windows)."""

from __future__ import annotations

import re
import sys
import types

import pytest

from gamecoach_mcp.sidekick import outputs
from gamecoach_mcp.sidekick.config import OutputConfig
from gamecoach_mcp.sidekick.outputs import LogOutput, MultiOutput, build_outputs


class Rec:
    def __init__(self, busy: bool = False, fail: bool = False) -> None:
        self.lines: list[str] = []
        self._busy = busy
        self.fail = fail
        self.closed = False

    def say(self, text: str) -> None:
        if self.fail:
            raise RuntimeError("say boom")
        self.lines.append(text)

    def busy(self) -> bool:
        if self.fail:
            raise RuntimeError("busy boom")
        return self._busy

    def close(self) -> None:
        self.closed = True
        if self.fail:
            raise RuntimeError("close boom")


def test_log_output_prints_and_appends(tmp_path, capsys):
    path = tmp_path / "lines.log"
    out = LogOutput(str(path))
    out.say("Nice headshot!")
    out.say("Reload, reload \u2014 now!")
    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == 2
    assert re.fullmatch(r"\[\d\d:\d\d:\d\d\] Nice headshot!", printed[0])
    assert path.read_text(encoding="utf-8").splitlines() == printed
    assert out.busy() is False
    out.close()


def test_log_output_without_file(capsys):
    LogOutput().say("hi")
    assert capsys.readouterr().out.strip().endswith("] hi")


def test_log_output_bad_file_does_not_raise(tmp_path, capsys):
    out = LogOutput(str(tmp_path / "missing_dir" / "x.log"))
    out.say("still printed")
    assert "still printed" in capsys.readouterr().out


def test_multi_output_fans_out_and_survives_errors():
    a, bad, b = Rec(), Rec(fail=True), Rec()
    m = MultiOutput([a, bad, b])
    m.say("go")
    assert a.lines == ["go"] and b.lines == ["go"]
    assert m.busy() is False
    m.close()
    assert a.closed and bad.closed and b.closed


def test_multi_output_busy_any():
    assert MultiOutput([Rec(), Rec(busy=True)]).busy() is True
    assert MultiOutput([]).busy() is False


@pytest.fixture
def fake_sinks(monkeypatch):
    """Replace the speaker/overlay modules so build_outputs never touches TTS or Tk."""
    made = []

    class FakeSpeaker(Rec):
        def __init__(self, voice_name=None, rate=190, tts="system", kokoro=None):
            super().__init__()
            self.args = (voice_name, rate)
            self.tts, self.kokoro = tts, kokoro
            made.append(self)

    class FakeOverlay(Rec):
        def __init__(self, seconds=6.0):
            super().__init__()
            self.args = (seconds,)
            made.append(self)

    sp = types.ModuleType("gamecoach_mcp.sidekick.speaker")
    sp.Speaker = FakeSpeaker
    ov = types.ModuleType("gamecoach_mcp.sidekick.overlay")
    ov.Overlay = FakeOverlay
    monkeypatch.setitem(sys.modules, "gamecoach_mcp.sidekick.speaker", sp)
    monkeypatch.setitem(sys.modules, "gamecoach_mcp.sidekick.overlay", ov)
    import gamecoach_mcp.sidekick as pkg

    monkeypatch.setattr(pkg, "speaker", sp, raising=False)
    monkeypatch.setattr(pkg, "overlay", ov, raising=False)
    return made, FakeSpeaker, FakeOverlay


def test_build_outputs_all(fake_sinks, tmp_path):
    _made, FakeSpeaker, FakeOverlay = fake_sinks
    cfg = OutputConfig(voice=True, voice_name="zira", voice_rate=210, overlay=True,
                       overlay_seconds=3.5, log_file=str(tmp_path / "l.log"))
    m = build_outputs(cfg)
    assert isinstance(m, MultiOutput)
    kinds = [type(o) for o in m.outputs]
    assert kinds == [LogOutput, FakeSpeaker, FakeOverlay]
    assert m.outputs[0]._log_file == cfg.log_file
    assert m.outputs[1].args == ("zira", 210)
    assert m.outputs[1].tts == "auto"
    assert m.outputs[1].kokoro.model == "kokoro-v1.0.onnx"
    assert m.outputs[2].args == (3.5,)


def test_build_outputs_log_only(fake_sinks):
    made, *_ = fake_sinks
    m = build_outputs(OutputConfig(voice=False, overlay=False))
    assert [type(o) for o in m.outputs] == [LogOutput]
    assert made == []


def test_outputs_module_does_not_import_tts_or_tk_eagerly():
    with open(outputs.__file__, encoding="utf-8") as f:
        src = f.read()
    top = src.split("def build_outputs")[0]
    assert "pyttsx3" not in top and "tkinter" not in top
