# GameCoach MCP

An [MCP](https://modelcontextprotocol.io) server that watches your screen while you play, so an AI
assistant can see what's happening and either **coach** you (evaluate decisions, spot mistakes,
suggest improvements) or ride along as a **sidekick** with live commentary.

> Status: early scaffold. Today it can take on-demand screenshots. See [docs/DESIGN.md](docs/DESIGN.md)
> for where it's headed.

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

## Tools

| Tool | What it does |
| --- | --- |
| `list_monitors` | Lists the displays available to capture. |
| `screenshot` | Captures a monitor, downscaled to `max_width`, returned as a JPEG image. |

## Development

```powershell
pytest
ruff check .
```

## Privacy

This server captures your screen. Captures are sent only to the MCP client you connect it to,
and nothing is written to disk unless a future feature explicitly asks to.

## License

MIT
