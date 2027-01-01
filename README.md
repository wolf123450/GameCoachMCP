# GameCoach MCP

An [MCP](https://modelcontextprotocol.io) server that watches your screen while you play, so an AI
assistant can see what's happening and either **coach** you (evaluate decisions, spot mistakes,
suggest improvements) or ride along as a **sidekick** with live commentary.

> Status: early. The MCP server takes on-demand screenshots of a monitor or a game window, and the
> **live sidekick** watches your game and talks to you. See [docs/DESIGN.md](docs/DESIGN.md).

## Quick start

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

### Connect it to Claude Code

```powershell
claude mcp add gamecoach -- C:\path\to\GameCoachMCP\.venv\Scripts\gamecoach-mcp.exe
```

### Connect it to Claude Desktop

Add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "gamecoach": {
      "command": "C:\path\to\GameCoachMCP\.venv\Scripts\gamecoach-mcp.exe"
    }
  }
}
```

## Live sidekick

The sidekick watches your game window, decides when something worth reacting to happened (scene
changes, sustained action, a periodic check-in, or you pressing **F9**), looks at a few recent
frames, and speaks a short line out loud. There are two ways to run its "brain":

| | With your Claude subscription | With an API key |
| --- | --- | --- |
| Brain | Claude Code (CLI or the desktop app's Code tab) | The standalone `gamecoach-sidekick` program |
| Cost | Included in your plan's usage limits | Pay per use, roughly $2/hour on Claude Opus 5.5 |
| Models | Whatever Claude Code is set to (`/model`) | Claude (default), OpenAI or Gemini |
| Latency | A few seconds per line | Fastest |

Either way: run the game in **borderless or windowed** mode. Exclusive fullscreen can make
captures come out black and hide the on-screen captions.

### Option A: Claude Code on your subscription

The MCP server does the capturing, the speak-when logic and the voice; Claude Code looks at the
frames and decides what to say, looping on the `wait_for_moment` and `say` tools.

1. Register the server with Claude Code. Either open a Claude Code session in this project folder
   (it picks up [.mcp.json](.mcp.json); approve the `gamecoach` server when asked), or register
   it for every folder with the `claude` CLI:
   ```powershell
   claude mcp add gamecoach --scope user -- C:\path\to\GameCoachMCP\.venv\Scripts\gamecoach-mcp.exe
   ```
2. Start a Claude Code session and run the `sidekick` prompt with the window title and game:
   ```
   /mcp__gamecoach__sidekick "Counter-Strike" "Counter-Strike 2"
   ```
3. Play. Press **F9** to ask for a comment, or hold **F10** and talk to it (see
   [Talking to the sidekick](#talking-to-the-sidekick)). Tell Claude "stop" when you're done.

Tips: a faster model (`/model`) gives snappier lines. Long sessions use your plan's usage
limits like any other Claude Code work. Claude Desktop's chat can also connect to the server (see
Quick start), but long tool loops suit Claude Code better.

### Option B: the standalone program with an API key

```powershell
copy .env.example .env    # then put your key in .env (never committed)
gamecoach-sidekick --list-windows
gamecoach-sidekick --dry-run --no-voice --window "Counter-Strike"   # free offline test
gamecoach-sidekick --window "Counter-Strike"
```

- **Keys:** `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `GEMINI_API_KEY`, from the environment or a
  `.env` file in the project folder. Choose the provider with `--provider anthropic|openai|gemini`.
- **Output:** voice by default (`--list-voices`), plus on-screen captions with `--overlay`.

### Knowing when it is looking

You can always tell when the coach sees your screen:

- **Screenshot:** each time the `screenshot` tool captures, you hear a quiet shutter click and see
  "GameCoach took a screenshot" for about a second. This happens after the capture.
- **Watching:** from `start_watching` until `stop_watching`, the GameCoach bar says "GameCoach is
  watching", with a red border and a pulsing red dot. See [The GameCoach bar](#the-gamecoach-bar).

Both start at the top centre of the captured monitor or game window. Say "move it to the top left"
(or any of top/bottom with left/center/right), or "a bit lower" to clear your game's icons
(`offset_percent`), and the coach calls `set_indicator_position`; the choice applies at once and is
remembered in `.indicator_state.json`. Ask it to go back to the default, or delete that file, to use
the places from `sidekick.toml` again.

The notices are click-through, never take focus and are hidden from screen captures (Windows 10
version 2004 or later; this also hides them from recording and streaming software). The text pop-up
and drag mode below behave the same way, except that the small buttons, the open chat history and
settings, and drag mode accept the mouse. Like the
captions, they are usually invisible over exclusive-fullscreen games, though the sound still plays.
Turn each one off, or change the volume, in the [settings panel](#settings-panel) (sound and notice)
or under `[indicator]` in `sidekick.toml`. These settings are
separate from `[output]`. Windows only; on other systems nothing is shown.

### The GameCoach bar

The bar appears the first time the coach does something in a session, and stays until the server
closes. Its text says what is happening:

| Text | Meaning |
| --- | --- |
| GameCoach is not watching | Nothing is being captured. |
| GameCoach is watching | Live watching. Only now are the border and dot red. |
| GameCoach waits for the game | Watching was started, but the game's window is not open. |
| GameCoach took a screenshot | Shown for 3 seconds. |
| GameCoach checked the screen | It compared the screen with its last image before drawing. |
| GameCoach drew on the screen | A drawing is up (the dot is still red if it is also watching). |

The button at its left end opens the chat history, and closes it again. Only that button takes
clicks. If the text pop-up is turned off, it opens the settings instead.

The bar hides while the game's window is closed or minimized, and comes back with it. It stays
visible whenever something is being captured. Move and resize it in drag mode like the other
pop-ups, or turn it off with `badge = false`.

Each open Claude session runs its own server. If you use the coach in two sessions, each has its
own bar, which only speaks for its own session.

### Text pop-up

When another voice app speaks for the coach, the coach can put the same words on screen with
`show_text`. The pop-up sits at the bottom centre, above the usual game HUD. It wraps long text
(cutting very long text with an ellipsis), takes at most about half the width and a third of the
height (unless you resize it), and grows with the captured resolution. New text replaces the old. Click the **X** in
its corner to remove it, or the button beside it to open the chat history; only these two buttons
take clicks, the rest is click-through. Otherwise it stays for 30 seconds plus one second per 10
characters, at most 3 minutes. It works whether or not the coach
is watching and does not depend on `[output]`. `say` is unchanged. Change its text size or place, or
turn it off, with the `text*` settings under `[indicator]`, or just ask ("make the text bigger",
which calls `set_text_size` and also applies to the chat history).

### Chat history

The history button on the text pop-up (or "show me the chat", which calls `show_chat`) opens a
panel with this run's conversation: your lines on the right, the coach's on the left, each with its
time, newest at the bottom. Your lines appear when the coach passes them along with its reply
(`show_text`'s `player_said`). The panel is as wide as the text pop-up usually may be and at most
60% of the captured height, opens from the pop-up's saved place and stays on screen. To resize it,
drag the grip in its bottom right corner (no drag mode needed); it then keeps that width, height and
spot, until you move the text pop-up, which takes it along at the new size. It does not time out. The
same button goes back to the small pop-up, and the **X** closes it; the button on the GameCoach bar
or "show me the chat" brings it back. Two more buttons are only on the open history: one starts
[drag mode](#moving-and-resizing-the-pop-ups-with-the-mouse) (the history comes back when you are
done), and the gear opens the settings.

The bar on the right shows where you are; drag it, or scroll with the mouse wheel or the up and
down buttons at the bottom. The wheel reaches the panel
only if Windows' "Scroll inactive windows when I hover over them" setting is on and the game does
not keep the wheel for itself; the buttons always work. When a message arrives while you are reading
older ones, the panel stays put and shows **New message**; click it to jump down. While it is open
the panel takes the mouse (so clicks on it do not reach the game), but never the keyboard. As with
drag mode, your game must show a mouse cursor for you to click. Starting drag mode closes the panel.

### Settings panel

The gear on the chat history opens a small panel beside it; the gear or the panel's **X** closes it.

- **Text size**, for the game in use.
- **Shutter sound**, its **volume** and the **screenshot notice**, for all games.
- **Clear the drawing**, **Move and resize the pop-ups**, and **Default places** for the game in use
  (places and sizes; it asks for a second click, because your own are lost).

Changes apply at once. They are remembered in `.indicator_state.json` and win over `sidekick.toml`.
If the file cannot be written, the panel says so and the change lasts until the server restarts.

### Keys for the pop-ups

While the game is in front, **F7** opens the chat history and closes it again, and **F8** clears
what the coach drew on the screen, without asking the coach. Change them with `chat_key` and
`clear_key` under `[indicator]` (`""` turns one off; reconnect the server afterwards). The game
receives the keys too, so pick ones it does not use. They start working once the coach has taken a
screenshot, watched or shown something in this session.

### Moving and resizing the pop-ups with the mouse

Say "let me move the pop-ups", or click the move button on the chat history. The GameCoach bar, screenshot notice and text pop-up appear with yellow
borders, sample content and a grip in the bottom right corner. Drag each where you want it, or pull
its grip to resize it, with the top left corner staying put: the bar and screenshot notice scale as
a whole (0.6 to 2.5 times), and the text pop-up's grip sets the largest width and height it may take
(the words wrap to the width and are cut at the height; the letters stay the same size, and short
texts still get a smaller box). A pop-up stops growing at the screen edge, so move it away first if
it is already there. Then click **Done moving pop-ups** (or say
you are done, or leave them for 2 minutes). Each place and size is saved as soon as you let go, as a
share of the captured screen or window (or a scale factor), so it survives a change of resolution or
window size. The windows
do not take keyboard focus from the game. Your game must show a mouse cursor for this, so you may
need to open its menu first. A preset ("top left") replaces a dragged place and keeps the size, and
"default" restores the configured place and the usual size. To give the text pop-up a preset, name it ("put the text top left").

### A layout for each game

The coach remembers the places, sizes and text size separately for each game, and switches when it
sees another game. There is nothing to set up: move or resize something while a game is in use, and
that game gets its own layout. A game without one uses the shared layout, which is also the one you
change when no game has been seen yet.

- A game is recognised by its **window title**: from the window the coach captures or watches, or
  else whichever game it already knows is in front. A game whose title changes (for example with its
  version number) counts as a new game each time.
- The coach does not switch while you are moving pop-ups; what you move is saved for the game you
  started with.
- Ask "which games have a layout?", "forget the layout for Halo" or "use this layout for new games"
  (`popup_layouts`). "Default" in a game means the places in `sidekick.toml`, for that game only.

The titles are stored only in `.indicator_state.json` on your computer, and only for games in which
you changed something.

### A better voice (Kokoro)

Out of the box the sidekick speaks with a Windows voice. For a much more natural one, install
[Kokoro](https://github.com/thewh1teagle/kokoro-onnx), a small neural TTS model that runs on your
own CPU:

```powershell
pip install -e ".[tts]"
```

It's picked up automatically (`[output] tts = "auto"`). The first run downloads the model to
`models/kokoro` (about 340 MB; set `kokoro_model = "kokoro-v1.0.int8.onnx"` for a 115 MB
download). Choose a voice with `voice_name`, e.g. `bm_fable` (default), `af_heart` or
`bf_emma`; `gamecoach-sidekick --list-voices` lists them all. If Kokoro can't start, the
sidekick falls back to the Windows voice; `tts = "system"` always uses it.

### Talking to the sidekick

Hold **F10**, say something ("should I push or hold?", "what killed me?"), and let go. A quick
tap of the same key asks for a comment right away, like F9. Pressing it also cuts off whatever
the sidekick is saying, so it doesn't talk over you (and the mic doesn't hear it). Your words
are transcribed on your own PC with [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
and sent to the sidekick along with what's on screen, and it answers out loud. Audio is only
kept in memory while the key is held, and nothing is recorded otherwise.

```powershell
pip install -e ".[voice]"
```

Then turn it on in `sidekick.toml` (`[voice_input] enabled = true`), or pass `--listen` to
`gamecoach-sidekick`. The first run downloads the speech model (about 150 MB for `base.en`).
While voice input is on, the mic stays open so a fraction of a second from before you press
the key can be kept, and Windows will show the microphone-in-use icon.

### After-game summary

At the end of a match you get a recap: the result, the final scoreboard numbers, a timeline of
key moments (multi-kills, deaths, ultimates, rounds won and lost), lessons learned, and two or
three concrete things to work on next time.

The frame buffer only remembers the last minute, so the sidekick keeps highlight frames as it
goes: one per moment it looked at (with the line it said, or what you asked), any frame Claude
marks as a scoreboard, victory or defeat screen or big play, and the last frame when it stops.
They stay in memory only, capped at 60 frames / 12 MB (`[summary]` in `sidekick.toml`); the
least interesting, oldest ones go first.

- **Claude Code (Option A):** when it sees the victory or defeat screen, when you ask for a
  recap ("how did that game go?"), or after `stop_watching`, Claude calls `game_summary`, writes
  the recap in the chat, saves it to `summaries/<date>-<time>-<game>.md` (gitignored), and says
  a one-line headline out loud. Each recap covers the highlights since the previous one, so a
  multi-match session gets one recap per match.
- **Standalone program (Option B):** when you quit with Ctrl+C it asks the model for the same
  recap, prints it, and saves it to `summaries/`. Turn this off with `--no-summary` or
  `[summary] on_exit = false`.

### Settings

Copy [sidekick.example.toml](sidekick.example.toml) to `sidekick.toml` to change the persona,
game, thresholds, voice and more. The standalone program reads it with `--config sidekick.toml`;
the MCP server reads `sidekick.toml` from the project folder automatically, or the file named by
the `GAMECOACH_CONFIG` environment variable.

### Drawing on the screen

Ask "where exactly?" and the coach can circle it. `draw_on_screen` takes a list of shapes in the
pixels of the last image the coach received (from `screenshot`, `wait_for_moment` or
`recent_frames`), and draws them at the matching place on your screen:

```json
[{"type": "circle", "x": 840, "y": 410, "radius": 22, "label": "take this"},
 {"type": "path", "points": [[640, 500], [760, 470], [820, 420]], "arrow": true, "color": "cyan"}]
```

Shapes are `box`, `circle`, `ellipse`, `arrow` and `path`, in yellow (default), cyan, magenta,
green, red, orange or white, each with a dark edge. The tool also returns the coach's image with
the shapes on it, so it can check its aim.

The drawing is click-through, never takes focus, is hidden from screen captures and stays under
the other pop-ups. It goes away after 20 seconds (3 to 180), when you ask, when watching stops, or
when what is under it changes (you scroll or close the screen, or the window is resized,
minimized or closed). It follows a window that moves. Notes:

- The change check compares small copies of the screen about twice a second. It takes about a
  second, and it misses very small scrolls. It works best on still screens such as menus, maps and
  skill trees. The coach can turn it off for a moving scene (`keep_on_view_change`).
- Switching to another window removes the drawing only if that window covers the marked area
  (and not with `keep_on_view_change`).
- Like the pop-ups, it needs Windows and a borderless or windowed game. Turn it off with
  `drawing = false` under `[indicator]`.

## MCP tools

| Tool | What it does |
| --- | --- |
| `list_monitors` | Lists the displays available to capture. |
| `list_windows` | Lists windows that can be captured. |
| `screenshot` | Captures a monitor, or a window with `window_title`, returned as a JPEG image. |
| `start_watching` | Starts the live sidekick on a window (or the whole screen). |
| `wait_for_moment` | Waits for something worth reacting to and returns a few frames. |
| `say` | Speaks a line to the player (voice and/or caption). |
| `recent_frames` | Frames from the last few seconds, while watching. |
| `keep_highlight` | Keeps a frame of the last moment, with a note, for the after-game summary. |
| `game_summary` | Returns the session's highlight frames, labelled, for writing the recap. |
| `stop_watching` | Stops the sidekick and reports stats. Highlights stay for `game_summary`. |
| `set_text_size` | Makes the text of the pop-up and chat history bigger or smaller, or a given size. |
| `set_indicator_position` | Moves the GameCoach bar and screenshot notice, or with `popup` the text pop-up or all. |
| `show_text` | Shows text in an on-screen pop-up for a while and adds it (with `player_said`) to the chat history; empty text hides it. |
| `show_chat` | Opens the chat history on screen, or with `show=false` closes it. |
| `move_popups` | Starts drag mode, so the player can move and resize the pop-ups with the mouse. |
| `finish_moving_popups` | Ends drag mode and keeps the places and sizes. |
| `popup_layouts` | Lists the games with their own pop-up layout, forgets one, or uses the current one for new games. |
| `draw_on_screen` | Draws boxes, circles, arrows and paths with short labels over the game, to point at things. See [Drawing on the screen](#drawing-on-the-screen). |
| `clear_drawing` | Removes the drawing. |

Prompt: `sidekick(window_title, game)` turns the connected model into the live sidekick.

## Development

```powershell
pytest
ruff check .
```

## Privacy

This project captures your screen. MCP captures go only to the MCP client you connect; sidekick
frames go only to the model provider you configure. No captured image is written to disk. While a
drawing is on screen, the server also looks at that area about twice a second to see whether it
changed; those images stay in memory and are sent nowhere. The
server writes after-game recaps (text only) in `summaries/`, and the pop-up places and settings you chose
in `.indicator_state.json`. While a game is in use, it asks Windows about twice a second where that
game's window is, to place or hide the GameCoach bar. The chat
history (the text passed to `show_text`, both the coach's and yours) is kept in memory only, at most
200 messages, is never written to disk, and is gone when the server stops.

By default you are told when your screen is captured: a sound and notice for each screenshot, and
a red bar while watching (see [Knowing when it is looking](#knowing-when-it-is-looking)). If you turn
those off under `[indicator]`, captures happen silently.

## License

MIT
