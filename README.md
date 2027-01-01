# GameCoach

GameCoach lets Claude see your game while you play. Ask out loud what to buy, where to go or why you
died, and Claude looks at the screen and answers. It can also circle exactly what it means, on top of
the game.

It is an [MCP](https://modelcontextprotocol.io) server for Windows, and works with any game that
runs in borderless or windowed mode. It only looks and advises: it never sends input to a game.

## What you can do with it

- **Ask about what is on screen.** "Which of these items is worth keeping?" "Is this sword better
  than mine?"
- **See where.** Claude draws boxes, circles, arrows and paths over the game, for example around one
  node in a large skill tree.
- **Read the answer too.** A text pop-up shows what Claude says, and a chat history keeps the
  conversation.
- **Get live commentary.** Claude can watch the game and speak up when something happens, then write
  a recap of the match.
- **Let it remember.** In this folder, Claude keeps notes about your character and what it learned,
  one folder per game. They stay on your computer.

## Quick start

You need Windows, [Python](https://www.python.org/downloads/) 3.11 or later, and
[Claude Code](https://claude.com/claude-code) (the desktop app or the CLI).

1. Get the code and install it:

   ```powershell
   git clone https://github.com/wolf123450/GameCoachMCP.git
   cd GameCoachMCP
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -e .
   ```

2. Open the `GameCoachMCP` folder in Claude Code, and approve the `gamecoach` server when asked.
   The folder's [.mcp.json](.mcp.json) registers it, and [CLAUDE.md](CLAUDE.md) tells Claude how to
   coach.
3. Start your game in borderless or windowed mode. In exclusive fullscreen, captures can be black
   and the pop-ups cannot be seen.
4. Ask: "I'm playing Path of Exile 2. What do you see?"

A bar at the top of the game shows what the coach is doing. If it does not appear, see
[Problems](#problems).

To use GameCoach from every folder, or from Claude Desktop's chat, see
[Other ways to connect](#other-ways-to-connect).

## Talk to it while you play

The easiest way to use GameCoach is by voice, so your hands stay on the game:

1. In the Claude desktop app, open a Code session in the `GameCoachMCP` folder.
2. Start a voice call from that session.
3. Say which game you are playing, then ask away. Say "watch my game" if you want comments without
   asking, and "stop watching" to end that.

Claude's voice reads the answers, and the same words appear in the text pop-up. You do not need
GameCoach's own voice or push-to-talk for this.

Without voice calls, GameCoach can speak and listen by itself. See
[Live sidekick](docs/GUIDE.md#live-sidekick) in the guide.

## On your screen

| To do this | Use |
| --- | --- |
| See whether it is watching | The GameCoach bar. Its border and dot are red while it watches. |
| Open or close the chat | The button at the left end of the bar, or **F7** |
| Clear what Claude drew | **F8** |
| Move or resize the pop-ups | The move button in the chat, or say "let me move the pop-ups" |
| Change text size, sound or notices | The gear button in the chat |

Each game keeps its own layout. The keys start to work after Claude first uses GameCoach in a
session.

## Other ways to connect

**Claude Code, in every folder:**

```powershell
claude mcp add gamecoach --scope user -- C:\path\to\GameCoachMCP\.venv\Scripts\gamecoach-mcp.exe
```

**Claude Desktop's chat:** add this to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "gamecoach": {
      "command": "C:\\path\\to\\GameCoachMCP\\.venv\\Scripts\\gamecoach-mcp.exe"
    }
  }
}
```

**Without Claude Code:** the `gamecoach-sidekick` program gives live commentary with an Anthropic,
OpenAI or Gemini API key. See
[Option B](docs/GUIDE.md#option-b-the-standalone-program-with-an-api-key).

## Problems

| Problem | Try this |
| --- | --- |
| Captures are black, or no pop-ups show | Change the game from exclusive fullscreen to borderless or windowed. |
| Claude sees another window | Bring the game to the front. GameCoach captures what is visible. |
| You cannot click or drag the pop-ups | Open a menu in the game, so that it shows a mouse cursor. |
| F7 or F8 also does something in the game | Change `chat_key` or `clear_key` in `sidekick.toml`. |
| A change to `sidekick.toml` has no effect | Reconnect the server (`/mcp` in Claude Code). |

For all settings, copy [sidekick.example.toml](sidekick.example.toml) to `sidekick.toml`.

## Privacy

- Captures go only to the MCP client you connect, or to the model provider you chose for the
  standalone program. GameCoach writes no captured image to disk, but your MCP client may: Claude
  Code, for example, keeps images it received with its session files.
- You are told about captures: a sound and a notice for each screenshot, and a red bar while it
  watches. If you turn these off, captures happen silently.
- While a drawing is up, the server compares that part of the screen with an earlier copy about
  twice a second. About twice a second it also asks Windows where the game's window is, to place the
  bar. These stay on your computer.
- The chat history is kept in memory only, at most 200 messages, and is gone when the server stops.
- These files stay in the project folder, and git ignores them: notes about your games (`games/`),
  recaps (`summaries/`), and pop-up places and settings (`.indicator_state.json`).

## More

- [Guide](docs/GUIDE.md): every feature, setting and tool in detail.
- [Design notes](docs/DESIGN.md): how it works, and why.

To work on GameCoach itself:

```powershell
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe -m ruff check .
```

## License

[MIT](LICENSE)
