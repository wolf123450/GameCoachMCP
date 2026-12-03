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


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
