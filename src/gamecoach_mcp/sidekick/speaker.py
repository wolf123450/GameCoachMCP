"""Voice output in a dedicated thread: Kokoro neural TTS when installed, else the system voice
(Windows SAPI5, pyttsx3 elsewhere).

TTS engines are not thread-safe and ``runAndWait`` blocks, so one worker thread owns the
engine (and its COM apartment) for its whole life. ``say`` only hands text to that thread.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from typing import Any

from . import kokoro_tts
from .kokoro_tts import KokoroSettings

log = logging.getLogger("gamecoach.output")

_COINIT_APARTMENTTHREADED = 0x2
_JOIN_TIMEOUT = 5.0


def _co_initialize() -> bool:
    """Initialise COM (STA) for the current thread. Returns True if CoUninitialize is owed."""
    if sys.platform != "win32":
        return False
    try:
        hr = ctypes.windll.ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    except Exception:
        log.exception("CoInitializeEx failed")
        return False
    return hr in (0, 1)  # S_OK / S_FALSE both need a matching CoUninitialize


def _co_uninitialize() -> None:
    try:
        ctypes.windll.ole32.CoUninitialize()
    except Exception:
        log.exception("CoUninitialize failed")


class _Voice:
    def __init__(self, token: Any) -> None:
        self.token = token
        self.id = str(token.Id)
        self.name = str(token.GetDescription())


class _SapiEngine:
    """The slice of the pyttsx3 engine API that Speaker uses, driving SAPI's SpVoice directly.

    pyttsx3 2.99's SAPI5 driver speaks only the first line: every later runAndWait returns at
    once in silence. Talking to SpVoice ourselves (synchronous Speak) avoids that."""

    def __init__(self) -> None:
        import comtypes.client

        self._tts = comtypes.client.CreateObject("SAPI.SpVoice")
        self._queue: list[str] = []
        self.interrupt_event: threading.Event | None = None
        """Set by Speaker: when it is set, the line being spoken is cut off."""

    def getProperty(self, name: str) -> Any:
        if name == "voices":
            tokens = self._tts.GetVoices()
            return [_Voice(tokens.Item(i)) for i in range(tokens.Count)]
        if name == "voice":
            return str(self._tts.Voice.Id)
        if name == "rate":
            return self._tts.Rate
        raise KeyError(name)

    def setProperty(self, name: str, value: Any) -> None:
        if name == "rate":
            self._tts.Rate = _sapi_rate(value)
        elif name == "voice":
            tokens = self._tts.GetVoices()
            for i in range(tokens.Count):
                if str(tokens.Item(i).Id) == value:
                    self._tts.Voice = tokens.Item(i)
                    return
            raise ValueError(f"unknown voice id {value!r}")
        else:
            raise KeyError(name)

    def say(self, text: str) -> None:
        self._queue.append(text)

    def runAndWait(self) -> None:
        queue, self._queue = self._queue, []
        stop = self.interrupt_event
        for text in queue:
            self._tts.Speak(text, _SVSF_ASYNC)
            while not self._tts.WaitUntilDone(50):
                if stop is not None and stop.is_set():
                    self._tts.Speak("", _SVSF_ASYNC | _SVSF_PURGE)  # cut the line off
                    self._tts.WaitUntilDone(500)
                    return

    def endLoop(self) -> None:
        self._queue = []

    def stop(self) -> None:
        self._queue = []


_SVSF_ASYNC = 1
_SVSF_PURGE = 2


def _sapi_rate(wpm: float) -> int:
    """Words per minute -> SAPI rate (-10..10; 0 is ~200 wpm, +10 is 3x, -10 is a third)."""
    import math

    return max(-10, min(10, round(10 * math.log(max(wpm, 1) / 200) / math.log(3))))


TTS_BACKENDS = ("auto", "kokoro", "system")


def _create_engine(tts: str = "system", kokoro: KokoroSettings | None = None) -> Any:
    """Create a fresh TTS engine in the calling thread.

    tts: "kokoro" (neural, needs the [tts] extra), "system" (SAPI on Windows, pyttsx3
    elsewhere), or "auto" (Kokoro when installed, falling back to the system voice)."""
    if tts not in TTS_BACKENDS:
        raise ValueError(f"unknown tts {tts!r}; expected one of {', '.join(TTS_BACKENDS)}")
    if tts == "kokoro" or (tts == "auto" and kokoro_tts.available()):
        try:
            return kokoro_tts.KokoroEngine(kokoro)
        except Exception:
            if tts == "kokoro":
                raise
            log.warning("Kokoro TTS failed to start; using the system voice", exc_info=True)
    if sys.platform == "win32":
        return _SapiEngine()
    import pyttsx3

    # pyttsx3.init() shares one cached engine per driver across threads; build our own instead.
    return pyttsx3.Engine()


def _voice_names(engine: Any) -> list[str]:
    return [str(v.name) for v in (engine.getProperty("voices") or [])]


def list_voices(kokoro: KokoroSettings | None = None) -> dict[str, list[str]]:
    """Voice names by backend: "kokoro" (once its files are downloaded) and "system"."""
    voices = {"kokoro": kokoro_tts.list_voices(kokoro or KokoroSettings())}
    voices["system"] = list_system_voices()
    return voices


def list_system_voices() -> list[str]:
    """Names of the installed system voices (queried in a short-lived thread with its own COM)."""
    result: list[str] = []

    def work() -> None:
        owed = _co_initialize()
        try:
            engine = _create_engine("system")
            result.extend(_voice_names(engine))
            del engine
        except Exception:
            log.exception("could not list TTS voices")
        finally:
            if owed:
                _co_uninitialize()

    t = threading.Thread(target=work, name="gamecoach-list-voices", daemon=True)
    t.start()
    t.join(timeout=10.0)
    return result


class Speaker:
    """Speaks lines one at a time. Never talks over itself; keeps at most one pending line."""

    def __init__(
        self,
        voice_name: str | None = None,
        rate: int = 190,
        tts: str = "system",
        kokoro: KokoroSettings | None = None,
    ) -> None:
        self.voice_name = voice_name
        self.rate = rate
        self.tts = tts
        self.kokoro = kokoro
        self._cond = threading.Condition()
        self._pending: str | None = None
        self._speaking = False
        self._closed = False
        self._interrupt = threading.Event()
        self._thread = threading.Thread(target=self._run, name="gamecoach-speaker", daemon=True)
        self._thread.start()

    # --- Output protocol ---

    def say(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        with self._cond:
            if self._closed:
                return
            if self._pending is not None:
                log.debug("dropping pending line in favour of a newer one: %r", self._pending)
            self._pending = text
            self._cond.notify_all()

    def interrupt(self) -> None:
        """Stop talking now: cut off the current line and drop any pending one."""
        with self._cond:
            self._pending = None
            if self._speaking:
                self._interrupt.set()

    def busy(self) -> bool:
        with self._cond:
            return self._speaking or self._pending is not None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._pending = None
            self._cond.notify_all()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=_JOIN_TIMEOUT)
            if self._thread.is_alive():
                log.warning("speaker thread did not stop within %.0fs", _JOIN_TIMEOUT)

    # --- worker thread ---

    def _setup_engine(self) -> Any:
        engine = _create_engine(self.tts, self.kokoro)
        try:
            engine.setProperty("rate", self.rate)
        except Exception:
            log.exception("could not set TTS rate %s", self.rate)
        voices = []
        try:
            voices = list(engine.getProperty("voices") or [])
        except Exception:
            log.exception("could not list TTS voices")
        chosen = None
        if self.voice_name:
            want = self.voice_name.casefold()
            chosen = next((v for v in voices if want in str(v.name).casefold()), None)
            if chosen is None:
                log.warning(
                    "no TTS voice matches %r (installed: %s); using the default",
                    self.voice_name,
                    ", ".join(str(v.name) for v in voices) or "none",
                )
        if chosen is not None:
            try:
                engine.setProperty("voice", chosen.id)
            except Exception:
                log.exception("could not select voice %s", chosen.name)
                chosen = None
        if chosen is not None:
            log.info("TTS voice: %s", chosen.name)
        else:
            current = None
            try:
                current_id = engine.getProperty("voice")
                current = next((v.name for v in voices if v.id == current_id), current_id)
            except Exception:
                log.debug("could not read the current voice", exc_info=True)
            log.info("TTS voice: default (%s)", current or "unknown")
        if hasattr(engine, "interrupt_event"):
            engine.interrupt_event = self._interrupt
        return engine

    def _run(self) -> None:
        owed = _co_initialize()
        engine: Any = None
        try:
            try:
                engine = self._setup_engine()
            except Exception:
                log.exception("could not start the TTS engine; voice output disabled")
            while True:
                with self._cond:
                    while self._pending is None and not self._closed:
                        self._cond.wait()
                    if self._closed:
                        return
                    text = self._pending
                    self._pending = None
                    self._speaking = engine is not None
                    self._interrupt.clear()
                if engine is None:
                    continue  # engine never started: drop lines silently (already logged)
                try:
                    engine.say(text)
                    engine.runAndWait()
                except Exception:
                    log.exception("TTS engine error while speaking %r", text)
                    try:
                        engine.endLoop()  # leave pyttsx3's "run loop already started" state
                    except Exception:
                        log.debug("endLoop after error failed", exc_info=True)
                finally:
                    with self._cond:
                        self._speaking = False
        finally:
            with self._cond:
                self._speaking = False
                self._pending = None
            if engine is not None:
                try:
                    engine.stop()
                except Exception:
                    log.debug("engine.stop failed", exc_info=True)
                del engine
            if owed:
                _co_uninitialize()
