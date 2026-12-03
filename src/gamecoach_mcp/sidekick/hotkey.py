"""A dependency-free global hotkey: polls the key state with GetAsyncKeyState (Windows only)."""

from __future__ import annotations

import asyncio
import ctypes
import sys
from collections.abc import Callable


def vk_code(key: str) -> int:
    key = key.strip().upper()
    if key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 12:
        return 0x6F + int(key[1:])  # VK_F1 = 0x70
    raise ValueError(f"unsupported hotkey {key!r}; use F1..F12")


async def watch_hotkey(key: str, on_press: Callable[[], None], poll_s: float = 0.05) -> None:
    """Call on_press once per key press until cancelled. No-op off Windows."""
    if sys.platform != "win32":
        return
    vk = vk_code(key)
    get_state = ctypes.windll.user32.GetAsyncKeyState
    was_down = False
    while True:
        down = bool(get_state(vk) & 0x8000)
        if down and not was_down:
            on_press()
        was_down = down
        await asyncio.sleep(poll_s)
