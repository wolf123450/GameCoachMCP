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

A separate program that watches your game window, decides when something worth reacting to happened
(scene changes, sustained action, a periodic check-in, or you pressing **F9**), sends a few recent
frames to a vision model, and speaks a short line out loud.

```powershell
# See which windows can be captured
gamecoach-sidekick --list-windows
# Free offline test run: no API calls, lines printed to the console
gamecoach-sidekick --dry-run --no-voice --window "Counter-Strike"
# The real thing (needs an Anthropic API key in ANTHROPIC_API_KEY)
gamecoach-sidekick --window "Counter-Strike"
```

- **Models:** Claude Opus 5.5 by default (`--provider anthropic`), or `--provider openai` /
  `--provider gemini` with `OPENAI_API_KEY` / `GEMINI_API_KEY`. Roughly $2 per hour of play on Opus
  at the default pace.
- **Output:** voice by default (Windows' built-in voices, `--list-voices`), plus an optional
  on-screen caption with `--overlay`. Run the game in **borderless or windowed** mode: exclusive
  fullscreen can hide the overlay and make captures come out black.
- **Config:** copy [sidekick.example.toml](sidekick.example.toml) to `sidekick.toml` and run with
  `--config sidekick.toml` to change the persona, game, thresholds and more.

## MCP tools

| Tool | What it does |
| --- | --- |
| `list_monitors` | Lists the displays available to capture. |
| `list_windows` | Lists windows that can be captured. |
| `screenshot` | Captures a monitor, or a window with `window_title`, returned as a JPEG image. |

## Development

```powershell
pytest
ruff check .
```

## Privacy

This project captures your screen. MCP captures go only to the MCP client you connect; sidekick
frames go only to the model provider you configure. Nothing is written to disk.

## License

MIT
