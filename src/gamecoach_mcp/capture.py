"""Screen and window capture helpers.

Window enumeration uses plain ctypes + user32/dwmapi (Windows only). Pixel capture uses mss on
the window's on-screen rectangle, so the window must be visible (not covered, not minimized) and
games using exclusive fullscreen or some DirectX/Vulkan swap chains may come out black.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import io
import os
import sys
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass

import mss
from PIL import Image as PILImage

from .frames import THUMB_SIZE, Frame


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    left: int
    top: int
    width: int
    height: int

    @property
    def region(self) -> dict:
        """The window's rectangle as an mss region dict."""
        return {"left": self.left, "top": self.top, "width": self.width, "height": self.height}


# --- Win32 plumbing ---------------------------------------------------------------------------

_dpi_lock = threading.Lock()
_dpi_done = False


def _ensure_dpi_aware() -> None:
    """Make the process per-monitor DPI aware once, so window rects match mss pixels."""
    global _dpi_done
    if _dpi_done or sys.platform != "win32":
        return
    with _dpi_lock:
        if _dpi_done:
            return
        _dpi_done = True
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4 (Windows 10 1703+).
        with contextlib.suppress(Exception):
            if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        with contextlib.suppress(Exception):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
            return
        with contextlib.suppress(Exception):
            ctypes.windll.user32.SetProcessDPIAware()


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14


@functools.cache
def _user32():
    from ctypes import wintypes

    u = ctypes.windll.user32
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsIconic.argtypes = [wintypes.HWND]
    u.IsWindow.argtypes = [wintypes.HWND]
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    u.GetForegroundWindow.restype = wintypes.HWND
    return u


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """(left, top, width, height) of the visible window bounds, or None."""
    rect = _RECT()
    try:
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            ctypes.c_void_p(hwnd),
            _DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        ok = hr == 0
    except Exception:  # noqa: BLE001
        ok = False
    if not ok and not _user32().GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def _is_cloaked(hwnd: int) -> bool:
    """True for windows DWM hides (e.g. UWP apps suspended on another virtual desktop)."""
    cloaked = ctypes.c_int(0)
    try:
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            ctypes.c_void_p(hwnd), _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
    except Exception:  # noqa: BLE001
        return False
    return hr == 0 and cloaked.value != 0


def _title(hwnd: int) -> str:
    u = _user32()
    n = u.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def window_info(hwnd: int) -> WindowInfo | None:
    """Fresh info for one window, or None if it is gone, hidden, minimized or zero-sized."""
    if sys.platform != "win32":
        return None
    _ensure_dpi_aware()
    u = _user32()
    if not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
        return None
    title = _title(hwnd)
    rect = _window_rect(hwnd)
    if not title or rect is None or rect[2] <= 0 or rect[3] <= 0:
        return None
    return WindowInfo(hwnd, title, *rect)


def list_windows() -> list[WindowInfo]:
    """Visible, non-minimized, titled top-level windows with non-zero size."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    _ensure_dpi_aware()
    hwnds: list[int] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if hwnd:
            hwnds.append(int(hwnd))
        return True

    ctypes.windll.user32.EnumWindows(proc_type(_cb), 0)
    out = []
    own_pid = os.getpid()
    for hwnd in hwnds:
        info = window_info(hwnd)
        if info is None or _is_cloaked(hwnd) or info.title in IGNORED_TITLES:
            continue
        if _window_pid(hwnd) == own_pid:  # e.g. our own caption overlay
            continue
        out.append(info)
    return out


IGNORED_TITLES = frozenset({
    "Program Manager", "NVIDIA GeForce Overlay",
    "GameCoach overlay", "GameCoach badge", "GameCoach toast", "GameCoach text",
    "GameCoach done", "GameCoach close", "GameCoach history", "GameCoach chat",
    "GameCoach host", "GameCoach drawing", "GameCoach bar", "GameCoach settings",
    "GameCoach gear", "GameCoach move",
})
"""Desktop/system overlay windows that are never the game."""


def _window_pid(hwnd: int) -> int:
    from ctypes import wintypes

    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def find_window(title_substring: str) -> WindowInfo | None:
    """Case-insensitive title match; the foreground window wins, else the largest match."""
    needle = title_substring.casefold()
    matches = [w for w in list_windows() if needle in w.title.casefold()]
    if not matches:
        return None
    fg = int(_user32().GetForegroundWindow() or 0)
    for w in matches:
        if w.hwnd == fg:
            return w
    return max(matches, key=lambda w: w.width * w.height)


def foreground_title() -> str | None:
    """The title of the window that has the keyboard focus."""
    if sys.platform != "win32":
        return None
    u = _user32()
    hwnd = u.GetForegroundWindow()
    if not hwnd:
        return None
    buffer = ctypes.create_unicode_buffer(u.GetWindowTextLengthW(hwnd) + 1)
    u.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def front_window(titles: Collection[str]) -> str | None:
    """Which of these window titles (case and spacing aside) is in front of the others; None if
    none of them is open. EnumWindows lists windows from front to back."""
    wanted = {" ".join(t.split()).casefold(): t for t in titles}
    for win in list_windows():
        found = wanted.get(" ".join(win.title.split()).casefold())
        if found is not None:
            return found
    return None


class WindowFinder:
    """Where the window with a given title is now, cheap enough to ask twice a second: a window
    found once is looked at directly, and keeps counting as that game if its title changes. Call
    it from one thread."""

    SEARCH_SECONDS = 1.0
    """At most one search through all windows in this time."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._title = ""
        self._hwnd = self._pid = 0
        self._next = float("-inf")

    def __call__(self, title: str) -> dict | None:
        """Its rectangle; None if it is closed, minimized or hidden."""
        wanted = " ".join(title.split()).casefold()
        if wanted != self._title:
            self._title, self._hwnd, self._next = wanted, 0, float("-inf")
        if self._hwnd:
            win = window_info(self._hwnd)
            # Windows gives the handle of a closed window to a new one some day.
            if win and _window_pid(win.hwnd) == self._pid and not _is_cloaked(win.hwnd):
                return win.region
        if self._clock() < self._next:
            return None
        self._next = self._clock() + self.SEARCH_SECONDS
        for win in list_windows():
            if " ".join(win.title.split()).casefold() == wanted:
                self._hwnd, self._pid = win.hwnd, _window_pid(win.hwnd)
                return win.region
        return None


# --- Pixel capture ------------------------------------------------------------------------------


def new_mss():
    """A new mss instance (mss.MSS on mss >= 10, mss.mss before). Use one per thread."""
    factory = getattr(mss, "MSS", None) or mss.mss
    return factory()


def list_monitors() -> list[dict]:
    """Return the monitors mss can see. Index 0 is the union of all monitors."""
    with new_mss() as sct:
        return [dict(m) for m in sct.monitors]


def _grab_image(sct, region: dict) -> PILImage.Image:
    shot = sct.grab(region)
    return PILImage.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _downscale(img: PILImage.Image, max_width: int) -> PILImage.Image:
    if img.width > max_width:
        h = max(1, round(img.height * max_width / img.width))
        img = img.resize((max_width, h), PILImage.Resampling.BILINEAR)
    return img


def _jpeg(img: PILImage.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def make_frame(region: dict | None, max_width: int, quality: int, sct=None) -> Frame:
    """Capture a region ({left, top, width, height}; None = primary monitor) as a Frame.

    Pass an existing mss instance as `sct` to reuse it (mss instances are per-thread).
    """
    _ensure_dpi_aware()
    own = sct is None
    if own:
        sct = new_mss()
    try:
        t = time.monotonic()
        if region is None:
            region = sct.monitors[1]
        else:
            region = {k: int(region[k]) for k in ("left", "top", "width", "height")}
        img = _grab_image(sct, region)
    finally:
        if own:
            sct.close()
    img = _downscale(img, max_width)
    thumb = img.convert("L").resize(THUMB_SIZE, PILImage.Resampling.BILINEAR)
    area = tuple(int(region[k]) for k in ("left", "top", "width", "height"))
    return Frame(
        t=t, jpeg=_jpeg(img, quality), width=img.width, height=img.height, thumb=thumb, area=area
    )


def grab(monitor: int = 1, max_width: int = 1280, quality: int = 80) -> bytes:
    """Capture one monitor, downscale it to max_width, and return JPEG bytes."""
    return grab_with_area(monitor, max_width, quality)[0]


def grab_with_area(
    monitor: int = 1, max_width: int = 1280, quality: int = 80
) -> tuple[bytes, dict | None]:
    """Like grab, plus the captured rectangle (None for all monitors combined)."""
    with new_mss() as sct:
        if not 0 <= monitor < len(sct.monitors):
            raise ValueError(f"monitor {monitor} not found; have 0..{len(sct.monitors) - 1}")
        region = sct.monitors[monitor]
        jpeg = make_frame(region, max_width, quality, sct=sct).jpeg
        return jpeg, dict(region) if monitor else None


def grab_window(title_substring: str, max_width: int = 1280, quality: int = 80) -> bytes:
    """Capture the window whose title contains title_substring and return JPEG bytes."""
    return grab_window_with_info(title_substring, max_width, quality)[0]


def grab_window_with_info(
    title_substring: str, max_width: int = 1280, quality: int = 80
) -> tuple[bytes, WindowInfo]:
    """Like grab_window, plus the captured window."""
    win = find_window(title_substring)
    if win is None:
        raise ValueError(
            f"no visible window with {title_substring!r} in its title; "
            "use list_windows to see what is open (minimized windows are skipped)"
        )
    return make_frame(win.region, max_width, quality).jpeg, win
