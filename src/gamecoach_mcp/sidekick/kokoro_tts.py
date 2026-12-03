"""Kokoro neural text-to-speech (kokoro-onnx on CPU), played through sounddevice.

``KokoroEngine`` offers the same small engine API as speaker._SapiEngine (getProperty,
setProperty, say, runAndWait, ...), so Speaker drives it the same way from its worker thread.
The model files (about 340 MB, or 115 MB with the int8 model) are downloaded on first use.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

log = logging.getLogger("gamecoach.output")

RELEASE_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
VOICES_FILE = "voices-v1.0.bin"
DEFAULT_VOICE = "bm_fable"
NATURAL_WPM = 190
"""Speaking rate (words per minute) that maps to Kokoro's natural speed of 1.0."""
SAMPLE_RATE = 24_000
_SENTENCE_GAP = 0.18
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


@dataclass
class KokoroSettings:
    folder: str = "models/kokoro"
    """Where the model files live (relative paths are under the repo root)."""
    model: str = "kokoro-v1.0.onnx"
    """kokoro-v1.0.onnx (best), or kokoro-v1.0.int8.onnx (smaller download, slightly rougher)."""
    threads: int = 2
    """CPU threads for synthesis; kept low so the game keeps its cores."""
    download: bool = True


def available() -> bool:
    """True if the optional packages are installed (pip install -e ".[tts]")."""
    return all(importlib.util.find_spec(m) for m in ("kokoro_onnx", "sounddevice"))


def model_folder(settings: KokoroSettings) -> Path:
    folder = Path(settings.folder)
    if not folder.is_absolute():
        from ..env import REPO_ROOT

        folder = REPO_ROOT / folder
    return folder


def ensure_models(settings: KokoroSettings) -> tuple[Path, Path]:
    """Paths of the model and voices files, downloading any that are missing."""
    folder = model_folder(settings)
    paths = []
    for name in (settings.model, VOICES_FILE):
        path = folder / name
        if not path.exists():
            if not settings.download:
                raise FileNotFoundError(f"Kokoro file missing: {path}")
            _download(RELEASE_URL + name, path)
        paths.append(path)
    return paths[0], paths[1]


def _download(url: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    log.info("downloading %s (first run only) ...", url)
    t0 = time.monotonic()
    with urllib.request.urlopen(url, timeout=30) as resp, open(part, "wb") as f:
        while chunk := resp.read(1 << 20):
            f.write(chunk)
    part.replace(path)
    log.info("saved %s (%.0f MB, %.0fs)", path, path.stat().st_size / 1e6, time.monotonic() - t0)


def list_voices(settings: KokoroSettings) -> list[str]:
    """Kokoro voice names, if the voices file is already downloaded (no download here)."""
    path = model_folder(settings) / VOICES_FILE
    if not path.exists():
        return []
    with np.load(path) as voices:
        return sorted(voices.files)


def kokoro_speed(wpm: float) -> float:
    return max(0.5, min(2.0, wpm / NATURAL_WPM))


def voice_lang(voice: str) -> str:
    """How to read English for a voice: British voices (bf_/bm_) get British pronunciation."""
    return "en-gb" if voice.startswith("b") else "en-us"


def split_sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE_END.split(text.strip()) if s]


class KokoroEngine:
    """Speaks sentence by sentence: the next sentence is synthesized while one plays."""

    def __init__(self, settings: KokoroSettings | None = None) -> None:
        import onnxruntime as rt
        import sounddevice
        from kokoro_onnx import Kokoro

        self._sd = sounddevice
        settings = settings or KokoroSettings()
        model_path, voices_path = ensure_models(settings)
        opts = rt.SessionOptions()
        opts.intra_op_num_threads = max(1, settings.threads)
        opts.inter_op_num_threads = 1
        t0 = time.monotonic()
        session = rt.InferenceSession(
            str(model_path), opts, providers=["CPUExecutionProvider"]
        )
        self._kokoro = Kokoro.from_session(session, str(voices_path))
        names = self._kokoro.get_voices()
        self._voice = DEFAULT_VOICE if DEFAULT_VOICE in names else names[0]
        self._speed = 1.0
        self._queue: list[str] = []
        self.interrupt_event: threading.Event | None = None
        """Set by Speaker: when it is set, the line being spoken is cut off."""
        self._synth("Ready.")  # the first run is slow; pay for it now, not on the first line
        log.info("Kokoro TTS loaded (%s) in %.1fs", model_path.name, time.monotonic() - t0)

    # --- engine API (pyttsx3-shaped, like _SapiEngine) ---

    def getProperty(self, name: str) -> Any:
        if name == "voices":
            return [SimpleNamespace(id=v, name=v) for v in self._kokoro.get_voices()]
        if name == "voice":
            return self._voice
        if name == "rate":
            return round(self._speed * NATURAL_WPM)
        raise KeyError(name)

    def setProperty(self, name: str, value: Any) -> None:
        if name == "rate":
            self._speed = kokoro_speed(value)
        elif name == "voice":
            if value not in self._kokoro.get_voices():
                raise ValueError(f"unknown voice id {value!r}")
            self._voice = value
        else:
            raise KeyError(name)

    def say(self, text: str) -> None:
        self._queue.append(text)

    def runAndWait(self) -> None:
        queue, self._queue = self._queue, []
        for text in queue:
            if not self._speak(text):
                return

    def endLoop(self) -> None:
        self._queue = []

    def stop(self) -> None:
        self._queue = []
        try:
            self._sd.stop()
        except Exception:
            log.debug("sounddevice stop failed", exc_info=True)

    # --- internals ---

    def _stopped(self) -> bool:
        return self.interrupt_event is not None and self.interrupt_event.is_set()

    def _synth(self, sentence: str) -> np.ndarray:
        audio, _ = self._kokoro.create(
            sentence, voice=self._voice, speed=self._speed, lang=voice_lang(self._voice)
        )
        return audio

    def _speak(self, text: str) -> bool:
        """Speak one line. False if it was interrupted."""
        sentences = split_sentences(text)
        if not sentences:
            return True
        audio = self._synth(sentences[0])
        for i in range(len(sentences)):
            if self._stopped():
                return False
            last = i == len(sentences) - 1
            if not last:
                gap = np.zeros(int(_SENTENCE_GAP * SAMPLE_RATE), dtype=audio.dtype)
                audio = np.concatenate([audio, gap])
            self._sd.play(audio, SAMPLE_RATE)
            nxt = None if last else self._synth(sentences[i + 1])
            if not self._wait_playback():
                return False
            audio = nxt
        return True

    def _wait_playback(self) -> bool:
        stream = self._sd.get_stream()
        while stream.active:
            if self._stopped():
                self._sd.stop()
                return False
            time.sleep(0.03)
        return True
