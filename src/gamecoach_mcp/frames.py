"""The Frame type shared by capture, the frame buffer, triggers and model providers."""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image as PILImage

THUMB_SIZE = (64, 36)
"""Size of Frame.thumb: a tiny grayscale copy used for cheap motion / scene-change maths."""


@dataclass(frozen=True)
class Frame:
    t: float
    """Capture time, from time.monotonic()."""
    jpeg: bytes
    """The frame, downscaled to the configured max width, JPEG-encoded. Sent to models."""
    width: int
    height: int
    thumb: PILImage.Image
    """Grayscale ("L" mode) image of size THUMB_SIZE."""
    area: tuple[int, int, int, int] | None = None
    """The screen rectangle grabbed (left, top, width, height), if known."""
    hwnd: int = 0
    """The captured window; 0 for a monitor."""
