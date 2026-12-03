"""Output sink interface: where commentary lines go (voice, overlay, log)."""

from __future__ import annotations

import logging
import sys
import threading
import time
from typing import TYPE_CHECKING, Protocol, TextIO

if TYPE_CHECKING:
    from gamecoach_mcp.sidekick.config import OutputConfig

log = logging.getLogger("gamecoach.output")


class Output(Protocol):
    def say(self, text: str) -> None:
        """Deliver a line. Must return quickly (never block the caller for the line's duration)."""
        ...

    def busy(self) -> bool:
        """True while a previous line is still being delivered (e.g. still being spoken)."""
        ...

    def close(self) -> None:
        ...


# --- Implementations -----------------------------------------------------------------------------


class LogOutput:
    """Prints "[HH:MM:SS] line" to stdout (or `stream`) and optionally appends it to a log file."""

    def __init__(self, log_file: str | None = None, stream: TextIO | None = None) -> None:
        self._log_file = log_file
        self._stream = stream
        self._lock = threading.Lock()

    def say(self, text: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {text}"
        with self._lock:
            try:
                print(line, file=self._stream or sys.stdout, flush=True)
            except Exception:  # e.g. unencodable chars on a legacy console
                log.exception("could not print line")
            if self._log_file:
                try:
                    with open(self._log_file, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                except OSError:
                    log.exception("could not write to log file %s", self._log_file)

    def busy(self) -> bool:
        return False

    def close(self) -> None:
        pass


class MultiOutput:
    """Fans a line out to several outputs. A failure in one never stops the others."""

    def __init__(self, outputs: list[Output]) -> None:
        self.outputs: list[Output] = list(outputs)

    def say(self, text: str) -> None:
        for out in self.outputs:
            try:
                out.say(text)
            except Exception:
                log.exception("%s.say failed", type(out).__name__)

    def interrupt(self) -> None:
        """Cut off whatever is being said (outputs that support it)."""
        for out in self.outputs:
            stop = getattr(out, "interrupt", None)
            if stop is None:
                continue
            try:
                stop()
            except Exception:
                log.exception("%s.interrupt failed", type(out).__name__)

    def busy(self) -> bool:
        for out in self.outputs:
            try:
                if out.busy():
                    return True
            except Exception:
                log.exception("%s.busy failed", type(out).__name__)
        return False

    def close(self) -> None:
        for out in self.outputs:
            try:
                out.close()
            except Exception:
                log.exception("%s.close failed", type(out).__name__)


def kokoro_settings(cfg: OutputConfig):
    from gamecoach_mcp.sidekick.kokoro_tts import KokoroSettings

    return KokoroSettings(
        folder=cfg.kokoro_folder, model=cfg.kokoro_model, threads=cfg.kokoro_threads
    )


def build_outputs(cfg: OutputConfig, log_stream: TextIO | None = None) -> MultiOutput:
    """LogOutput always; Speaker if cfg.voice; Overlay if cfg.overlay."""
    outputs: list[Output] = [LogOutput(cfg.log_file, stream=log_stream)]
    if cfg.voice:
        from gamecoach_mcp.sidekick.speaker import Speaker

        outputs.append(Speaker(cfg.voice_name, cfg.voice_rate, cfg.tts, kokoro_settings(cfg)))
    if cfg.overlay:
        from gamecoach_mcp.sidekick.overlay import Overlay

        outputs.append(Overlay(cfg.overlay_seconds))
    return MultiOutput(outputs)
