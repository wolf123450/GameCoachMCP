"""Screen capture helpers."""

from __future__ import annotations

import io

import mss
from PIL import Image as PILImage


def list_monitors() -> list[dict]:
    """Return the monitors mss can see. Index 0 is the union of all monitors."""
    with mss.mss() as sct:
        return [dict(m) for m in sct.monitors]


def grab(monitor: int = 1, max_width: int = 1280, quality: int = 80) -> bytes:
    """Capture one monitor, downscale it to max_width, and return JPEG bytes."""
    with mss.mss() as sct:
        if not 0 <= monitor < len(sct.monitors):
            raise ValueError(f"monitor {monitor} not found; have 0..{len(sct.monitors) - 1}")
        shot = sct.grab(sct.monitors[monitor])
    img = PILImage.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()
