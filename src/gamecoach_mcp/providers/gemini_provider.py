"""Google Gemini adapter (google-genai SDK) for the VisionModel interface.

Credentials come from the SDK's own environment resolution (GOOGLE_API_KEY or GEMINI_API_KEY,
or the GOOGLE_GENAI_USE_VERTEXAI / project settings for Vertex AI). The SDK client is built lazily
on the first call, so constructing a GeminiModel never touches the network; a missing key
surfaces as ProviderError from complete().
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from google import genai
from google.genai import types

from .base import ProviderError

# Current-generation Flash model (the installed SDK's own example model and a "Flash" speed-tier
# entry in its model list). Flash-Lite models are cheaper/faster if quality allows.
DEFAULT_MODEL = "gemini-3.8-flash"

TIMEOUT_MS = 15_000
MAX_ATTEMPTS = 2  # original request + at most one retry

# Gemini 3+ models take a thinking *level*; values are the SDK's ThinkingLevel members.
_LEVELS = {
    "none": types.ThinkingLevel.MINIMAL,
    "minimal": types.ThinkingLevel.MINIMAL,
    "low": types.ThinkingLevel.LOW,
    "medium": types.ThinkingLevel.MEDIUM,
    "high": types.ThinkingLevel.HIGH,
    "xhigh": types.ThinkingLevel.XHIGH,
    "max": types.ThinkingLevel.XHIGH,
}
# Gemini 2.5 models take a thinking *budget* in tokens (0 disables; only Flash models allow 0).
_BUDGETS = {"none": 0, "minimal": 0, "low": 1024, "medium": 4096, "high": 16384, "xhigh": 24576}


def _thinking_config(model: str, effort: str | None) -> types.ThinkingConfig | None:
    if effort is None:
        return None
    value = effort.strip().lower()
    bare = model.removeprefix("models/")
    if bare.startswith("gemini-2.5"):
        budget = _BUDGETS.get(value)
        if budget is None or (budget == 0 and "flash" not in bare):
            return None
        return types.ThinkingConfig(thinking_budget=budget)
    is_level_model = (
        bare.startswith("gemini-") and bare[7:8].isdigit() and int(bare[7:8]) >= 3
    ) or bare in {"gemini-flash-latest", "gemini-flash-lite-latest", "gemini-pro-latest"}
    if not is_level_model or value not in _LEVELS:
        return None
    return types.ThinkingConfig(thinking_level=_LEVELS[value])


class GeminiModel:
    def __init__(
        self,
        model: str | None = None,
        effort: str | None = None,
        *,
        client: Any | None = None,
    ) -> None:
        self.model = model or DEFAULT_MODEL
        self.name = f"gemini:{self.model}"
        self._thinking = _thinking_config(self.model, effort)
        self._client = client  # async client (genai.Client().aio); injectable for tests

    def _get_client(self) -> Any:
        if self._client is None:
            options = types.HttpOptions(
                timeout=TIMEOUT_MS,
                retry_options=types.HttpRetryOptions(attempts=MAX_ATTEMPTS),
            )
            try:
                self._client = genai.Client(http_options=options).aio
            except ValueError as exc:
                raise ProviderError(
                    "Gemini API key not found: set the GEMINI_API_KEY or GOOGLE_API_KEY"
                    f" environment variable ({exc})"
                ) from exc
        return self._client

    def build_request(
        self, system: str, images: Sequence[bytes], text: str, max_output_tokens: int
    ) -> dict[str, Any]:
        parts = [types.Part.from_bytes(data=image, mime_type="image/jpeg") for image in images]
        parts.append(types.Part.from_text(text=text))
        config = types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=max_output_tokens,
            thinking_config=self._thinking,
        )
        return {
            "model": self.model,
            "contents": [types.Content(role="user", parts=parts)],
            "config": config,
        }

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
            response = await client.models.generate_content(**request)
        except Exception as exc:  # APIError, plus transport errors the SDK doesn't wrap
            raise ProviderError(f"Gemini request failed ({self.model}): {exc!r}") from exc
        return (response.text or "").strip()
