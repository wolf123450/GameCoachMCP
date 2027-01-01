"""Sidekick entry point: capture -> trigger -> commentator -> outputs."""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path

from ..buffer import FrameBuffer
from ..capture import WindowFinder, front_window
from ..capturer import Capturer
from ..frames import Frame
from ..providers import ProviderError, create_model
from .commentator import Commentator
from .config import SidekickConfig, load_config
from .highlights import SESSION_END, Highlight, HighlightReel, summary_guide, summary_path
from .hotkey import watch_hotkey
from .indicator import Indicator
from .outputs import build_outputs
from .trigger import PLAYER_ASKED, PLAYER_REASONS, PLAYER_SAID, Trigger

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
        self._said: str | None = None
        self.highlights = HighlightReel(cfg.summary)
        self.highlights.reset()
        self.stats = {
            "triggers": 0, "spoken": 0, "skipped": 0, "stale": 0, "errors": 0, "heard": 0,
        }

    def _on_heard(self, text: str) -> None:
        self.stats["heard"] += 1
        self._said = text
        self.trigger.request(PLAYER_SAID)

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
        indicator = Indicator(
            self.cfg.indicator, find_game=front_window, window_area=WindowFinder()
        )
        indicator.show_watching(
            lambda: capturer.area, lambda: capturer.title, lambda: capturer.waiting
        )
        tasks: list[asyncio.Task] = []
        if self.cfg.trigger.hotkey:
            tasks.append(asyncio.create_task(
                watch_hotkey(self.cfg.trigger.hotkey, lambda: self.trigger.request(PLAYER_ASKED))
            ))
        voice = None
        if self.cfg.voice_input.enabled:
            from .voice_input import VoiceInput

            voice = VoiceInput(
                self.cfg.voice_input,
                self._on_heard,
                on_start=self.outputs.interrupt,
                on_tap=lambda: self.trigger.request(PLAYER_ASKED),
            )
            tasks.append(asyncio.create_task(voice.run()))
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
                in_flight = self._in_flight is not None and not self._in_flight.done()
                if reason in PLAYER_REASONS:
                    if in_flight and reason == PLAYER_SAID:
                        self._in_flight.cancel()  # a fresh question beats a pending comment
                    elif in_flight:
                        log.debug("hotkey ignored: an answer is already on its way")
                        continue
                elif in_flight or self.outputs.busy():
                    log.debug("trigger %r ignored: still busy", reason)
                    continue
                said = None
                if reason == PLAYER_SAID:
                    said, self._said = self._said, None
                self.stats["triggers"] += 1
                self._in_flight = asyncio.create_task(self._comment(reason, frame.t, said))
        finally:
            for task in tasks:
                task.cancel()
            capturer.stop()
            indicator.close()
            last = self.buffer.latest()
            if last is not None:
                self.highlights.add(Highlight(last.t, last.jpeg, SESSION_END))
            if self._in_flight:
                self._in_flight.cancel()
            self.outputs.close()
            log.info("stats: %s", self.stats)

    async def _comment(self, reason: str, t_trigger: float, said: str | None = None) -> None:
        frames = self.buffer.window(self.cfg.model.frame_window_seconds + 1.0)
        if not frames:
            return
        highlight = self.highlights.add(Highlight(frames[-1].t, frames[-1].jpeg, reason, said=said))
        try:
            line = await self.commentator.comment(
                frames, reason, said, self.cfg.voice_input.answer_max_words
            )
        except ProviderError as e:
            self.stats["errors"] += 1
            log.warning("model error: %s", e)
            return
        latency = time.monotonic() - t_trigger
        if not line:
            self.stats["skipped"] += 1
            log.info("[%s] stayed quiet (%.1fs)", reason, latency)
            return
        if latency > self.cfg.model.stale_after_seconds and reason not in PLAYER_REASONS:
            self.stats["stale"] += 1
            log.info("[%s] dropped stale line after %.1fs: %s", reason, latency, line)
            return
        log.info("[%s] %.1fs", reason, latency)
        self.outputs.say(line)
        highlight.line = line
        now = time.monotonic()
        self.trigger.spoke(now)
        self.commentator.record_spoken(line, now)
        self.stats["spoken"] += 1

    async def write_summary(self) -> Path | None:
        """Ask the model for an after-game recap from the kept highlights; save it as markdown.

        Returns the file written, or None if there was nothing to summarize or the model
        failed."""
        chosen = self.highlights.select(self.cfg.summary.max_frames)
        if not chosen:
            return None
        labels = "\n".join(f"{i + 1}. {self.highlights.label(h)}" for i, h in enumerate(chosen))
        text = f"{summary_guide(self.cfg.persona)}\n\nThe frames, in order:\n{labels}"
        system = (
            f"You are {self.cfg.persona.name}, the player's gaming sidekick and coach, writing "
            "a recap after the session."
        )
        log.info("writing the after-game summary from %d highlights...", len(chosen))
        try:
            recap = await self.model.complete(
                system, [h.jpeg for h in chosen], text, max(self.cfg.model.max_output_tokens, 2000)
            )
        except ProviderError as e:
            log.warning("summary failed: %s", e)
            return None
        recap = (recap or "").strip()
        if not recap:
            return None
        path = summary_path(self.cfg.summary, self.cfg.persona, self.highlights.started_wall)
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.highlights.started_wall))
        game = self.cfg.persona.game or "Game"
        with path.open("a", encoding="utf-8") as f:
            f.write(f"# {game} recap, {stamp}\n\n{recap}\n\n")
        print(f"\n{recap}\n")
        log.info("summary saved to %s", path)
        return path


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="gamecoach-sidekick", description=__doc__)
    p.add_argument("-c", "--config", help="path to a sidekick TOML config")
    p.add_argument("-w", "--window", help="substring of the game window title")
    p.add_argument("--provider", help="anthropic | openai | gemini | fake")
    p.add_argument("--model", help="model id (default: the provider's default)")
    p.add_argument("--no-voice", action="store_true", help="don't speak lines")
    p.add_argument("--overlay", action="store_true", help="show lines on screen")
    p.add_argument(
        "--listen", action="store_true", help="push-to-talk voice input (hold F10 by default)"
    )
    p.add_argument("--dry-run", action="store_true", help="use the free offline fake model")
    p.add_argument("--list-windows", action="store_true", help="list capturable windows and exit")
    p.add_argument("--list-voices", action="store_true", help="list TTS voices and exit")
    p.add_argument(
        "--no-summary", action="store_true", help="don't write an after-game recap on exit"
    )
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
    cfg = load_config(args.config)
    if args.list_voices:
        from .outputs import kokoro_settings
        from .speaker import list_voices

        for backend, names in list_voices(kokoro_settings(cfg.output)).items():
            print(f"[{backend}]")
            if names:
                print("\n".join(f"  {n}" for n in names))
            elif backend == "kokoro":
                print('  (not downloaded yet: pip install -e ".[tts]", then run once)')
        return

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
    if args.listen:
        cfg.voice_input.enabled = True
    if args.no_summary:
        cfg.summary.on_exit = False

    sidekick = Sidekick(cfg)
    try:
        asyncio.run(sidekick.run())
    except KeyboardInterrupt:
        pass
    if cfg.summary.on_exit:
        try:
            asyncio.run(sidekick.write_summary())
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
