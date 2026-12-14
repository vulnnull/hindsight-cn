"""Regression test for #6564: Codex sends the system prompt where the backend caches it.

The ChatGPT Codex backend does not reuse the ``instructions`` field as a cached prefix
once the input after it changes, so every call of a consolidation or retain run paid for
its whole system prompt again. The same text as the first input message, with role
``developer``, is cached.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hindsight_api.engine.providers.codex_llm import CodexLLM, _CodexStreamReply
from tests.codex_stream_stub import stub_codex_stream


def build_llm() -> CodexLLM:
    with (
        patch.object(CodexLLM, "_load_codex_auth", return_value=("token", "account")),
        patch.object(CodexLLM, "_load_codex_refresh_token", return_value=None),
    ):
        return CodexLLM(
            provider="openai-codex",
            api_key="ignored",
            base_url="https://chatgpt.com/backend-api",
            model="gpt-5.6-luna",
        )


async def _sent_payload(messages: list[dict[str, str]]) -> dict:
    llm = build_llm()
    response = MagicMock(status_code=200)
    with (
        stub_codex_stream(llm, response) as mock_stream,
        patch.object(
            llm, "_parse_sse_stream", new_callable=AsyncMock, return_value=_CodexStreamReply(text="ok", usage=None)
        ),
    ):
        await llm.call(messages=messages, max_retries=0)
    return mock_stream.call_args.kwargs["json"]


@pytest.mark.asyncio
async def test_system_prompt_is_the_first_developer_message() -> None:
    payload = await _sent_payload(
        [
            {"role": "system", "content": "rule one"},
            {"role": "system", "content": "rule two"},
            {"role": "user", "content": "hello"},
        ]
    )

    assert payload["instructions"] == ""
    assert payload["input"] == [
        {"type": "message", "role": "developer", "content": "rule one\n\nrule two"},
        {"type": "message", "role": "user", "content": "hello"},
    ]


@pytest.mark.asyncio
async def test_no_system_prompt_sends_no_developer_message() -> None:
    payload = await _sent_payload([{"role": "user", "content": "hello"}])

    assert payload["instructions"] == ""
    assert payload["input"] == [{"type": "message", "role": "user", "content": "hello"}]
