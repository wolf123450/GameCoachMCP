"""Anthropic Claude adapter for the VisionModel protocol."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from typing import Any

import anthropic

from .base import ProviderError

DEFAULT_MODEL = "claude-opus-5-5"

FALLBACK_BETA = "server-side-fallback-2026-07-01"
"""Beta header for server-side refusal fallbacks (needed for the ``fallbacks="default"`` form)."""

TIMEOUT_SECONDS = 15.0
"""A late comment is useless, so fail fast instead of the SDK's 10-minute default."""

MAX_RETRIES = 1


class AnthropicModel:
    """One Messages API call per comment: JPEG frames (oldest first), then the text prompt."""

    def __init__(
        self,
        model: str | None = None,
        effort: str | None = "low",
        client: Any | None = None,
    ) -> None:
        self.model = model or DEFAULT_MODEL
        self.effort = effort
        self.name = f"anthropic:{self.model}"
        # Default credential resolution (env var, auth token, `ant auth login` profile, ...).
        # Constructing the client makes no network call.
        self._client = client or anthropic.AsyncAnthropic(
            timeout=TIMEOUT_SECONDS, max_retries=MAX_RETRIES
        )

    def build_request(
        self, system: str, images: Sequence[bytes], text: str, max_output_tokens: int
    ) -> dict[str, Any]:
        content: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(img).decode("ascii"),
                },
            }
            for img in images
        ]
        content.append({"type": "text", "text": text})
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_output_tokens,
            # Identical every call, so cache it. (No `thinking` param: it is always on for
            # Opus 5.5 and a disabled config is rejected; effort is the speed control.)
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": content}],
            # Server-side refusal fallback: on a policy decline the API reruns the request on
            # the model's default fallback inside the same call.
            "betas": [FALLBACK_BETA],
            "fallbacks": "default",
        }
        if self.effort is not None:
            request["output_config"] = {"effort": self.effort}
        return request

    async def complete(
        self,
        system: str,
        images: Sequence[bytes],
        text: str,
        max_output_tokens: int,
    ) -> str:
        request = self.build_request(system, images, text, max_output_tokens)
        try:
            response = await self._client.beta.messages.create(**request)
        except anthropic.AuthenticationError as e:
            raise ProviderError(f"anthropic: authentication failed: {e.message}") from e
        except anthropic.PermissionDeniedError as e:
            raise ProviderError(f"anthropic: permission denied: {e.message}") from e
        except anthropic.NotFoundError as e:
            raise ProviderError(f"anthropic: model {self.model!r} not found: {e.message}") from e
        except anthropic.BadRequestError as e:
            raise ProviderError(f"anthropic: bad request: {e.message}") from e
        except anthropic.RateLimitError as e:
            raise ProviderError(f"anthropic: rate limited: {e.message}") from e
        except anthropic.APIStatusError as e:
            raise ProviderError(f"anthropic: API error {e.status_code}: {e.message}") from e
        except anthropic.APITimeoutError as e:
            raise ProviderError(f"anthropic: timed out after {TIMEOUT_SECONDS:.0f}s") from e
        except anthropic.APIConnectionError as e:
            raise ProviderError(f"anthropic: connection error: {e}") from e
        except anthropic.AnthropicError as e:
            raise ProviderError(f"anthropic: {e}") from e

        if response.stop_reason == "refusal":
            return ""  # the whole fallback chain declined: stay quiet
        return "".join(
            block.text for block in response.content if getattr(block, "type", None) == "text"
        )
