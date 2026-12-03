"""Push-to-talk voice input: record the mic while a key is held, then transcribe it locally.

Audio never leaves the machine: it is held in memory only while the key is down (plus a short
pre-roll so the first syllable isn't clipped), transcribed with faster-whisper, and dropped.

``sounddevice`` and ``faster-whisper`` are optional (``pip install -e ".[voice]"``); without them
``VoiceInput.start`` logs why and voice input stays off.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol

import numpy as np

from .config import VoiceInputConfig
from .hotkey import watch_key

log = logging.getLogger("gamecoach.voice_input")

WHISPER_RATE = 16_000


class Transcriber(Protocol):
    def transcribe(self, audio: np.ndarray) -> str:
        """16 kHz mono float32 audio -> text ('' if nothing was said)."""
        ...


def resample(audio: np.ndarray, rate: int, target: int = WHISPER_RATE) -> np.ndarray:
    """Linear-interpolation resample of mono float32 audio (plenty for speech recognition)."""
    if rate == target or audio.size == 0:
        return audio.astype(np.float32, copy=False)
    n = max(1, round(audio.size * target / rate))
    x_new = np.linspace(0, audio.size - 1, n)
    return np.interp(x_new, np.arange(audio.size), audio).astype(np.float32)


class WhisperTranscriber:
    """faster-whisper, loaded lazily (call ``load`` early from a thread to hide the delay)."""

    def __init__(self, cfg: VoiceInputConfig) -> None:
        self.cfg = cfg
        self._model: Any = None
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            from faster_whisper import WhisperModel

            t0 = time.monotonic()
            self._model = WhisperModel(
                self.cfg.model, device=self.cfg.device, compute_type=self.cfg.compute_type
            )
            log.info(
                "speech model %s (%s) ready in %.1fs",
                self.cfg.model,
                self.cfg.device,
                time.monotonic() - t0,
            )

    def transcribe(self, audio: np.ndarray) -> str:
        self.load()
        segments, _info = self._model.transcribe(
            audio,
            language=self.cfg.language or None,
            beam_size=1,
            vad_filter=True,  # drops silence, so a stray tap doesn't hallucinate words
            condition_on_previous_text=False,
        )
        return " ".join(s.text.strip() for s in segments).strip()


class MicRecorder:
    """Keeps an input stream open; only buffers audio while recording (plus a short pre-roll)."""

    def __init__(self, cfg: VoiceInputConfig) -> None:
        self.cfg = cfg
        self.rate = 0
        self._stream: Any = None
        self._lock = threading.Lock()
        self._recording = False
        self._chunks: list[np.ndarray] = []
        self._preroll: deque[np.ndarray] = deque()
        self._preroll_samples = 0

    def open(self) -> None:
        import sounddevice as sd

        device = self.cfg.mic or None
        info = sd.query_devices(device, kind="input")
        self.rate = int(info["default_samplerate"])
        self._stream = sd.InputStream(
            device=device,
            channels=1,
            samplerate=self.rate,
            dtype="float32",
            callback=self._callback,
        )
        self._stream.start()
        log.info("microphone: %s @ %d Hz", info["name"], self.rate)

    def _callback(self, indata, _frames, _time, status) -> None:  # audio thread
        if status:
            log.debug("mic status: %s", status)
        chunk = indata[:, 0].copy()
        with self._lock:
            if self._recording:
                self._chunks.append(chunk)
                return
            self._preroll.append(chunk)
            self._preroll_samples += chunk.size
            keep = int(self.rate * self.cfg.preroll_seconds)
            while self._preroll and self._preroll_samples - self._preroll[0].size >= keep:
                self._preroll_samples -= self._preroll.popleft().size

    def begin(self) -> None:
        with self._lock:
            self._chunks = list(self._preroll)
            self._preroll.clear()
            self._preroll_samples = 0
            self._recording = True

    def end(self) -> np.ndarray:
        """Stop recording; return the take resampled to 16 kHz mono float32."""
        with self._lock:
            self._recording = False
            chunks, self._chunks = self._chunks, []
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        audio = np.concatenate(chunks)
        cap = int(self.rate * self.cfg.max_seconds)
        return resample(audio[-cap:], self.rate)

    def close(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                log.debug("closing mic stream failed", exc_info=True)
            self._stream = None


class VoiceInput:
    """Push-to-talk: hold the key, speak, release; ``on_text(text)`` gets the transcript.
    A quick tap calls ``on_tap`` instead (the sidekick uses it as "say something now").

    Runs as an asyncio task. Recording/transcription happen off the event loop."""

    def __init__(
        self,
        cfg: VoiceInputConfig,
        on_text: Callable[[str], None],
        on_start: Callable[[], None] | None = None,
        on_tap: Callable[[], None] | None = None,
        transcriber: Transcriber | None = None,
        recorder: MicRecorder | None = None,
    ) -> None:
        self.cfg = cfg
        self.on_text = on_text
        self.on_start = on_start
        self.on_tap = on_tap
        self.transcriber = transcriber or WhisperTranscriber(cfg)
        self.recorder = recorder or MicRecorder(cfg)
        self.status = "voice input starting"
        self._busy = False
        self._loop: asyncio.AbstractEventLoop | None = None

    async def run(self) -> None:
        """Open the mic, warm up the model, then watch the push-to-talk key until cancelled."""
        self._loop = asyncio.get_running_loop()
        try:
            await asyncio.to_thread(self.recorder.open)
        except ImportError:
            self.status = 'voice input off: run pip install -e ".[voice]"'
            log.warning(self.status)
            return
        except Exception as e:  # noqa: BLE001
            self.status = f"voice input off: no microphone ({e})"
            log.warning(self.status)
            return
        self.status = f"voice input: hold {self.cfg.push_to_talk} to talk (loading speech model)"
        load = getattr(self.transcriber, "load", None)
        try:
            if load:
                await asyncio.to_thread(load)
        except ImportError:
            self.recorder.close()
            self.status = 'voice input off: run pip install -e ".[voice]"'
            log.warning(self.status)
            return
        except Exception as e:
            self.recorder.close()
            self.status = f"voice input off: speech model failed to load ({e})"
            log.exception("speech model failed to load")
            return
        self.status = f"voice input: hold {self.cfg.push_to_talk} to talk"
        try:
            await watch_key(self.cfg.push_to_talk, self._pressed, self._released)
        finally:
            self.recorder.close()

    def _pressed(self) -> None:
        self.recorder.begin()
        if self.on_start:
            self.on_start()

    def _released(self) -> None:
        audio = self.recorder.end()
        if audio.size < WHISPER_RATE * (self.cfg.min_seconds + self.cfg.preroll_seconds):
            log.debug("push-to-talk tap (%.2fs)", audio.size / WHISPER_RATE)
            if self.on_tap:
                self.on_tap()
            return
        if self._busy:
            log.info("still transcribing the previous take; this one is dropped")
            return
        self._busy = True
        asyncio.get_running_loop().create_task(self._transcribe(audio))

    async def _transcribe(self, audio: np.ndarray) -> None:
        try:
            t0 = time.monotonic()
            text = await asyncio.to_thread(self.transcriber.transcribe, audio)
            log.info("heard (%.1fs): %r", time.monotonic() - t0, text)
        except Exception:
            log.exception("transcription failed")
            return
        finally:
            self._busy = False
        if text:
            self.on_text(text)
