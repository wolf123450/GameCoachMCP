from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from google.genai import errors, types

from gamecoach_mcp.providers import ProviderError, create_model, gemini_provider
from gamecoach_mcp.providers.gemini_provider import DEFAULT_MODEL, GeminiModel

FRAMES = [b"\xff\xd8first", b"\xff\xd8second"]


def fake_client(result=None, error=None):
    generate = AsyncMock(return_value=result, side_effect=error)
    return SimpleNamespace(models=SimpleNamespace(generate_content=generate)), generate


def reply(*texts, thought=None):
    parts = [types.Part(text=t) for t in texts]
    if thought:
        parts.insert(0, types.Part(text=thought, thought=True))
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts))]
    )


async def test_request_shape_and_reply():
    client, generate = fake_client(reply(" Clutch round! ", thought="thinking..."))
    model = GeminiModel(model="gemini-3.8-flash", effort="low", client=client)

    out = await model.complete("be brief", FRAMES, "what happened?", 60)

    assert out == "Clutch round!"
    kwargs = generate.await_args.kwargs
    assert kwargs["model"] == "gemini-3.8-flash"
    config = kwargs["config"]
    assert config.system_instruction == "be brief"
    assert config.max_output_tokens == 60
    assert config.thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert config.thinking_config.thinking_budget is None
    [content] = kwargs["contents"]
    assert content.role == "user"
    *images, last = content.parts
    assert last.text == "what happened?"
    assert [p.inline_data.mime_type for p in images] == ["image/jpeg", "image/jpeg"]
    assert [p.inline_data.data for p in images] == FRAMES  # oldest first


@pytest.mark.parametrize(
    ("model", "effort", "level", "budget"),
    [
        ("gemini-3.8-flash", None, None, None),
        ("gemini-3.8-flash", "HIGH", types.ThinkingLevel.HIGH, None),
        ("gemini-3.5-flash-lite", "minimal", types.ThinkingLevel.MINIMAL, None),
        ("gemini-4-argon", "max", types.ThinkingLevel.XHIGH, None),
        ("gemini-flash-latest", "medium", types.ThinkingLevel.MEDIUM, None),
        ("gemini-3.8-flash", "bogus", None, None),
        ("gemini-2.5-flash", "low", None, 1024),
        ("gemini-2.5-flash", "none", None, 0),
        ("gemini-2.5-pro", "none", None, None),
        ("gemini-2.0-flash", "low", None, None),
    ],
)
async def test_effort_mapping(model, effort, level, budget):
    client, generate = fake_client(reply("ok"))
    await GeminiModel(model=model, effort=effort, client=client).complete("s", [], "t", 10)
    thinking = generate.await_args.kwargs["config"].thinking_config
    if level is None and budget is None:
        assert thinking is None
    else:
        assert thinking.thinking_level == level
        assert thinking.thinking_budget == budget


def test_defaults_and_name():
    model = create_model("gemini")
    assert isinstance(model, GeminiModel)
    assert model.model == DEFAULT_MODEL
    assert model.name == f"gemini:{DEFAULT_MODEL}"
    assert create_model("gemini", model="gemini-3.7-flash").name == "gemini:gemini-3.7-flash"


@pytest.mark.parametrize(
    "response",
    [
        types.GenerateContentResponse(candidates=[]),  # blocked prompt: no candidates
        types.GenerateContentResponse(
            candidates=[types.Candidate(finish_reason=types.FinishReason.SAFETY)]
        ),
        reply(thought="only thoughts, no answer"),
    ],
)
async def test_blocked_or_empty_reply_returns_empty_string(response):
    client, _ = fake_client(response)
    assert await GeminiModel(client=client).complete("s", FRAMES, "t", 10) == ""


async def test_sdk_error_is_wrapped():
    error = errors.ClientError(429, {"error": {"code": 429, "message": "quota", "status": "x"}})
    client, _ = fake_client(error=error)
    with pytest.raises(ProviderError, match="Gemini request failed"):
        await GeminiModel(client=client).complete("s", FRAMES, "t", 10)


async def test_transport_error_is_wrapped():
    client, _ = fake_client(error=TimeoutError("read timeout"))
    with pytest.raises(ProviderError, match="Gemini request failed"):
        await GeminiModel(client=client).complete("s", FRAMES, "t", 10)


async def test_missing_key_raises_provider_error_at_call_time(monkeypatch):
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
                "GOOGLE_GENAI_USE_ENTERPRISE", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION"):
        monkeypatch.delenv(var, raising=False)
    model = GeminiModel()  # no error, no network at construction
    with pytest.raises(ProviderError, match="GEMINI_API_KEY"):
        await model.complete("s", FRAMES, "t", 10)


async def test_client_built_lazily_with_timeout_and_one_retry(monkeypatch):
    calls = []
    client, generate = fake_client(reply("hi"))

    def factory(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(aio=client)

    monkeypatch.setattr(gemini_provider.genai, "Client", factory)
    model = GeminiModel()
    assert calls == []
    assert await model.complete("s", [], "t", 10) == "hi"
    await model.complete("s", [], "t", 10)
    [call] = calls
    options = call["http_options"]
    assert options.timeout == 15_000
    assert options.retry_options.attempts == 2
    assert generate.await_count == 2
