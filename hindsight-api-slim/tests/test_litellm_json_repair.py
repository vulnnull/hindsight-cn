"""
Malformed-JSON recovery on the LiteLLM provider parse path (#2547/#2544).

When a structured-output response is malformed JSON (``json.loads`` cannot parse
it at all — trailing commas, unterminated strings, invalid ``\\escape``), the
provider repairs it before paying for a retry (#7231; until then the repair
waited for the retry budget to run out). Output the repair cannot save still
gets its fresh generation, and fails loudly once the ladder is spent.
"""

from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel

from hindsight_api.engine.providers.litellm_llm import LiteLLMLLM


class _Facts(BaseModel):
    a: int


def _make_provider() -> LiteLLMLLM:
    return LiteLLMLLM(
        provider="litellm",
        api_key="unused",
        base_url="http://localhost:0/v1",
        model="litellm_proxy/test-model",
    )


def _make_response(content: str) -> MagicMock:
    response = MagicMock()
    response.usage = None
    response.model = "test-model"
    choice = MagicMock()
    choice.message.content = content
    choice.finish_reason = "stop"
    response.choices = [choice]
    return response


async def test_a_trailing_comma_is_repaired_without_a_retry(monkeypatch):
    """#7231: the slip is repaired on the first reply and still validated, not re-rolled."""
    provider = _make_provider()
    calls = 0

    async def _fake(**kwargs):
        nonlocal calls
        calls += 1
        return _make_response('{"a": 1,}')

    monkeypatch.setattr(provider, "_acompletion", _fake)

    result = (
        await provider.call(
            messages=[{"role": "user", "content": "hi"}],
            response_format=_Facts,
            max_retries=1,
            initial_backoff=0.01,
            max_backoff=0.01,
        )
    ).content

    assert calls == 1
    assert result == _Facts(a=1)


async def test_unrecoverable_reply_gets_a_fresh_generation(monkeypatch):
    """A reply the repair cannot save is retried, and the valid re-roll wins."""
    provider = _make_provider()
    responses = [_make_response("not json at all !!!"), _make_response('{"a": 2}')]

    async def _fake(**kwargs):
        return responses.pop(0)

    monkeypatch.setattr(provider, "_acompletion", _fake)

    result = (
        await provider.call(
            messages=[{"role": "user", "content": "hi"}],
            response_format=_Facts,
            skip_validation=True,
            max_retries=1,
            initial_backoff=0.01,
            max_backoff=0.01,
        )
    ).content

    assert result == {"a": 2}


async def test_unrecoverable_json_raises_after_retries(monkeypatch):
    """Garbage that repair cannot rescue still fails loudly through the ladder."""
    import json

    provider = _make_provider()
    calls = 0

    async def _fake(**kwargs):
        nonlocal calls
        calls += 1
        return _make_response("not json at all !!!")

    monkeypatch.setattr(provider, "_acompletion", _fake)

    with pytest.raises(json.JSONDecodeError):
        await provider.call(
            messages=[{"role": "user", "content": "hi"}],
            response_format=_Facts,
            skip_validation=True,
            max_retries=1,
            initial_backoff=0.01,
            max_backoff=0.01,
        )

    assert calls == 2


async def test_fence_marker_inside_a_json_value_is_kept(monkeypatch):
    """A ``` inside a string value must not cut the payload short (#4819)."""
    provider = _make_provider()
    calls = 0

    async def _fake(**kwargs):
        nonlocal calls
        calls += 1
        return _make_response('```json\n{"a": 1, "note": "wrap it in ```json fences"}\n```')

    monkeypatch.setattr(provider, "_acompletion", _fake)

    result = (
        await provider.call(
            messages=[{"role": "user", "content": "hi"}],
            response_format=_Facts,
            skip_validation=True,
            max_retries=1,
            initial_backoff=0.01,
            max_backoff=0.01,
        )
    ).content

    # Parsed on the first attempt. The old split cut the payload short, so the call
    # only survived by burning a retry and falling through to json_repair.
    assert calls == 1
    assert result == {"a": 1, "note": "wrap it in ```json fences"}


async def test_schema_format_is_sent_as_the_json_schema_and_returned_as_the_dict(monkeypatch):
    """A tool turn's schema (``tools_via_schema.schema_format``) goes out as ``response_format``, unchanged."""
    from hindsight_api.engine.llm_interface import LLMToolChoice
    from hindsight_api.engine.providers import tools_via_schema

    tools = [
        {
            "type": "function",
            "function": {
                "name": "recall",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            },
        }
    ]
    held = tools_via_schema.response_schema(tools, LLMToolChoice.named("recall"))
    provider = _make_provider()
    sent: dict = {}

    async def _fake(**kwargs):
        sent.update(kwargs)
        return _make_response('{"query": "rome"}')

    monkeypatch.setattr(provider, "_acompletion", _fake)

    result = await provider.call(
        messages=[{"role": "user", "content": "hi"}],
        response_format=tools_via_schema.schema_format(held),
        strict_schema=True,
        skip_validation=True,
        max_retries=0,
    )

    assert result.content == {"query": "rome"}
    assert sent["response_format"]["json_schema"]["name"] == "recall"
    assert sent["response_format"]["json_schema"]["schema"] == held.schema
    assert "tools" not in sent and "tool_choice" not in sent
