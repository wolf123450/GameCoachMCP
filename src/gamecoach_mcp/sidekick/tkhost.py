"""One Tk thread for every on-screen window, and click-through windows that live on it.

Tk is not thread-safe, and several Tk interpreters on different threads are fragile, so the
caption overlay, the screenshot toast and the watching badge all share one hidden root on one
daemon thread. Other threads hand it work with ``submit``; only that thread touches Tk.

Each window is mapped once, fully transparent, and from then on only shown or hidden through its
alpha, so it is never re-activated and never takes focus from the game.
"""

from __future__ import annotations

import atexit
import ctypes
import gc
import logging
import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from ..capture import _ensure_dpi_aware

log = logging.getLogger("gamecoach.output")

_POLL_MS = 50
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
_WDA_EXCLUDEFROMCAPTURE = 0x11

_CLOSE = object()

STACK = (
    "done", "settings", "bar", "badge", "toast", "close", "gear", "move", "history", "chat",
    "text", "overlay", "drawing",
)
"""Our windows from front to back, by name without "GameCoach "."""


# --- Win32 -------------------------------------------------------------------------------------


def _user32() -> Any:
    """Our own handle. `ctypes.windll.user32` is shared, and the argument types that the capture
    code sets on it make calls from here fail."""
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    u.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    u.GetCursorPos.argtypes = [ctypes.c_void_p]
    u.GetForegroundWindow.restype = ctypes.c_void_p
    u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    return u


def _set_click_through(hwnd: int) -> None:
    """Make the toplevel layered, click-through, non-activating and hidden from the taskbar."""
    _set_styles(hwnd, click_through=True)


def _set_draggable(hwnd: int) -> None:
    """The same, but the window takes the mouse. It still never activates."""
    _set_styles(hwnd, click_through=False)


def _set_styles(hwnd: int, click_through: bool) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    u = _user32()
    style = u.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
    style |= _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE | _WS_EX_TOPMOST
    style &= ~(_WS_EX_APPWINDOW | _WS_EX_TRANSPARENT)
    if click_through:
        style |= _WS_EX_TRANSPARENT
    u.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, style)


def _exclude_from_capture(hwnd: int) -> bool:
    """Ask Windows to leave the window out of screen captures (Windows 10 2004 and later)."""
    if sys.platform != "win32" or not hwnd:
        return False
    return bool(_user32().SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE))


def _raise_topmost(hwnd: int, under: int = 0) -> None:
    """Put the window back on top of the topmost band, or directly under the window `under`,
    without activating it."""
    if sys.platform != "win32" or not hwnd:
        return
    _user32().SetWindowPos(
        hwnd, under or _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE
    )


def _pointer() -> tuple[int, int] | None:
    """Where the mouse is now. A queued event only says where it was."""
    if sys.platform != "win32":
        return None
    point = (ctypes.c_long * 2)()
    return (point[0], point[1]) if _user32().GetCursorPos(point) else None


def _window_origin(hwnd: int) -> tuple[int, int] | None:
    """The window's real top-left corner on screen."""
    if sys.platform != "win32" or not hwnd:
        return None
    rect = (ctypes.c_long * 4)()
    ok = _user32().GetWindowRect(hwnd, rect)
    return (rect[0], rect[1]) if ok else None


def _foreground_window() -> int:
    if sys.platform != "win32":
        return 0
    try:
        return int(_user32().GetForegroundWindow() or 0)
    except Exception:
        log.debug("GetForegroundWindow failed", exc_info=True)
        return 0


def _set_foreground(hwnd: int) -> None:
    _user32().SetForegroundWindow(hwnd)


def _restore_foreground(previous: int, ours: int) -> None:
    """If mapping our window took the foreground, hand it straight back (e.g. to the game).
    Any other change of foreground was the player's own, such as Alt+Tab: leave it alone."""
    if sys.platform != "win32" or not previous or previous == ours:
        return
    try:
        if ours and _foreground_window() == ours:
            _set_foreground(previous)
    except Exception:
        log.debug("could not restore the foreground window", exc_info=True)


def _log_tcl_error(message: str = "", *_: Any) -> None:
    """Replaces Tk's ``bgerror``, which would open a focus-grabbing dialog over the game."""
    log.warning("Tcl background error: %s", message)


# --- The Tk thread -----------------------------------------------------------------------------


class TkHost:
    """A daemon thread running a hidden Tk root. ``submit(fn)`` calls ``fn(root)`` on it."""

    def __init__(self) -> None:
        self._queue: queue.Queue[Any] = queue.Queue()
        self._lock = threading.Lock()
        self._closed = False
        self._root: Any = None
        self._windows: list[ClickThroughWindow] = []
        self._thread = threading.Thread(target=self._run, name="gamecoach-ui", daemon=True)
        self._thread.start()

    @property
    def alive(self) -> bool:
        return not self._closed and self._thread.is_alive()

    def submit(self, fn: Callable[[Any], Any]) -> Future:
        """Queue ``fn(root)`` and return at once. The future fails if Tk is not available."""
        future: Future = Future()
        with self._lock:
            if self._closed:
                future.set_exception(RuntimeError("the UI thread is not running"))
            else:
                self._queue.put((fn, future))
        return future

    def post(self, fn: Callable[[Any], Any], what: str) -> None:
        """Like submit, for fire-and-forget work: a failure is logged."""

        def report(future: Future) -> None:
            if not future.cancelled() and future.exception() is not None:
                log.warning("could not %s", what, exc_info=future.exception())

        self.submit(fn).add_done_callback(report)

    def window(
        self, title: str, bg: str, *, exclude_from_capture: bool = False
    ) -> ClickThroughWindow:
        """A new hidden window. Call on the UI thread, add widgets, then ``map()`` it."""
        win = ClickThroughWindow(self._root, title, bg, exclude_from_capture)
        self._windows.append(win)
        return win

    def discard(self, win: ClickThroughWindow) -> None:
        """Destroy one window (on the UI thread)."""
        if win in self._windows:
            self._windows.remove(win)
        win.destroy()

    def restack(self) -> None:
        """Put every visible window of ours back in front of the game, in the order of STACK (on
        the UI thread). Each goes directly under the one before it, so none is covered by another
        for a moment, which would flicker."""
        order = {f"GameCoach {name}": i for i, name in enumerate(STACK)}
        above = None
        for win in sorted(
            (w for w in self._windows if w.visible), key=lambda w: order.get(w.name, len(order))
        ):
            win.raise_(under=above)
            above = win

    def shutdown(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._queue.put(_CLOSE)
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=_JOIN_TIMEOUT)
            if self._thread.is_alive():
                log.warning("UI thread did not stop within %.0fs", _JOIN_TIMEOUT)

    def _run(self) -> None:
        try:
            _ensure_dpi_aware()  # so window positions are in the same pixels as captures
            self._root = tk.Tk()
            self._root.withdraw()
            self._root.title("GameCoach host")
            self._root.report_callback_exception = lambda *exc: log.warning(
                "UI callback failed", exc_info=exc
            )
            self._root.tk.createcommand("bgerror", _log_tcl_error)
            self._root.after(0, self._poll)
            self._root.mainloop()
        except Exception as e:
            log.warning("on-screen windows are unavailable: %s", e, exc_info=True)
            self._finish(e)
        else:
            self._finish(RuntimeError("the UI thread stopped"))

    def _finish(self, error: Exception) -> None:
        """Release everything Tk on this thread, so nothing is finalised on another one."""
        with self._lock:
            self._closed = True
        while not self._queue.empty():
            item = self._queue.get_nowait()
            if item is not _CLOSE:
                item[1].set_exception(error)
        for win in list(self._windows):
            self.discard(win)
        if self._root is not None:
            try:
                self._root.destroy()
            except Exception:
                log.debug("could not destroy the Tk root", exc_info=True)
            self._root = None
        gc.collect()

    def _poll(self) -> None:
        try:
            while True:
                item = self._queue.get_nowait()
                if item is _CLOSE:
                    self._root.quit()
                    return
                fn, future = item
                try:
                    future.set_result(fn(self._root))
                except Exception as e:  # noqa: BLE001 - handed to the caller
                    future.set_exception(e)
        except queue.Empty:
            pass
        self._root.after(_POLL_MS, self._poll)


_MOUSE_EVENTS = ("<ButtonPress-1>", "<B1-Motion>", "<ButtonRelease-1>")

MouseHandler = Callable[[int, int], None]
"""Called with the pointer's screen coordinates."""


class ClickThroughWindow:
    """A borderless, topmost window, click-through unless given mouse handlers. UI thread only."""

    def __init__(self, root: Any, title: str, bg: str, exclude_from_capture: bool) -> None:
        self.name = title
        self.hwnd = 0
        self.rect = (0, 0, 0, 0)  # x, y, width, height as last placed
        self.interactive = False
        self.visible = False
        self._focus_owner = 0
        self.widgets: dict[str, Any] = {}  # kept here so destroy() releases them too
        self._exclude = exclude_from_capture
        self._warned = False
        self._timers: set[Any] = set()
        self.top: Any = tk.Toplevel(root)
        self.top.withdraw()
        self.top.title(title)
        self.top.overrideredirect(True)
        self.top.configure(bg=bg)
        self.top.attributes("-topmost", True)

    def map(self) -> None:
        """Map the window once, invisible. The Win32 wrapper gets its non-activating and
        click-through styles before that where it already exists, and again afterwards."""
        top = self.top
        top.attributes("-alpha", 0.0)
        top.update_idletasks()
        self.apply_styles()
        previous = _foreground_window()
        top.deiconify()
        top.update_idletasks()
        top.attributes("-alpha", 0.0)
        self.apply_styles()
        # Tk activates a toplevel when it first maps it (asynchronously); give focus back.
        for delay in (0, 50, 200):
            self.after(delay, lambda: _restore_foreground(previous, self.hwnd))

    def after(self, ms: int, fn: Callable[[], Any]) -> Any:
        """A timer that dies with the window. The root outlives its windows, so a timer left
        behind would call a deleted Tcl command."""

        def run() -> None:
            self._timers.discard(job)
            fn()

        job = self.top.after(ms, run)
        self._timers.add(job)
        return job

    def after_cancel(self, job: Any) -> None:
        if job in self._timers:
            self._timers.discard(job)
            self.top.after_cancel(job)

    def apply_styles(self) -> None:
        """Cheap; repeated on each show in case Tk rebuilt the wrapper window."""
        try:
            self.hwnd = int(self.top.wm_frame(), 16)
        except (TypeError, ValueError):
            self.hwnd = 0
        try:
            (_set_draggable if self.interactive else _set_click_through)(self.hwnd)
        except Exception:
            log.exception("could not set the window styles")
        if not self._exclude:
            return
        try:
            ok = _exclude_from_capture(self.hwnd)
        except Exception:
            log.debug("SetWindowDisplayAffinity failed", exc_info=True)
            ok = False
        if not ok and not self._warned:
            self._warned = True
            log.warning("Windows could not hide this indicator from captures; it may show up")

    def size(self, widget: Any) -> tuple[int, int]:
        self.top.update_idletasks()
        return widget.winfo_reqwidth(), widget.winfo_reqheight()

    def set_mouse(
        self,
        press: MouseHandler | None = None,
        motion: MouseHandler | None = None,
        release: MouseHandler | None = None,
        cursor: str = "",
        wheel: Callable[[int], None] | None = None,
    ) -> None:
        """Take mouse input with these handlers, or with none go back to click-through. The
        window never activates; should a click still give it the focus, the focus goes back."""
        handlers = (press, motion, release)
        self.interactive = any(handlers) or wheel is not None
        self.top.configure(cursor=cursor)
        if self.interactive:
            self._focus_owner = _foreground_window()
        for event, handler in zip(_MOUSE_EVENTS, handlers, strict=True):
            if handler is None:
                self.top.unbind(event)
            else:
                self.top.bind(event, self._mouse_callback(event, handler))
        # Windows sends the wheel here only if it scrolls inactive windows, and games may keep it.
        if wheel is None:
            self.top.unbind("<MouseWheel>")
        else:
            self.top.bind("<MouseWheel>", lambda e: wheel(e.delta))
        self.apply_styles()

    def _mouse_callback(self, event: str, handler: MouseHandler) -> Callable[[Any], None]:
        def run(e: Any) -> None:
            if event != "<B1-Motion>":
                current = _foreground_window()
                if current and current != self.hwnd:
                    self._focus_owner = current
                else:
                    _restore_foreground(self._focus_owner, self.hwnd)
                handler(e.x_root, e.y_root)
            else:  # skip the backlog, or the window trails behind the hand
                handler(*(_pointer() or (e.x_root, e.y_root)))

        return run

    def place(self, x: int, y: int, width: int, height: int) -> None:
        """Move there at once. Tk would wait until it is idle, which it is not during a drag, and
        raising the window before that makes Tk forget the new position."""
        self.rect = (x, y, width, height)
        self.top.geometry(f"{width}x{height}+{x}+{y}")
        self.top.update_idletasks()

    def origin(self) -> tuple[int, int]:
        """Where the window really is, which is what the player grabs."""
        return _window_origin(self.hwnd) or self.rect[:2]

    def show(self, alpha: float) -> None:
        self.appear(alpha)
        self.raise_()

    def appear(self, alpha: float) -> None:
        """Like show, where it is in the stack; see TkHost.restack."""
        self.apply_styles()
        self.top.attributes("-alpha", alpha)
        self.visible = True

    def raise_(self, under: ClickThroughWindow | None = None) -> None:
        """To the front, or directly behind `under` so that it never covers that window."""
        try:
            _raise_topmost(self.hwnd, under.hwnd if under is not None else 0)
        except Exception:
            log.exception("could not raise the window")

    def hide(self) -> None:
        self.visible = False
        if self.top is not None:
            self.top.attributes("-alpha", 0.0)

    def destroy(self) -> None:
        if self.top is not None:
            for job in list(self._timers):
                try:
                    self.after_cancel(job)
                except Exception:
                    log.debug("could not cancel a timer", exc_info=True)
        top, self.top = self.top, None
        self.widgets.clear()
        if top is not None:
            try:
                top.destroy()
            except Exception:
                log.debug("could not destroy the window", exc_info=True)


_host: TkHost | None = None
_host_lock = threading.Lock()


def shared_host() -> TkHost:
    """The process-wide UI thread, started on first use (and again if it failed)."""
    global _host
    with _host_lock:
        if _host is None or not _host.alive:
            _host = TkHost()
        return _host


def shutdown_shared_host() -> None:
    global _host
    with _host_lock:
        host, _host = _host, None
    if host is not None:
        host.shutdown()


atexit.register(shutdown_shared_host)
