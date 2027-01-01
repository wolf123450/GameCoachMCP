"""MCP server entry point."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import threading
import time
from pathlib import Path

from mcp.server.mcpserver import Image, MCPServer
from PIL import Image as PILImage

from . import capture
from .env import REPO_ROOT
from .frames import Frame
from .sidekick import shapes as drawing_shapes
from .sidekick.annotate import Annotator, Shot, image_size
from .sidekick.config import IndicatorConfig, SidekickConfig, load_config

log = logging.getLogger("gamecoach.server")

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


_indicator = None  # Indicator, created on first use
_popup_keys = None  # PopupKeys, started with the indicator
_indicator_lock = threading.Lock()


def _cues():
    global _indicator, _popup_keys
    with _indicator_lock:
        if _indicator is None:
            from .sidekick.indicator import Indicator

            try:
                cfg = _config().indicator
            except Exception:  # start_watching reports it; a screenshot still works
                log.warning("bad config; using the default indicator settings", exc_info=True)
                cfg = IndicatorConfig()
            _indicator = Indicator(
                cfg,
                find_game=capture.front_window,
                window_area=capture.WindowFinder(),
                clear_drawing=_clear_drawing,
            )
            _popup_keys = _start_keys(_indicator)
        return _indicator


def _start_keys(cues):
    """Let the player open the chat and clear the drawing with a key. Started on first use, so
    that idle servers of other Claude sessions do not react to it."""
    from .sidekick.popupkeys import PopupKeys, game_in_front

    if not cues.supported:
        return None
    actions = {}
    if cues.cfg.text:
        actions[cues.cfg.chat_key] = cues.toggle_chat
    if cues.cfg.drawing:
        actions[cues.cfg.clear_key] = _clear_drawing
    keys = PopupKeys(
        actions, lambda: game_in_front(capture.foreground_title(), cues.known_games)
    )
    keys.start()
    return keys


_annotator = None  # Annotator, created on first use
_annotator_lock = threading.Lock()


def _annotate() -> Annotator:
    global _annotator
    with _annotator_lock:
        if _annotator is None:
            _annotator = Annotator(_cues, _fingerprint, _window_rect)
        return _annotator


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    win = capture.window_info(hwnd)
    return None if win is None else (win.left, win.top, win.width, win.height)


def _fingerprint(area: tuple[int, int, int, int]) -> PILImage.Image:
    """What that part of the screen looks like now: from the watcher's newest frame if it is
    fresh and of the same rectangle, else from a small capture of its own."""
    frame = _session.buffer.latest() if _session is not None and _session.running else None
    if frame is None or frame.area != area or time.monotonic() - frame.t > 0.4:
        region = dict(zip(("left", "top", "width", "height"), area, strict=True))
        frame = capture.make_frame(region, max_width=640, quality=70)
        _cue("screen_checked")
    with PILImage.open(io.BytesIO(frame.jpeg)) as image:
        return drawing_shapes.fingerprint(image)


def _remember(jpeg: bytes, area: dict | None, hwnd: int = 0) -> None:
    """Note what the image about to be returned shows, for draw_on_screen."""
    try:
        width, height = image_size(jpeg)
        rect = tuple(int(area[k]) for k in ("left", "top", "width", "height"))
        _annotate().seen(Shot(jpeg, width, height, rect, hwnd))
    except Exception:
        log.warning("could not note what the image shows; drawing on it will not work",
                    exc_info=True)


def _remember_frame(frames: list[Frame]) -> None:
    if frames and frames[-1].area is not None:
        area = dict(zip(("left", "top", "width", "height"), frames[-1].area, strict=True))
        _remember(frames[-1].jpeg, area, frames[-1].hwnd)


def _for_game(cues) -> str:
    """Which game a change was remembered for, as the end of a tool's answer."""
    return f" This is remembered for {cues.game}." if cues.game else ""


def _cue(method: str, *args) -> None:
    """Call an Indicator method. Telling the player must never break the tool itself."""
    try:
        getattr(_cues(), method)(*args)
    except Exception:
        log.warning("indicator %s failed", method, exc_info=True)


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
        data, win = capture.grab_window_with_info(window_title, max_width=max_width)
        area, title, hwnd = win.region, win.title, win.hwnd
        shown = area
    else:
        data, area = capture.grab_with_area(monitor=monitor, max_width=max_width)
        title, hwnd = None, 0
        shown = area or capture.list_monitors()[monitor]  # None: all monitors together
    _remember(data, shown, hwnd)
    _cue("screenshot_taken", area, title)  # after the capture; returns without waiting
    return Image(data=data, format="jpeg")


@mcp.tool()
def set_indicator_position(
    position: str = "", offset_percent: float | None = None, popup: str = ""
) -> str:
    """Move an on-screen pop-up to a preset place, when the player names one ("top left", "a bit
    lower"). To let them drag pop-ups with the mouse instead, use move_popups.

    position: top-left, top-center, top-right, bottom-left, bottom-center, bottom-right, or
    "default" to go back to the configured place and size; leave it empty to keep the current one.
    A preset keeps the size the player gave the pop-up.
    offset_percent (0 to 40) moves it away from the top or bottom edge by that share of the
    screen height, for example to clear a row of game icons.
    popup: empty or "indicator" for the GameCoach bar and screenshot notice,
    "text" for the text pop-up of show_text, or "all". Applies at once and is remembered."""
    cues = _cues()
    try:
        reset = position.strip().lower() == "default"
        saved = cues.set_position(None if reset else position, offset_percent, popup)
        msg = f"{cues.describe(popup)}."
    except ValueError as e:
        return f"Not moved: {e}."
    if not saved:
        msg += " It could not be saved, so it only lasts until the server restarts."
    else:
        msg += _for_game(cues)
    which = popup.strip().lower() or "indicator"
    if which == "indicator" and not cues.enabled("badge") and not cues.enabled("toast"):
        msg += " The bar and the screenshot notice are both turned off."
    if which == "text" and not cues.cfg.text:
        msg += " The text pop-up is turned off in sidekick.toml."
    return msg


@mcp.tool()
async def draw_on_screen(
    shapes: list[dict],
    seconds: float = 20,
    add: bool = False,
    keep_on_view_change: bool = False,
    preview: bool = True,
) -> list:
    """Draw boxes, circles, paths and arrows on top of the game to show the player exactly what
    you mean, for example one node in a large skill tree, an item in a full inventory or a route
    on a map. The drawing is click-through, and your own captures do not include it.

    Coordinates are pixels of the image you most recently received from screenshot,
    wait_for_moment or recent_frames (x to the right, y down, from its top left corner). Take a
    screenshot first if you have none or the view may have changed. For small targets use a
    screenshot with max_width 2560 or more.

    shapes: a list of objects, each with "type" and:
      box     "x1", "y1", "x2", "y2" (opposite corners)
      circle  "x", "y" (centre), "radius"
      ellipse "x", "y" (centre), "radius_x", "radius_y"
      arrow   "from": [x, y], "to": [x, y] (the head is at "to")
      path    "points": [[x, y], ...] joined in order; "arrow": true adds a head at the end
    and optionally "label" (a few words, at most 60 characters) and "color": yellow (default),
    cyan, magenta, green, red, orange or white.
    Example: [{"type": "circle", "x": 840, "y": 410, "radius": 22, "label": "take this"},
    {"type": "path", "points": [[640, 500], [760, 470], [820, 420]], "arrow": true}]

    seconds: how long it stays, 3 to 180. A new call replaces the drawing; add=true keeps what is
    up and adds to it. An empty list clears it. It is also removed when the view under it changes
    (the player scrolls or closes the screen); set keep_on_view_change=true for scenes that move
    all the time. It works best on a still screen.
    preview: also return your image with the shapes drawn on it. Check that each one is on its
    target, and call again with corrected coordinates if not."""
    try:
        return await asyncio.to_thread(_draw, shapes, seconds, add, keep_on_view_change, preview)
    except ValueError as e:
        return [f"Nothing drawn: {e}."]
    except Exception:
        log.warning("could not draw on the screen", exc_info=True)
        return ["Nothing drawn: drawing failed; see the server log."]


def _draw(specs: list, seconds: float, add: bool, keep: bool, preview: bool) -> list:
    annotator = _annotate()
    text, drawn = annotator.draw(specs, seconds, add, keep)
    if not (preview and drawn):
        return [text]
    try:
        image = drawing_shapes.render_preview(annotator.shot.jpeg, drawn)
    except Exception:
        log.warning("could not render the preview", exc_info=True)
        return [f"{text} The preview could not be made."]
    return [
        f"{text} Below is your last image with the drawing on it: check the aim.",
        Image(data=image, format="jpeg"),
    ]


@mcp.tool()
def clear_drawing() -> str:
    """Take your drawing (draw_on_screen) off the screen, when the player has found the thing or
    asks you to remove it."""
    return "Drawing cleared." if _clear_drawing() else "Nothing was drawn."


def _clear_drawing() -> bool:
    if _annotator is None:
        return False
    try:
        return _annotator.clear()
    except Exception:
        log.warning("could not clear the drawing", exc_info=True)
        return False


@mcp.tool()
def show_text(text: str, player_said: str = "") -> str:
    """Show your words to the player in a text pop-up on screen. Use it when another voice is
    speaking for you (for example in a voice call), with the same text you are about to say, or
    when the player asks to see something written. It does not speak: `say` does that. Pass in
    player_said what the player just said that you are replying to, so that the chat history reads
    as a conversation (once per thing they said; leave it out if they said nothing). New text
    replaces the old; empty text hides the pop-up (the history is kept). It stays up for a time
    that fits its length (34 s to 3 min) or until the player clicks its X; its other button opens
    the chat history, where it stays until closed. Works whether or not you are watching, and
    returns at once."""
    try:
        cues = _cues()
        seconds = cues.show_text(text, player_said)
    except Exception:
        log.warning("could not show the text", exc_info=True)
        return "Not shown: the pop-up failed; see the server log."
    if seconds is None:
        return _no_text_popup(cues)
    if not seconds:
        return "Text pop-up hidden."
    if cues.history_open:
        return "Added to the chat history, which is open on screen."
    return f"Showing it for {seconds:.0f} s."


@mcp.tool()
def show_chat(show: bool = True) -> str:
    """Open the chat history on screen: the player's and your messages from this server run. Use
    it when the player asks to see the chat, what was said before, or a text they closed or
    missed. It stays open until they close it (X), go back to the small pop-up (the other button),
    or you call this with show=False, which takes the chat and text off the screen."""
    try:
        cues = _cues()
        result = cues.show_chat(show)
    except Exception:
        log.warning("could not show the chat", exc_info=True)
        return "Not done: the chat failed; see the server log."
    if result is None:
        return _no_text_popup(cues)
    if not result:
        return "Not opened: drag mode is on. Call finish_moving_popups first."
    return "Chat history opened." if show else "Chat closed."


def _no_text_popup(cues) -> str:
    if not cues.cfg.text:
        return "Not shown: the text pop-up is turned off ([indicator] text in sidekick.toml)."
    return "Not shown: on-screen pop-ups only work on Windows."


@mcp.tool()
def set_text_size(size: float | str) -> str:
    """Change the text size of the text pop-up and chat history, when the player asks ("make the
    text bigger"). This is the size of the letters, not of the box: for that they use the grips in
    move_popups.

    size: "bigger" or "smaller" (one step), a number from 8 to 72 (points on a 1080p screen; it
    grows with the resolution; the usual is 20), or "default" for the size in sidekick.toml.
    Applies at once and is remembered."""
    try:
        cues = _cues()
        saved = cues.set_text_size(size)
        msg = f"Text size is now {cues.text_size:g}."
    except ValueError as e:
        return f"Not changed: {e}."
    except Exception:
        log.warning("could not change the text size", exc_info=True)
        return "Not changed: see the server log."
    if not saved:
        msg += " It could not be saved, so it only lasts until the server restarts."
    else:
        msg += _for_game(cues)
    if not cues.cfg.text:
        msg += " The text pop-up is turned off in sidekick.toml."
    return msg


@mcp.tool()
def move_popups() -> str:
    """Start drag mode, when the player wants to move or resize the pop-ups themselves ("let me
    move the pop-ups", "make the bar smaller"). The GameCoach bar, screenshot notice and text
    pop-up appear with sample content; the player drags each with the mouse, or pulls the grip in
    its bottom right corner to resize it (the text pop-up's grip sets its largest width and
    height). Places and sizes are saved as they are let go. It ends when they click Done, when you
    call finish_moving_popups, or after 2 minutes without a drag. The chat history has its own grip
    whenever it is open."""
    try:
        cues = _cues()
        kinds = cues.start_drag()
    except Exception:
        log.warning("could not start drag mode", exc_info=True)
        kinds = ()
    if not kinds:
        return (
            "Drag mode did not start: it needs Windows and at least one pop-up turned on under "
            "[indicator] in sidekick.toml."
        )
    off = [name for name in ("badge", "toast", "text") if name not in kinds]
    note = f" Turned off in the settings, so not shown: {', '.join(off)}." if off else ""
    return (
        "Drag mode is on. Tell the player to drag each pop-up where they want it, or pull its "
        "bottom right corner to resize it (their game must show a mouse cursor, so they may need "
        f"to open a menu), and then click Done.{note}{_for_game(cues)}"
    )


@mcp.tool()
def finish_moving_popups() -> str:
    """End drag mode and keep the pop-ups' places and sizes, when the player says they are done
    and has not clicked Done."""
    try:
        ended = _cues().finish_drag()
    except Exception:
        log.warning("could not end drag mode", exc_info=True)
        return "Drag mode could not be ended; see the server log."
    if not ended:
        return "Drag mode was not on (the player may have clicked Done already)."
    return "Drag mode ended; the pop-ups stay where they were put."


@mcp.tool()
def popup_layouts(forget: str = "", use_for_new_games: bool = False) -> str:
    """List the games that have their own pop-up layout (places, sizes, text size) and say which
    game's is in use. Layouts work by themselves: the game is recognised by its window title, and
    moving, resizing or set_text_size changes the layout of the game in use only. A game without
    one uses the shared layout until something is changed in it.

    forget: a game's window title as listed here; deletes its layout, so it uses the shared one.
    use_for_new_games: True makes the layout in use the shared one."""
    msg = []
    try:
        cues = _cues()
        saved = True
        if forget.strip():
            name, saved = cues.forget_game(forget)
            msg.append(f"{name} no longer has a layout of its own.")
        if use_for_new_games:
            saved = cues.layouts.share_current() and saved
            msg.append("Games without a layout of their own now use the current one.")
        if not saved:
            msg.append("It could not be saved, so it only lasts until the server restarts.")
        games = cues.layouts.games
        msg.append(f"Games with their own layout: {', '.join(games) or 'none yet'}.")
        if cues.game is None:
            msg.append("No game recognised yet, so the shared layout is in use.")
        elif cues.game in games:
            msg.append(f"In use now: {cues.game}.")
        else:
            msg.append(f"In use now: the shared layout, for {cues.game}.")
    except ValueError as e:
        return f"Nothing changed: {e}. Call this without arguments for the list."
    return " ".join(msg)


@mcp.tool()
async def start_watching(window_title: str | None = None) -> str:
    """Start the live sidekick: capture the game window (title substring; omit for the whole
    primary monitor) and watch for moments worth commenting on. Lines you pass to `say` are
    spoken aloud to the player. Then loop on wait_for_moment."""
    task = _spawn(_start(_live(), window_title))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        task.cancel()  # it cleans up by itself, still holding the lock
        raise


# Starting and stopping run one at a time, each in a task of its own that owns the lock. A tool
# call the client cancels therefore cannot leave a half-finished stop behind that makes the bar say
# "not watching" after the next start.
_watch_lock = asyncio.Lock()
_watch_tasks: set[asyncio.Task] = set()


def _spawn(coro) -> asyncio.Task:
    task = asyncio.ensure_future(coro)
    _watch_tasks.add(task)

    def done(t: asyncio.Task) -> None:
        _watch_tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.debug("start or stop failed", exc_info=t.exception())

    task.add_done_callback(done)
    return task


async def _start(session, window_title: str | None) -> str:
    async with _watch_lock:
        _cue(
            "show_watching", session.capture_area, session.capture_title, session.capture_waiting
        )
        try:
            status = await session.start(window_title)
        except BaseException:
            await _end_watching(session)
            raise
        if session.capturer is None or not session.capturer.running:
            await _end_watching(session)
            return f"Not watching: {status}"
        return f"Watching. Capture status: {status}"


async def _stop() -> dict | None:
    async with _watch_lock:
        if _session is None or not _session.running:
            return None
        return await _end_watching(_session)


async def _end_watching(session) -> dict:
    """Stop the session; the bar says so only once nothing is capturing any more."""
    try:
        return await session.stop()
    finally:
        if not session.running:
            _cue("hide_watching")
            _clear_drawing()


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
    _remember_frame(moment.frames)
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
    _remember_frame(frames)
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
    stats = await asyncio.shield(_spawn(_stop()))
    if stats is None:
        return "Not watching."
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
    try:
        mcp.run()
    finally:
        if _popup_keys is not None:
            _popup_keys.stop()
        if _indicator is not None:
            _indicator.close()


if __name__ == "__main__":
    main()
