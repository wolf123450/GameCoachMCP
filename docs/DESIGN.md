# Design notes

Working document. Status: **draft**, first milestone is the live sidekick.

## Goals
- Let an AI see the game the user is playing, on demand and over time.
- Two modes: **coach** (evaluate performance, give feedback) and **sidekick** (live commentary).
- Build the sidekick first; the coach reuses the same capture and buffer pieces.

## Why the sidekick is not just the MCP server

MCP is request/response: the client (Claude Desktop, Claude Code) asks, the server answers. A server
can't start a turn on its own, so it can't decide "that was a great play, say something". The
sidekick therefore runs as its own process that decides *when* to talk and calls the Claude API
itself. The MCP server stays the way for a chat client to look at the game on demand.

```
                 ┌──────────────────────── gamecoach (one Python package) ────────────────────────┐
 game window ──► │ Capturer ──► FrameBuffer (ring, ~60 s) ──┬──► MCP server (on-demand tools)      │ ◄── Claude Desktop / Code
                 │                                          └──► Sidekick loop                     │
                 │                                                 Trigger ──► Commentator ──► Output │ ──► overlay / voice / log
                 └────────────────────────────────────────────────────────────────────────────────┘
                                                                        │
                                                                        ▼
                                                                Claude API (vision)
```

## Components

### Capturer
- Captures **one game window** (not the whole desktop) at a low steady rate, e.g. 2 fps.
- Start with `mss` on the window's rectangle; add Windows Graphics Capture later for games that
  render black under GDI-style capture (exclusive fullscreen, some DirectX titles).
- Downscales on capture (e.g. 768 px wide) so frames are cheap to keep and to send.

### FrameBuffer
- Thread-safe ring buffer of `(timestamp, jpeg_bytes, small_thumbnail)` covering ~60 s.
- Shared by the sidekick and the MCP server, so the MCP server can later offer
  "last N seconds as K frames".

### Trigger: deciding *when* to speak
The main cost and quality lever: talk too often and it's noise (and money), too rarely and it's dead.
Cheap local signals only, no model call:
- **Scene change**: difference between consecutive thumbnails passes a threshold (menus, deaths,
  loading screens, big fights).
- **Sustained action**: high frame-to-frame motion for several seconds.
- **Heartbeat**: if nothing has fired for N seconds (e.g. 45 s), take a look anyway.
- **Hotkey**: the player presses a key to ask "what just happened?" / "what should I do?".
- **Guard rails**: minimum gap between lines (e.g. 12 s) and an hourly budget cap.

### Commentator
- On a trigger, sends the last few frames (e.g. 3–4 spread over the last ~5 s) to Claude with:
  - a stable system prompt (persona, game, style, length limit), prompt-cached;
  - a short rolling memory: the last ~10 lines it said plus a running one-paragraph summary of
    the session, so it doesn't repeat itself and can call back to earlier moments.
- Asks for one short line, or an explicit "nothing worth saying" so it can stay quiet.
- Runs async so capture never stalls while waiting on the API.

### Model providers
The commentator talks to a small `VisionModel` interface (`comment(frames, context) -> line`), with
one adapter per provider:
- **Anthropic Claude**: default, `claude-opus-5-5` at low effort for speed.
- **OpenAI** and **Google Gemini**: adapters behind the same interface, chosen in config.
Prompts, memory and triggers live above the interface, so switching providers is one config line.
The MCP server side is already provider-neutral: any MCP-capable client can connect to it.

### Output
- **Voice (default)**: text-to-speech behind a `Speaker` interface, all offline and free. Kokoro
  (an 82M-parameter neural model via kokoro-onnx, on a couple of CPU threads) when the `[tts]`
  extra is installed, else Windows' built-in voices. Kokoro speaks sentence by sentence,
  synthesizing the next while one plays, so long answers start quickly. Never talk over itself: a
  new line waits for, or replaces, the one being spoken.
- **Overlay (optional)**: an always-on-top, click-through, see-through caption box over the game.
  Works with windowed/borderless games; exclusive fullscreen may hide it.
- Both can run at once, and every line also goes to a log.

### Indicator
The player must be able to tell when their screen is looked at: a shutter sound and toast per
screenshot, a bar that says so while watching. One UI thread (`tkhost.py`) owns a hidden Tk root; the caption
overlay, toast, bar and text pop-up are click-through windows on it. All but the caption overlay
use `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` so the model never sees them.

- **Modules**: `indicator.py` (what each pop-up shows and when), `placement.py` (where it goes and
  size arithmetic, no Tk), `layout.py` (the state file, no Tk),
  `gamelayouts.py` (which game's layout is in use, no Tk), `notices.py` (how the bar, toast
  and buttons look at a scale), `textfit.py` (size limits and cutting text to fit),
  `controlbar.py` (the bar: its state, button, and hiding with the game), `settingspanel.py` (the
  settings), `dragmode.py` (drag mode), `drag.py` (the move and resize gestures), `tkhost.py` (thread, windows,
  Win32 styles), `chatbox.py` (the text pop-up and history: states, buttons, timers),
  `chatpanel.py` (drawing and scrolling the history), `chatlog.py` (the messages, no Tk),
  `theme.py` (colours).
- **Bar** (`controlbar.py`; "badge" in the config, state file and code): up from the first use of
  the `Indicator`, not from server start, because idle servers of other sessions must show nothing.
  - *State* is derived each time it is drawn, never stored: note (3 s) before drawing before
    watching, waiting or idle. Whether something is captured is asked of the capturer
    (`Watch.waiting`), and any doubt counts as capturing, so it cannot say "not watching" while
    capturing. Red is used only while capturing.
  - *Width* is that of the longest text, measured on a label that is never shown, so the button does
    not shift. The button is a window of its own, so that the rest stays click-through. In drag mode
    it is click-through too, and a drag can start on it.
  - *Hiding*: twice a second `capture.WindowFinder` gives the known game's window. None (closed or
    minimized) hides the bar unless something is captured; otherwise the answer replaces the last
    captured rectangle, so an old one is never used for a game that is gone. A screenshot of a
    monitor while the game is gone shows the bar on that monitor. While hidden it still looks for
    another known game every 2 s. Pop-ups on its preset keep their distance, so they do not jump.
- **Settings** (`settingspanel.py`): one canvas, like the history. Its font does not follow the text
  size and it stays where it opened, so its buttons do not move under the pointer. It belongs to the
  history and goes with it. Clearing the drawing calls the server's annotator through a callback, so
  that its watcher stops too. Sound, notice and volume are `Prefs` in the state file, for all games.
- **Stacking** (`TkHost.restack`): one fixed order for all our windows (`STACK`), each placed
  directly under the one before. Whoever has a timer to get back in front of the game calls it, so
  overlapping windows do not take turns on top.
- **Text pop-up** (`show_text`): for a coach whose voice comes from another app, so it is separate
  from `say` and the `[output]` settings. Height is bounded by cutting the text until Tk's measured
  height fits; trial cuts are measured on a label that is never shown, so they do not flicker.
- **Chat history** (`show_chat`, or the pop-up's history button): at most 200 messages in memory,
  never on disk. The pop-up is hidden, compact (click-through text plus two small button windows) or
  history (one interactive window, under the same buttons). The panel is drawn on one canvas, so no
  widget can take the keyboard focus. Two more buttons start drag mode and open the settings; after
  drag mode started there the history opens again at the same reading position. Header
  and footer are drawn over the messages to clip them.
  Scroll position is remembered as the message at the top plus a distance into it, so new and
  dropped messages do not move what is being read. The panel uses the text pop-up's place; a dragged
  place is a fraction of the free room, so the larger box always covers the compact one. A failure
  while drawing hides every chat window, so none is left taking clicks.
- **Keys** (`popupkeys.py`): a thread polls `chat_key` and `clear_key`, and acts only if the
  foreground window is a known game. It starts with the indicator, not the server, because every
  open Claude session runs its own server and an unused one must not react.
- **Sizes**: independent of places. The badge and toast have a scale factor (fonts, padding and dot
  together; limited to what fits the captured area). The text pop-up and history have a maximum
  width and height as shares of the captured area; in drag mode the text window is that whole box,
  otherwise it shrinks to the words. Resizing keeps the top left corner, so the spot is saved along
  with the size; for the history that is a spot of its own, forgotten when the text pop-up moves.
  Sizes being pulled are held apart from the saved ones until the grip is let go. The history's
  reading position is a message plus a share of its height, so a new wrap width or text size does
  not move it. `set_text_size` changes the letters only.
- **Places**: each pop-up has a preset (position plus offset) or a dragged spot. A dragged spot is
  stored as a fraction of the free room (area minus pop-up size), so 0.5 stays centred whatever the
  text length or resolution, and it is always inside the area. The state file holds one entry per
  pop-up; bad entries fall back one by one, and the first one-position format still loads.
- **Layout per game** (`gamelayouts.py`): the state file holds a shared layout plus whole layouts by
  window title. A game copies the shared one at its first change, so later changes elsewhere do not
  move it. The executable name would survive title changes, but Path of Exile 1 and 2 share theirs.
  The game is the watched window's, else the captured one's, else the frontmost window among the
  known titles (checked before a pop-up is shown, so it is right after a restart too). The game in
  use counts as known even without a layout; otherwise an older game behind it would win. No
  switching in drag mode, so every drop is saved for one game.
- **Drag mode**: removes only `WS_EX_TRANSPARENT`; `WS_EX_NOACTIVATE` stays, so the game keeps the
  keyboard. Should a click still activate our window, the focus is handed back. The windows' own
  `interactive` flag decides the styles, so a later `show` cannot undo it mid-drag. When the badge
  is dropped, pop-ups that were stacked under it are saved where they are so they do not jump.

### Drawing on the game (`draw_on_screen`)
- **Coordinates**: the server records every image it returns from `screenshot`, `recent_frames`
  and `wait_for_moment`: size, screen rectangle in physical pixels (the process is per-monitor DPI
  aware) and window handle. Frames carry the rectangle they were grabbed from, so a window that
  moved between capture and reply is still mapped correctly. Shapes are stored in screen pixels
  relative to that rectangle; a moved window takes them along, a resized one rejects or removes
  them, because the game lays its UI out again.
- **Modules**: `shapes.py` is pure (validation, mapping, layout, change detection, the Pillow
  preview); `annotate.py` holds the state and the watcher thread; `drawbox.py` is the only Tk part.
  The window and the preview draw from the same layout.
- **Window**: click-through, non-activating, color-keyed (`-transparentcolor`), only as large as
  the shapes, excluded from capture, and restacked under our other windows. Tk does not smooth
  canvas shapes, which keeps color-key edges clean; labels get a solid background for the same
  reason.
- **Stale shapes**: 320x180 grayscale fingerprints, compared by correlation (ignores brightness)
  around each shape and over the whole view. Gone if the surroundings were replaced, or changed
  while the rest changed somewhat too, or the whole view is different. Two looks in a row are
  needed. The draw call itself first compares the model's image with the screen and refuses if
  they no longer match. The watcher reuses a fresh frame from the sidekick when it covers the same
  rectangle, and captures its own only otherwise. The thresholds are tuned on synthetic images,
  not yet on real games.

### Config
A TOML file: target window, persona, trigger thresholds, model, budget, output sinks. Later:
per-game profiles (HUD regions, game-specific vocabulary).

## First target: shooters / action games
Fast pace changes the defaults:
- Capture at ~4 fps; send 3–4 frames from the last ~2–3 s.
- Short lines (≤ ~15 words) so voice finishes before the moment passes.
- Minimum gap between lines ~8 s; scene-change trigger tuned for deaths, kills, round start/end.
- **Staleness cut-off**: if the reply arrives more than ~4 s after the trigger, drop it rather than
  comment on something long gone.
- Later: HUD profiles (kill feed, health, ammo regions) for sharper, cheaper triggers.

## Cost model (rough)
Image input ≈ width × height / 750 tokens, so a 768×432 frame ≈ 450 tokens. Four frames plus
prompt ≈ 2–2.5k input tokens per line. One line every ~20 s ≈ 180 calls/hour ≈ 450k input
tokens/hour. At current list prices that is roughly **$2/hour on Claude Opus 5.5** and roughly
**$0.05/hour on Claude Haiku 5.5**, before output tokens (small) and caching savings.

## Privacy
- Capture only the chosen game window, never the full desktop, in sidekick mode.
- Frames go only to the configured model provider (Claude by default; OpenAI or Gemini if chosen,
  with OpenAI storage turned off); nothing is written to disk unless a debug flag is set.

## Two brains: API key or Claude subscription
- **Standalone** (`gamecoach-sidekick`): the program calls a model API itself with the user's key.
  Fastest; works with Claude, OpenAI or Gemini.
- **MCP-driven** (Claude Code on a subscription): the MCP server runs capture, trigger and outputs
  in-process (`LiveSession`), and exposes `start_watching`, `wait_for_moment` (blocks until the
  trigger fires, returns frames), `say` and `stop_watching`, plus a `sidekick` prompt. The client's
  model is the brain and loops on those tools. Slower per line (a client turn takes a few seconds),
  so moments older than ~5 s are skipped and `say` drops lines more than ~15 s late.
- We do not drive the `claude` CLI or Agent SDK from our program with a subscription login:
  Anthropic doesn't allow third-party tools to use claude.ai subscription auth. Claude Code using
  our MCP server is the supported path.

## Decisions
- 2026-12-03: Build the live sidekick first.
- 2026-12-03: Voice output by default; on-screen overlay as an option.
- 2026-12-03: Model is configurable; Claude Opus 5.5 by default; OpenAI and Gemini supported via adapters.
- 2026-12-03: Tune first for shooters / action games.
- 2026-12-03: Support both API keys (standalone, `.env`) and a Claude subscription (Claude Code as
  the brain over MCP).

## Open questions
- Which shooter to test against first (and does it run windowed/borderless)?
- Persona: hype caster, dry wit, supportive teammate? Probably several presets.
- Should the sidekick also listen to game audio or the player's voice later?
