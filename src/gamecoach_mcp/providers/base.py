"""Provider-neutral interface for vision models.

Providers are deliberately dumb: they turn (system prompt, images, text) into one text reply.
Prompting, memory and the decision to stay quiet live in the sidekick's commentator.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol


class VisionModel(Protocol):
    name: str
    """Human-readable "provider:model", e.g. "anthropic:claude-opus-5-5"."""

    async def complete(
        self,
        system: str,
        images: Sequence[bytes],
        text: str,
        max_output_tokens: int,
    ) -> str:
        """Send JPEG `images` (oldest first) followed by `text`; return the model's text reply.

        Raise ProviderError on failure (after the SDK's own retries).
        """
        ...


class ProviderError(RuntimeError):
    pass
