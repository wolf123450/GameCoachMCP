"""MCP server entry point."""

from __future__ import annotations

import os
import time
from pathlib import Path

from mcp.server.mcpserver import Image, MCPServer

from . import capture
from .env import REPO_ROOT
from .sidekick.config import SidekickConfig, load_config

mcp = MCPServer("gamecoach")

_session = None  # LiveSession, created lazily so plain screenshot use stays lightweight


def _config() -> SidekickConfig:
    """GAMECOACH_CONFIG if set, else sidekick.toml in the working folder or the repo root."""
    env = os.environ.get("GAMECOACH_CONFIG")
    if env:
        candidates = [Path(env)]
    else:
        candidates = [Path.cwd() / "sidekick.toml", REPO_ROOT / "sidekick.toml"]
    for path in candidates:
        if path.is_file():
            return load_config(path)
    return SidekickConfig()


def _live():
    global _session
    if _session is None:
        from .sidekick.live import LiveSession

        _session = LiveSession(_config())
    return _session


@mcp.tool()
def list_monitors() -> list[dict]:
    """List the monitors available for capture (index 0 is all monitors combined)."""
    return capture.list_monitors()


@mcp.tool()
def list_windows() -> list[dict]:
    """List visible top-level windows (title and size) that can be captured by title."""
    return [
        {"title": w.title, "width": w.width, "height": w.height} for w in capture.list_windows()
    ]


@mcp.tool()
def screenshot(monitor: int = 1, max_width: int = 1280, window_title: str | None = None) -> Image:
    """Take a screenshot so you can see what the player sees.

    By default captures the given monitor. If window_title is given, captures the visible window
    whose title contains it (case-insensitive) instead; see list_windows for titles.
    """
    if window_title:
        data = capture.grab_window(window_title, max_width=max_width)
    else:
        data = capture.grab(monitor=monitor, max_width=max_width)
    return Image(data=data, format="jpeg")


@mcp.tool()
async def start_watching(window_title: str | None = None) -> str:
    """Start the live sidekick: capture the game window (title substring; omit for the whole
    primary monitor) and watch for moments worth commenting on. Lines you pass to `say` are
    spoken aloud to the player. Then loop on wait_for_moment."""
    return f"Watching. Capture status: {await _live().start(window_title)}"


@mcp.tool()
async def wait_for_moment(timeout_seconds: float | None = None) -> list:
    """Block until something worth reacting to happens in the game (or the player presses the
    hotkey), then return a few frames from just before it, oldest first. Returns a short text
    if nothing happened before the timeout; just call it again."""
    session = _live()
    moment = await session.wait_for_moment(timeout_seconds)
    if moment is None:
        return [f"Nothing happened yet ({session.status}). Call wait_for_moment again."]
    age = time.monotonic() - moment.t
    span = moment.frames[-1].t - moment.frames[0].t if len(moment.frames) > 1 else 0.0
    if moment.said:
        why = (
            f'The player said: "{moment.said}". Answer them now with say (up to '
            f"{session.cfg.voice_input.answer_max_words} words), using the frames for context. "
            "Don't skip."
        )
    elif moment.reason == "player asked":
        why = "The player pressed the hotkey: they want you to say something now. Don't skip."
    else:
        why = f"Trigger: {moment.reason}."
    header = (
        f"{why} {len(moment.frames)} frames over {span:.1f}s, oldest first; the last one is "
        f"from {age:.1f}s ago. Call say with one line, or nothing to skip, then wait again."
    )
    return [header, *(Image(data=f.jpeg, format="jpeg") for f in moment.frames)]


@mcp.tool()
def say(text: str) -> str:
    """Speak one short line to the player (voice and/or on-screen caption)."""
    try:
        return _live().say(text)
    except RuntimeError as e:
        return f"Not spoken: {e}."


@mcp.tool()
def recent_frames(seconds: float = 5.0, count: int = 4) -> list:
    """While watching, return `count` frames spread over the last `seconds`, oldest first.
    Useful for answering questions about what just happened."""
    session = _live()
    if not session.running:
        return ["Not watching; call start_watching first (or use screenshot)."]
    frames = session.recent(seconds, count)
    images = [Image(data=f.jpeg, format="jpeg") for f in frames]
    return [f"{len(frames)} frames, oldest first.", *images]


@mcp.tool()
def keep_highlight(note: str, frame: int = -1) -> str:
    """Keep a frame from the last wait_for_moment result for the after-game summary, with a
    short note of what it shows ("final scoreboard: 24 elims, 5 deaths", "Victory 2-0",
    "triple kill with ult"). `frame` indexes that result's frames; -1 (default) is the newest."""
    session = _live()
    return session.keep_highlight(note, frame)


@mcp.tool()
def game_summary(max_frames: int = 12, whole_session: bool = False) -> list:
    """After a match (or when the player asks for a recap): return the highlight frames kept
    since the last summary, oldest first, each labelled with its time, why it was kept and what
    was said, plus instructions for writing the recap. Works while watching and after
    stop_watching. whole_session=True covers every highlight still kept."""
    from .sidekick.highlights import summary_guide, summary_path

    session = _live()
    chosen = session.summary(max(1, max_frames), whole_session)
    if not chosen:
        msg = (
            "No new highlights since the last recap (pass whole_session=true to recap "
            "everything still kept), or nothing has been watched yet."
        )
        return [msg]
    cfg = session.cfg
    path = summary_path(cfg.summary, cfg.persona, session.highlights.started_wall)
    header = (
        f"{summary_guide(cfg.persona)}\n\n"
        f"Then save the recap as markdown at {path} (create the folder if needed; if the file "
        "exists, add this recap at the end), and call say with one short line: the headline "
        "and the top thing to work on.\n\n"
        f"{len(chosen)} highlight frames (of {len(session.highlights)} kept), oldest first:"
    )
    out: list = [header]
    for i, h in enumerate(chosen):
        out.append(f"{i + 1}. {session.highlights.label(h)}")
        out.append(Image(data=h.jpeg, format="jpeg"))
    return out


@mcp.tool()
async def stop_watching() -> str:
    """Stop the live sidekick and report session stats. The highlights stay available to
    game_summary."""
    if _session is None or not _session.running:
        return "Not watching."
    stats = await _session.stop()
    return (
        f"Stopped. Stats: {stats}. Call game_summary for the after-game recap "
        f"({stats['highlights']} highlights kept)."
    )


@mcp.prompt()
def sidekick(window_title: str = "", game: str = "") -> str:
    """Be my live game sidekick: watch my game and comment out loud as I play."""
    from .sidekick.live import sidekick_instructions

    cfg = _live().cfg
    if game:
        cfg.persona.game = game
    return sidekick_instructions(cfg, window_title)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
