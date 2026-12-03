"""OpenAI adapter (Responses API) for the VisionModel interface.

Credentials come from the SDK's own environment resolution (OPENAI_API_KEY). The SDK client is
built lazily on the first call, so constructing an OpenAIModel never touches the network; a
missing key surfaces as ProviderError from complete().
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from typing import Any

import openai

from .base import ProviderError

# The newest small ("luna") tier the installed SDK ships (openai.types.shared.ChatModel);
# chosen for low latency on short replies. Override in config if it is not available to you.
DEFAULT_MODEL = "gpt-6-luna"

TIMEOUT_SECONDS = 15.0
MAX_RETRIES = 1

# Values accepted by openai.types.shared.ReasoningEffort in the installed SDK.
_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})
# Model families that accept `reasoning.effort`; older chat models (gpt-4o, gpt-4.1, ...)
# and the non-reasoning "chat-latest" aliases reject it.
_REASONING_PREFIXES = ("gpt-5", "gpt-6", "o1", "o3", "o4")


def _supports_reasoning(model: str) -> bool:
    return model.startswith(_REASONING_PREFIXES) and "chat-latest" not in model


def _reasoning_effort(model: str, effort: str | None) -> str | None:
    if effort is None:
        return None
    value = effort.strip().lower()
    if value not in _EFFORTS or not _supports_reasoning(model):
        return None
    return value


class OpenAIModel:
    def __init__(
        self,
        model: str | None = None,
        effort: str | None = None,
        *,
        client: Any | None = None,
    ) -> None:
        self.model = model or DEFAULT_MODEL
        self.name = f"openai:{self.model}"
        self._effort = _reasoning_effort(self.model, effort)
        self._client = client  # injectable for tests; otherwise built on first call

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                self._client = openai.AsyncOpenAI(timeout=TIMEOUT_SECONDS, max_retries=MAX_RETRIES)
            except openai.OpenAIError as exc:
                raise ProviderError(
                    "OpenAI API key not found: set the OPENAI_API_KEY environment variable"
                    f" ({exc})"
                ) from exc
        return self._client

    def build_request(
        self, system: str, images: Sequence[bytes], text: str, max_output_tokens: int
    ) -> dict[str, Any]:
        content: list[dict[str, Any]] = [
            {
                "type": "input_image",
                "image_url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii"),
                "detail": "auto",
            }
            for image in images
        ]
        content.append({"type": "input_text", "text": text})
        request: dict[str, Any] = {
            "model": self.model,
            "instructions": system,
            "input": [{"role": "user", "content": content}],
            "max_output_tokens": max_output_tokens,
            "store": False,  # don't keep game frames server-side
        }
        if self._effort is not None:
            request["reasoning"] = {"effort": self._effort}
        return request

    async def complete(
        self,
        system: str,
        images: Sequence[bytes],
        text: str,
        max_output_tokens: int,
    ) -> str:
        client = self._get_client()
        request = self.build_request(system, images, text, max_output_tokens)
        try:
            response = await client.responses.create(**request)
        except openai.OpenAIError as exc:
            raise ProviderError(f"OpenAI request failed ({self.model}): {exc}") from exc
        return (getattr(response, "output_text", None) or "").strip()
