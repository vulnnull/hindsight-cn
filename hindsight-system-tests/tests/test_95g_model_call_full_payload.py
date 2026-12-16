"""The request history lists a preview of each call; one call is read in full by id.

A page of the history can hold hundreds of calls, each with a prompt of tens of KB, so
the list returns only the first 2000 characters of a long input or output (#7433). The
whole prompt is still there: retain a fact, find its extraction call in the list, and
reading that call by id must give back the full prompt with the retained text in it —
while the same id read through another bank is not found.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid

import pytest
from hindsight_client_api.api.llm_traces_api import LLMTracesApi
from hindsight_client_api.exceptions import NotFoundException

from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

CONTENT = "Alice lives in Lisbon and keeps a red bicycle named Rocinante."


async def test_list_shows_a_preview_and_get_returns_the_full_call(client, llm, bank_id, settled):
    llm.on_step("extract_facts").returns(extracted(fact("Alice lives in Lisbon")))
    llm.on_step("consolidate").returns(consolidation())

    await client.aretain(bank_id=bank_id, content=CONTENT)
    await settled(bank_id)

    traces = LLMTracesApi(client._api_client)
    # Rows are buffered and written in batches; poll the public read endpoint.
    for _ in range(50):
        rows = (await traces.list_llm_requests(bank_id, operation="retain", call_type="llm", limit=500)).items
        extraction = next((r for r in rows if isinstance(r.input, dict) and r.input.get("_truncated")), None)
        if extraction is not None:
            break
        await asyncio.sleep(0.1)
    else:
        raise AssertionError(f"no previewed retain call: {[(r.scope, type(r.input)) for r in rows]}")

    # The list carries only the head of the prompt: at most 2000 bytes, cut on a
    # character boundary (a character split by the cut is dropped).
    assert 1990 <= len(extraction.input["preview"].encode()) <= 2000
    assert extraction.input["_original_bytes"] > 2000

    full = await traces.get_llm_request(bank_id, extraction.id)
    assert full.id == extraction.id and full.scope == extraction.scope
    assert isinstance(full.input, list), "the full prompt is the message list"
    assert any(CONTENT in str(message.get("content")) for message in full.input)

    other_bank = f"{bank_id}-other-{uuid.uuid4().hex[:6]}"
    await client.acreate_bank(bank_id=other_bank, name="Other")
    try:
        with pytest.raises(NotFoundException):
            await traces.get_llm_request(other_bank, extraction.id)
        with pytest.raises(NotFoundException):
            await traces.get_llm_request(bank_id, str(uuid.uuid4()))
    finally:
        with contextlib.suppress(Exception):
            await client.adelete_bank(other_bank)
