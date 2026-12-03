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


def _key_down(vk: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


async def watch_key(
    key: str,
    on_press: Callable[[], None] | None = None,
    on_release: Callable[[], None] | None = None,
    poll_s: float = 0.03,
    is_down: Callable[[int], bool] | None = None,
) -> None:
    """Call on_press when the key goes down and on_release when it comes back up, until
    cancelled. No-op off Windows (unless is_down is given, for tests)."""
    if is_down is None:
        if sys.platform != "win32":
            return
        is_down = _key_down
    vk = vk_code(key)
    was_down = False
    while True:
        down = is_down(vk)
        if down and not was_down and on_press:
            on_press()
        elif was_down and not down and on_release:
            on_release()
        was_down = down
        await asyncio.sleep(poll_s)


async def watch_hotkey(key: str, on_press: Callable[[], None], poll_s: float = 0.05) -> None:
    """Call on_press once per key press until cancelled. No-op off Windows."""
    await watch_key(key, on_press=on_press, poll_s=poll_s)
