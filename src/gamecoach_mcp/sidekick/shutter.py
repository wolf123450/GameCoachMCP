"""A short, quiet camera-shutter sound, synthesized in memory (no audio files)."""

from __future__ import annotations

import functools
import io
import logging
import threading
import wave

import numpy as np

log = logging.getLogger("gamecoach.output")

RATE = 22050
_PEAK = 0.7
"""Loudest sample at volume 1.0, as a fraction of full scale."""

_playing = threading.Lock()


@functools.lru_cache(maxsize=4)
def shutter_wav(volume: float) -> bytes:
    """Two damped noise clicks (mirror up, shutter closed) as a mono 16-bit WAV file."""
    rng = np.random.default_rng(7)
    out = np.zeros(int(RATE * 0.14))
    for start, decay, level in ((0.0, 0.006, 1.0), (0.075, 0.010, 0.75)):
        n = int(RATE * 0.05)
        noise = np.diff(rng.standard_normal(n + 1))  # differenced: brighter, "mechanical"
        click = noise * np.exp(-np.arange(n) / (RATE * decay)) * level
        i = int(RATE * start)
        out[i : i + n] += click
    out *= _PEAK * volume / np.max(np.abs(out))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((out * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def _play_blocking(volume: float) -> None:
    try:
        import winsound

        # winsound refuses SND_MEMORY with SND_ASYNC, hence this thread.
        winsound.PlaySound(shutter_wav(volume), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
    except Exception:
        log.warning("could not play the shutter sound", exc_info=True)
    finally:
        _playing.release()


def play_shutter(volume: float) -> threading.Thread | None:
    """Start the sound and return at once. Skipped while the previous one is still playing."""
    if volume <= 0 or not _playing.acquire(blocking=False):
        return None
    thread = threading.Thread(
        target=_play_blocking, args=(volume,), name="gamecoach-shutter", daemon=True
    )
    try:
        thread.start()
    except Exception:
        _playing.release()
        raise
    return thread
