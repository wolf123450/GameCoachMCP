"""A dependency-free global hotkey: polls the key state with GetAsyncKeyState (Windows only)."""

from __future__ import annotations

import asyncio
import ctypes
import sys
from collections.abc import Callable

_NAMED_KEYS = {
    "MOUSE4": 0x05,  # VK_XBUTTON1, the back side button
    "MOUSE5": 0x06,  # VK_XBUTTON2, the forward side button
    "MOUSE3": 0x04,  # VK_MBUTTON, middle click
    "CAPSLOCK": 0x14,
    "SCROLLLOCK": 0x91,
    "PAUSE": 0x13,
    "INSERT": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "RALT": 0xA5,
    "RCTRL": 0xA3,
    "RSHIFT": 0xA1,
    "BACKTICK": 0xC0,  # VK_OEM_3 on US layouts: the ` ~ key
    "TILDE": 0xC0,
}
_SYMBOLS = {"`": 0xC0, "~": 0xC0, "[": 0xDB, "]": 0xDD, "\\": 0xDC, ";": 0xBA, "'": 0xDE,
            ",": 0xBC, ".": 0xBE, "/": 0xBF, "-": 0xBD, "=": 0xBB}
_NUMPAD = {f"NUM{i}": 0x60 + i for i in range(10)}

SUPPORTED_KEYS = (
    "F1..F24, A..Z, 0..9, NUM0..NUM9, " + " ".join(_SYMBOLS) + ", " + ", ".join(_NAMED_KEYS)
)


def vk_code(key: str) -> int:
    """Windows virtual-key code for a key name. The game still receives the key too, so pick
    one it doesn't use."""
    if key.strip() in _SYMBOLS:
        return _SYMBOLS[key.strip()]
    name = key.strip().upper().replace(" ", "").replace("_", "")
    if name.startswith("F") and name[1:].isdigit() and 1 <= int(name[1:]) <= 24:
        return 0x6F + int(name[1:])  # VK_F1 = 0x70
    if len(name) == 1 and (name.isascii() and name.isalnum()):
        return ord(name)  # VK codes for 0-9 and A-Z are their ASCII codes
    code = _NAMED_KEYS.get(name) or _NUMPAD.get(name)
    if code is None:
        raise ValueError(f"unsupported hotkey {key!r}; use one of {SUPPORTED_KEYS}")
    return code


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
