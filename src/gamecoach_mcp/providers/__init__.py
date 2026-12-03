"""Vision model providers. Use create_model() to build one from config."""

from __future__ import annotations

from .base import ProviderError, VisionModel

__all__ = ["ProviderError", "VisionModel", "create_model"]


def create_model(provider: str, model: str | None = None, effort: str | None = None) -> VisionModel:
    """Build a VisionModel; model=None picks the provider's DEFAULT_MODEL. Provider SDKs are imported lazily so unused ones need not be installed."""
    if provider == "anthropic":
        from .anthropic_provider import AnthropicModel

        return AnthropicModel(model=model, effort=effort)
    if provider == "openai":
        from .openai_provider import OpenAIModel

        return OpenAIModel(model=model, effort=effort)
    if provider == "gemini":
        from .gemini_provider import GeminiModel

        return GeminiModel(model=model, effort=effort)
    if provider == "fake":
        from .fake_provider import FakeModel

        return FakeModel(model=model, effort=effort)
    raise ValueError(f"unknown provider {provider!r}; expected anthropic, openai, gemini or fake")
