"""On-screen caption overlay: a click-through, always-on-top caption box over the game.

Tk lives entirely in one dedicated thread. ``say`` puts text on a thread-safe queue that the Tk
thread polls with ``after()``. The window stays mapped the whole time and is shown/hidden by
changing its alpha, so it is never re-activated and never steals focus.

Works over windowed and borderless-windowed games. Exclusive-fullscreen games generally draw
over every other window, so the overlay will usually not be visible there.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
import tkinter as tk
from typing import Any

log = logging.getLogger("gamecoach.output")

_POLL_MS = 50
_ALPHA = 0.85
_BG = "#111418"
_FG = "#F4F4F4"
_FONT = ("Segoe UI", 22, "bold")
_PAD_X, _PAD_Y = 28, 14
_MAX_WIDTH_FRACTION = 0.6
_BOTTOM_MARGIN_FRACTION = 0.12
_JOIN_TIMEOUT = 5.0

_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_APPWINDOW = 0x00040000
_HWND_TOPMOST = -1
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010

_CLOSE = object()


def _user32() -> Any:
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    return u


def _set_click_through(hwnd: int) -> None:
    """Make the toplevel layered, click-through, non-activating and hidden from the taskbar."""
    if sys.platform != "win32" or not hwnd:
        return
    u = _user32()
    style = u.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
    style |= (
        _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
        | _WS_EX_TOPMOST
    )
    style &= ~_WS_EX_APPWINDOW
    u.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, style)


def _raise_topmost(hwnd: int) -> None:
    """Put the window back on top of the topmost band without activating it."""
    if sys.platform != "win32" or not hwnd:
        return
    _user32().SetWindowPos(
        hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE
    )


def _foreground_window() -> int:
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        log.debug("GetForegroundWindow failed", exc_info=True)
        return 0


def _restore_foreground(previous: int, ours: int) -> None:
    """If mapping the overlay took the foreground, hand it straight back (e.g. to the game)."""
    if sys.platform != "win32" or not previous or previous == ours:
        return
    try:
        if _foreground_window() != previous:
            ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(previous))
    except Exception:
        log.debug("could not restore the foreground window", exc_info=True)


class Overlay:
    """Caption box near the bottom-centre of the primary monitor. Each line shows for `seconds`."""

    def __init__(self, seconds: float = 6.0) -> None:
        self.seconds = seconds
        self._queue: queue.Queue[Any] = queue.Queue()
        self._ready = threading.Event()
        self._closed = False
        self._root: Any = None
        self._label: Any = None
        self._hwnd = 0
        self._hide_job: Any = None
        self._thread = threading.Thread(target=self._run, name="gamecoach-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)

    # --- Output protocol ---

    def say(self, text: str) -> None:
        text = " ".join(text.split())
        if text and not self._closed:
            self._queue.put(text)

    def busy(self) -> bool:
        return False  # the overlay never holds up speech

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(_CLOSE)
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=_JOIN_TIMEOUT)
            if self._thread.is_alive():
                log.warning("overlay thread did not stop within %.0fs", _JOIN_TIMEOUT)

    # --- Tk thread ---

    def _run(self) -> None:
        try:
            self._build()
        except Exception:
            log.exception("could not create the overlay window; overlay disabled")
            self._closed = True
            self._ready.set()
            return
        self._ready.set()
        try:
            self._root.after(_POLL_MS, self._poll)
            self._root.mainloop()
        except Exception:
            log.exception("overlay Tk loop crashed")
        finally:
            try:
                self._root.destroy()
            except Exception:
                log.debug("overlay destroy failed", exc_info=True)
            self._root = self._label = None

    def _build(self) -> None:
        root = tk.Tk()
        self._root = root
        root.withdraw()
        root.title("GameCoach overlay")
        root.overrideredirect(True)
        root.configure(bg=_BG)
        root.attributes("-topmost", True)
        screen_w = root.winfo_screenwidth()
        self._label = tk.Label(
            root,
            text="",
            font=_FONT,
            fg=_FG,
            bg=_BG,
            justify="center",
            wraplength=int(screen_w * _MAX_WIDTH_FRACTION),
            padx=_PAD_X,
            pady=_PAD_Y,
        )
        self._label.pack()
        root.attributes("-alpha", 0.0)
        root.update_idletasks()
        # The Win32 wrapper exists while withdrawn: make it non-activating / click-through first,
        # then map it once, invisible. From then on visibility only changes through alpha, so
        # the window is never re-shown (and never re-activated).
        try:
            self._hwnd = int(root.wm_frame(), 16)
        except (TypeError, ValueError):
            self._hwnd = 0
        self._apply_styles()
        previous = _foreground_window()
        root.deiconify()
        root.update_idletasks()
        root.attributes("-alpha", 0.0)
        self._apply_styles()
        # Tk activates a toplevel when it first maps it (asynchronously); give focus back.
        for delay in (0, 50, 200):
            root.after(delay, lambda: _restore_foreground(previous, self._hwnd))

    def _apply_styles(self) -> None:
        try:
            _set_click_through(self._hwnd)
        except Exception:
            log.exception("could not make the overlay click-through")

    def _poll(self) -> None:
        latest = None
        try:
            while True:
                item = self._queue.get_nowait()
                if item is _CLOSE:
                    self._root.quit()
                    return
                latest = item  # several queued lines: only the newest matters
        except queue.Empty:
            pass
        if latest is not None:
            try:
                self._show(latest)
            except Exception:
                log.exception("overlay could not show %r", latest)
        self._root.after(_POLL_MS, self._poll)

    def _show(self, text: str) -> None:
        root = self._root
        if self._hide_job is not None:
            root.after_cancel(self._hide_job)
            self._hide_job = None
        self._label.configure(text=text)
        root.update_idletasks()
        w, h = self._label.winfo_reqwidth(), self._label.winfo_reqheight()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, sh - h - int(sh * _BOTTOM_MARGIN_FRACTION))
        root.geometry(f"{w}x{h}+{x}+{y}")
        self._apply_styles()  # cheap; guards against Tk rebuilding the wrapper window
        root.attributes("-alpha", _ALPHA)
        try:
            _raise_topmost(self._hwnd)
        except Exception:
            log.exception("could not raise the overlay")
        self._hide_job = root.after(max(1, int(self.seconds * 1000)), self._hide)

    def _hide(self) -> None:
        self._hide_job = None
        if self._root is not None:
            self._root.attributes("-alpha", 0.0)
