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
- **Watching:** from `start_watching` until `stop_watching`, a small "GameCoach is watching" badge
  with a red dot stays on screen. The standalone program shows it while it runs.

Both start at the top centre of the captured monitor or game window. Say "move it to the top left"
(or any of top/bottom with left/center/right), or "a bit lower" to clear your game's icons
(`offset_percent`), and the coach calls `set_indicator_position`; the choice applies at once and is
remembered in `.indicator_state.json`. Ask it to go back to the default, or delete that file, to use
the places from `sidekick.toml` again.

The notices are click-through, never take focus and are hidden from screen captures (Windows 10
version 2004 or later; this also hides them from recording and streaming software). The text pop-up
and drag mode below behave the same way, except that the text's X button and drag mode accept the
mouse. Like the
captions, they are usually invisible over exclusive-fullscreen games, though the sound still plays.
Turn each one off, or change the volume, under `[indicator]` in `sidekick.toml`. These settings are
separate from `[output]`. Windows only; on other systems nothing is shown.

### Text pop-up

When another voice app speaks for the coach, the coach can put the same words on screen with
`show_text`. The pop-up sits at the bottom centre, above the usual game HUD. It wraps long text
(cutting very long text with an ellipsis), takes at most about half the width and a third of the
height, and grows with the captured resolution. New text replaces the old. Click the **X** in
its corner to remove it; only the X takes clicks, the rest is click-through. Otherwise it stays for
15 seconds plus one second per 15 characters, at most 90 seconds. It works whether or not the coach
is watching and does not depend on `[output]`. `say` is unchanged. Change its size or place, or turn
it off, with the `text*` settings under `[indicator]`.

### Moving the pop-ups with the mouse

Say "let me move the pop-ups". The badge, screenshot notice and text pop-up appear with yellow
borders and sample content. Drag each where you want it, then click **Done moving pop-ups** (or say
you are done, or leave them for 2 minutes). Each place is saved as soon as you drop it, as a share
of the captured screen or window, so it survives a change of resolution or window size. The windows
do not take keyboard focus from the game. Your game must show a mouse cursor for this, so you may
need to open its menu first. A preset ("top left") replaces a dragged place, and "default" restores
the configured one. To give the text pop-up a preset, name it ("put the text top left").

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
| `set_indicator_position` | Moves the watching badge and screenshot notice, or with `popup` the text pop-up or all. |
| `show_text` | Shows text in an on-screen pop-up for a few seconds; empty text hides it. |
| `move_popups` | Starts drag mode, so the player can move the pop-ups with the mouse. |
| `finish_moving_popups` | Ends drag mode and keeps the places. |

Prompt: `sidekick(window_title, game)` turns the connected model into the live sidekick.

## Development

```powershell
pytest
ruff check .
```

## Privacy

This project captures your screen. MCP captures go only to the MCP client you connect; sidekick
frames go only to the model provider you configure. No captured image is written to disk. The
server writes after-game recaps (text only) in `summaries/`, and the pop-up places you chose in
`.indicator_state.json`. Text passed to `show_text` is only displayed, not saved.

By default you are told when your screen is captured: a sound and notice for each screenshot, and
a badge while watching (see [Knowing when it is looking](#knowing-when-it-is-looking)). If you turn
those off under `[indicator]`, captures happen silently.

## License

MIT
