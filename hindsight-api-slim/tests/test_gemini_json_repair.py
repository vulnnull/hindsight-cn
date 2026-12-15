"""Gemini repairs a small JSON slip in a finished reply, never in one cut at MAX_TOKENS (#7231)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import BaseModel

pytest.importorskip("google.genai")

from google.genai import types as genai_types  # noqa: E402


class _Facts(BaseModel):
    facts: list[str]


def _make_gemini_provider():
    with patch("google.genai.Client") as mock_client_cls:
        mock_client_cls.return_value = MagicMock()
        from hindsight_api.engine.providers.gemini_llm import GeminiLLM

        provider = GeminiLLM(provider="gemini", api_key="fake-api-key", base_url="", model="gemini-2.5-flash")
        provider._client = MagicMock()
        return provider


def _reply(text: str, finish_reason: genai_types.FinishReason):
    return SimpleNamespace(
        text=text,
        candidates=[SimpleNamespace(finish_reason=finish_reason, content=None)],
        prompt_feedback=None,
        usage_metadata=None,
    )


@pytest.mark.asyncio
async def test_a_trailing_comma_is_repaired_without_a_retry():
    provider = _make_gemini_provider()
    generate = AsyncMock(return_value=_reply('{"facts": ["alpha",]}', genai_types.FinishReason.STOP))
    provider._client.aio.models.generate_content = generate

    with patch("hindsight_api.engine.providers.gemini_llm.get_metrics_collector"):
        result = await provider.call(
            messages=[{"role": "user", "content": "hi"}], response_format=_Facts, max_retries=2, initial_backoff=0
        )

    assert result.content == _Facts(facts=["alpha"])
    assert generate.call_count == 1


@pytest.mark.asyncio
async def test_a_reply_cut_at_max_tokens_is_not_repaired():
    """Repair would close the cut list and hand back ``["alpha", "be"]`` as the whole answer."""
    provider = _make_gemini_provider()
    generate = AsyncMock(return_value=_reply('{"facts": ["alpha", "be', genai_types.FinishReason.MAX_TOKENS))
    provider._client.aio.models.generate_content = generate

    with patch("hindsight_api.engine.providers.gemini_llm.get_metrics_collector"):
        with pytest.raises(json.JSONDecodeError):
            await provider.call(
                messages=[{"role": "user", "content": "hi"}], response_format=_Facts, max_retries=0, initial_backoff=0
            )
