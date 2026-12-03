"""MCP server entry point."""

from __future__ import annotations

from mcp.server.mcpserver import Image, MCPServer

from . import capture

mcp = MCPServer("gamecoach")


@mcp.tool()
def list_monitors() -> list[dict]:
    """List the monitors available for capture (index 0 is all monitors combined)."""
    return capture.list_monitors()


@mcp.tool()
def screenshot(monitor: int = 1, max_width: int = 1280) -> Image:
    """Take a screenshot of the given monitor so you can see what the player sees."""
    return Image(data=capture.grab(monitor=monitor, max_width=max_width), format="jpeg")


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
