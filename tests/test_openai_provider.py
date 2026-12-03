import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import openai
import pytest

from gamecoach_mcp.providers import ProviderError, create_model, openai_provider
from gamecoach_mcp.providers.openai_provider import DEFAULT_MODEL, OpenAIModel

FRAMES = [b"\xff\xd8first", b"\xff\xd8second"]


def fake_client(result=None, error=None):
    create = AsyncMock(return_value=result, side_effect=error)
    return SimpleNamespace(responses=SimpleNamespace(create=create)), create


def reply(text):
    return SimpleNamespace(output_text=text)


async def test_request_shape_and_reply():
    client, create = fake_client(reply("  Nice flick!  "))
    model = OpenAIModel(model="gpt-6-luna", effort="low", client=client)

    out = await model.complete("be brief", FRAMES, "what happened?", 60)

    assert out == "Nice flick!"
    create.assert_awaited_once()
    kwargs = create.await_args.kwargs
    assert kwargs["model"] == "gpt-6-luna"
    assert kwargs["instructions"] == "be brief"
    assert kwargs["max_output_tokens"] == 60
    assert kwargs["reasoning"] == {"effort": "low"}
    assert kwargs["store"] is False
    [message] = kwargs["input"]
    assert message["role"] == "user"
    *images, last = message["content"]
    assert last == {"type": "input_text", "text": "what happened?"}
    assert [part["type"] for part in images] == ["input_image", "input_image"]
    for part, frame in zip(images, FRAMES, strict=True):  # oldest first
        prefix = "data:image/jpeg;base64,"
        assert part["image_url"].startswith(prefix)
        assert base64.b64decode(part["image_url"][len(prefix) :]) == frame


@pytest.mark.parametrize(
    ("model", "effort", "expected"),
    [
        ("gpt-6-luna", None, None),
        ("gpt-6-luna", "HIGH", "high"),
        ("gpt-5.4-mini", "medium", "medium"),
        ("o4-mini", "minimal", "minimal"),
        ("gpt-6-luna", "bogus", None),
        ("gpt-4o", "low", None),
        ("gpt-5-chat-latest", "low", None),
    ],
)
async def test_effort_mapping(model, effort, expected):
    client, create = fake_client(reply("ok"))
    await OpenAIModel(model=model, effort=effort, client=client).complete("s", [], "t", 10)
    kwargs = create.await_args.kwargs
    if expected is None:
        assert "reasoning" not in kwargs
    else:
        assert kwargs["reasoning"] == {"effort": expected}


def test_defaults_and_name():
    model = create_model("openai")
    assert isinstance(model, OpenAIModel)
    assert model.model == DEFAULT_MODEL
    assert model.name == f"openai:{DEFAULT_MODEL}"
    assert create_model("openai", model="gpt-5.4-mini").name == "openai:gpt-5.4-mini"


async def test_empty_reply_returns_empty_string():
    client, _ = fake_client(reply(""))
    assert await OpenAIModel(client=client).complete("s", FRAMES, "t", 10) == ""


async def test_sdk_error_is_wrapped():
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    client, _ = fake_client(error=openai.APITimeoutError(request=request))
    with pytest.raises(ProviderError, match="OpenAI request failed"):
        await OpenAIModel(client=client).complete("s", FRAMES, "t", 10)


async def test_missing_key_raises_provider_error_at_call_time(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_ADMIN_KEY", raising=False)
    model = OpenAIModel()  # no error, no network at construction
    with pytest.raises(ProviderError, match="OPENAI_API_KEY"):
        await model.complete("s", FRAMES, "t", 10)


async def test_client_built_lazily_with_timeout_and_one_retry(monkeypatch):
    calls = []
    client, create = fake_client(reply("hi"))

    def factory(**kwargs):
        calls.append(kwargs)
        return client

    monkeypatch.setattr(openai_provider.openai, "AsyncOpenAI", factory)
    model = OpenAIModel()
    assert calls == []
    assert await model.complete("s", [], "t", 10) == "hi"
    await model.complete("s", [], "t", 10)
    assert calls == [{"timeout": 15.0, "max_retries": 1}]
    assert create.await_count == 2
