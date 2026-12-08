"""Ollama native /api/chat takes images as a sibling ``images`` list, not content parts (#6353)."""

import json

import pytest
from pydantic import BaseModel

from hindsight_api.engine.providers.openai_compatible_llm import OpenAICompatibleLLM, _to_ollama_messages
from tests.ollama_stub import chat_body, ollama_stub


class _Out(BaseModel):
    summary: str


@pytest.mark.asyncio
async def test_multimodal_message_is_sent_in_ollama_native_shape():
    messages = [
        {"role": "system", "content": "extract facts"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "click the button shown:"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGVsbG8="}},
                {"type": "text", "text": "then save"},
            ],
        },
    ]
    async with ollama_stub(chat_body(json.dumps({"summary": "ok"}))) as stub:
        llm = OpenAICompatibleLLM(provider="ollama", api_key="", base_url=stub.openai_base_url, model="llava")
        await llm._call_ollama_native(
            messages=messages,
            response_format=_Out,
            max_completion_tokens=64,
            temperature=0.0,
            max_retries=0,
            initial_backoff=0.1,
            max_backoff=0.1,
            skip_validation=True,
        )
        await llm.cleanup()

    sent = stub.requests[0].json["messages"]
    assert sent[0] == {"role": "system", "content": "extract facts"}
    assert sent[1] == {
        "role": "user",
        "content": "click the button shown:\n\nthen save",
        "images": ["aGVsbG8="],
    }


@pytest.mark.parametrize(
    ("part", "error"),
    [
        (
            {"type": "file", "file": {"file_data": "data:application/pdf;base64,JVBERi0=", "filename": "spec.pdf"}},
            r"Ollama cannot read 'file' attachments \(spec\.pdf\)",
        ),
        ({"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}, "base64 data URIs"),
    ],
)
def test_parts_ollama_cannot_carry_fail_clearly(part, error):
    """A PDF or a URL image has no Ollama field: fail loudly rather than retain without it."""
    with pytest.raises(ValueError, match=error):
        _to_ollama_messages([{"role": "user", "content": [{"type": "text", "text": "see"}, part]}])


def test_string_messages_pass_through_unchanged():
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    assert _to_ollama_messages(messages) == messages
