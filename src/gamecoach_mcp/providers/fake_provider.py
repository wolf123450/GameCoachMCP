"""A free, offline stand-in model for dry runs and tests: it never calls an API."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

DEFAULT_MODEL = "dry-run"


class FakeModel:
    def __init__(self, model: str | None = None, effort: str | None = None) -> None:
        self.model = model or DEFAULT_MODEL
        self.name = f"fake:{self.model}"
        self.calls = 0

    async def complete(
        self, system: str, images: Sequence[bytes], text: str, max_output_tokens: int
    ) -> str:
        await asyncio.sleep(0.3)  # pretend there is some latency
        self.calls += 1
        sizes = ", ".join(f"{len(i) // 1024}KB" for i in images)
        first = text.strip().splitlines()[0] if text.strip() else ""
        return f"Dry run line {self.calls}: saw {len(images)} frames ({sizes}). {first}"[:200]
