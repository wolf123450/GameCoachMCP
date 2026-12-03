import base64
from types import SimpleNamespace

import anthropic
import httpx2 as httpx
import pytest

from gamecoach_mcp.providers.anthropic_provider import (
    DEFAULT_MODEL,
    FALLBACK_BETA,
    AnthropicModel,
)
from gamecoach_mcp.providers.base import ProviderError


class FakeMessages:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def make_client(messages: FakeMessages):
    return SimpleNamespace(beta=SimpleNamespace(messages=messages))


def response(*blocks, stop_reason="end_turn"):
    return SimpleNamespace(content=list(blocks), stop_reason=stop_reason)


def text(t):
    return SimpleNamespace(type="text", text=t)


def test_defaults_and_name():
    m = AnthropicModel(model=None, effort=None, client=make_client(FakeMessages()))
    assert m.model == DEFAULT_MODEL == "claude-opus-5-5"
    assert m.name == "anthropic:claude-opus-5-5"


def test_real_client_constructed_without_network(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    m = AnthropicModel()
    assert m._client.max_retries == 1
    assert m._client.timeout == 15.0


async def test_request_shape():
    msgs = FakeMessages(response(text("Nice "), text("shot!")))
    m = AnthropicModel(model="claude-opus-5-5", effort="low", client=make_client(msgs))
    out = await m.complete("SYS", [b"one", b"two"], "what now?", 123)
    assert out == "Nice shot!"
    (req,) = msgs.calls
    assert req["model"] == "claude-opus-5-5"
    assert req["max_tokens"] == 123
    assert req["system"] == [
        {"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}
    ]
    assert req["output_config"] == {"effort": "low"}
    assert req["fallbacks"] == "default"
    assert req["betas"] == [FALLBACK_BETA]
    assert "thinking" not in req
    (msg,) = req["messages"]
    assert msg["role"] == "user"
    content = msg["content"]
    assert [b["type"] for b in content] == ["image", "image", "text"]
    for block, raw in zip(content[:2], [b"one", b"two"], strict=True):
        assert block["source"]["type"] == "base64"
        assert block["source"]["media_type"] == "image/jpeg"
        assert base64.b64decode(block["source"]["data"]) == raw
    assert content[2] == {"type": "text", "text": "what now?"}


async def test_effort_none_is_omitted():
    msgs = FakeMessages(response(text("hi")))
    m = AnthropicModel(effort=None, client=make_client(msgs))
    await m.complete("S", [b"x"], "t", 10)
    assert "output_config" not in msgs.calls[0]


async def test_non_text_blocks_ignored():
    thinking = SimpleNamespace(type="thinking", thinking="")
    msgs = FakeMessages(response(thinking, text("Go left.")))
    m = AnthropicModel(client=make_client(msgs))
    assert await m.complete("S", [b"x"], "t", 10) == "Go left."


async def test_refusal_returns_empty():
    msgs = FakeMessages(response(text("partial"), stop_reason="refusal"))
    m = AnthropicModel(client=make_client(msgs))
    assert await m.complete("S", [b"x"], "t", 10) == ""


async def test_empty_content_returns_empty():
    m = AnthropicModel(client=make_client(FakeMessages(response())))
    assert await m.complete("S", [b"x"], "t", 10) == ""


def _status_error(cls, status):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx.Response(status, request=req)
    return cls("boom", response=resp, body=None)


@pytest.mark.parametrize(
    "error",
    [
        _status_error(anthropic.RateLimitError, 429),
        _status_error(anthropic.BadRequestError, 400),
        _status_error(anthropic.NotFoundError, 404),
        _status_error(anthropic.AuthenticationError, 401),
        _status_error(anthropic.InternalServerError, 500),
        anthropic.APITimeoutError(
            request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        ),
        anthropic.APIConnectionError(
            request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        ),
    ],
)
async def test_errors_wrapped(error):
    m = AnthropicModel(client=make_client(FakeMessages(error=error)))
    with pytest.raises(ProviderError) as exc:
        await m.complete("S", [b"x"], "t", 10)
    assert exc.value.__cause__ is error
