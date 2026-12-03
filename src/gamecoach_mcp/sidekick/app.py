"""Sidekick entry point: capture -> trigger -> commentator -> outputs."""

from __future__ import annotations

import argparse
import asyncio
import logging
import time

from ..buffer import FrameBuffer
from ..capturer import Capturer
from ..frames import Frame
from ..providers import ProviderError, create_model
from .commentator import Commentator
from .config import SidekickConfig, load_config
from .hotkey import watch_hotkey
from .outputs import build_outputs
from .trigger import Trigger

log = logging.getLogger("gamecoach.sidekick")


class Sidekick:
    def __init__(self, cfg: SidekickConfig) -> None:
        self.cfg = cfg
        self.buffer = FrameBuffer(cfg.capture.buffer_seconds)
        self.trigger = Trigger(cfg.trigger)
        self.model = create_model(cfg.model.provider, cfg.model.model, cfg.model.effort)
        self.commentator = Commentator(self.model, cfg.persona, cfg.model)
        self.outputs = build_outputs(cfg.output)
        self._frames: asyncio.Queue[Frame] = asyncio.Queue(maxsize=8)
        self._in_flight: asyncio.Task | None = None
        self.stats = {"triggers": 0, "spoken": 0, "skipped": 0, "stale": 0, "errors": 0}

    def _on_frame(self, loop: asyncio.AbstractEventLoop, frame: Frame) -> None:
        def put() -> None:
            if self._frames.full():
                self._frames.get_nowait()  # keep only fresh frames if we fall behind
            self._frames.put_nowait(frame)

        loop.call_soon_threadsafe(put)

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        capturer = Capturer(self.cfg.capture, self.buffer, lambda f: self._on_frame(loop, f))
        capturer.start()
        hotkey = None
        if self.cfg.trigger.hotkey:
            hotkey = asyncio.create_task(
                watch_hotkey(self.cfg.trigger.hotkey, lambda: self.trigger.request("player asked"))
            )
        log.info("sidekick running with %s; %s", self.model.name, capturer.status)
        last_status = ""
        try:
            while True:
                frame = await self._frames.get()
                if capturer.status != last_status:
                    last_status = capturer.status
                    log.info("capture: %s", last_status)
                reason = self.trigger.observe(frame)
                if reason is None:
                    continue
                if (self._in_flight and not self._in_flight.done()) or self.outputs.busy():
                    log.debug("trigger %r ignored: still busy", reason)
                    continue
                self.stats["triggers"] += 1
                self._in_flight = asyncio.create_task(self._comment(reason, frame.t))
        finally:
            if hotkey:
                hotkey.cancel()
            capturer.stop()
            if self._in_flight:
                self._in_flight.cancel()
            self.outputs.close()
            log.info("stats: %s", self.stats)

    async def _comment(self, reason: str, t_trigger: float) -> None:
        frames = self.buffer.window(self.cfg.model.frame_window_seconds + 1.0)
        if not frames:
            return
        try:
            line = await self.commentator.comment(frames, reason)
        except ProviderError as e:
            self.stats["errors"] += 1
            log.warning("model error: %s", e)
            return
        latency = time.monotonic() - t_trigger
        if not line:
            self.stats["skipped"] += 1
            log.info("[%s] stayed quiet (%.1fs)", reason, latency)
            return
        if latency > self.cfg.model.stale_after_seconds and reason != "player asked":
            self.stats["stale"] += 1
            log.info("[%s] dropped stale line after %.1fs: %s", reason, latency, line)
            return
        log.info("[%s] %.1fs", reason, latency)
        self.outputs.say(line)
        now = time.monotonic()
        self.trigger.spoke(now)
        self.commentator.record_spoken(line, now)
        self.stats["spoken"] += 1


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="gamecoach-sidekick", description=__doc__)
    p.add_argument("-c", "--config", help="path to a sidekick TOML config")
    p.add_argument("-w", "--window", help="substring of the game window title")
    p.add_argument("--provider", help="anthropic | openai | gemini | fake")
    p.add_argument("--model", help="model id (default: the provider's default)")
    p.add_argument("--no-voice", action="store_true", help="don't speak lines")
    p.add_argument("--overlay", action="store_true", help="show lines on screen")
    p.add_argument("--dry-run", action="store_true", help="use the free offline fake model")
    p.add_argument("--list-windows", action="store_true", help="list capturable windows and exit")
    p.add_argument("--list-voices", action="store_true", help="list TTS voices and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    from ..env import load_dotenv

    load_dotenv()
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname).1s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.list_windows:
        from ..capture import list_windows

        for w in list_windows():
            print(f"{w.width}x{w.height}\t{w.title}")
        return
    if args.list_voices:
        from .speaker import list_voices

        print("\n".join(list_voices()))
        return

    cfg = load_config(args.config)
    if args.window:
        cfg.capture.window_title = args.window
    if args.provider:
        cfg.model.provider = args.provider
        if not args.model:
            cfg.model.model = None
    if args.model:
        cfg.model.model = args.model
    if args.dry_run:
        cfg.model.provider, cfg.model.model = "fake", None
    if args.no_voice:
        cfg.output.voice = False
    if args.overlay:
        cfg.output.overlay = True

    try:
        asyncio.run(Sidekick(cfg).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
