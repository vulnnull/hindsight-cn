"""With HINDSIGHT_API_LLM_TRACE_DETAIL=metadata, request history keeps usage but no content.

Operators who must not store prompts could only turn tracing off, and lose usage and
timing history with it (#7350). In metadata mode every row still carries the model,
call kind, status, tokens and timing, and stays linked to its document and operation,
so the usage stats keep counting — but no prompt, reply or request details are stored.

The setting is server-wide, so the story runs its own server, in its own schema so that
server's worker claims only this story's work.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from hindsight_client import Hindsight
from hindsight_client_api.api.llm_traces_api import LLMTracesApi

from hindsight_system_tests import wait_until_settled
from hindsight_system_tests.payloads import consolidation, extracted, fact
from hindsight_system_tests.server import HindsightServer, start_hindsight_server

from .conftest import BANK_PREFIX

pytestmark = pytest.mark.asyncio

SCHEMA = "systest_metadata_only_traces"


@pytest.fixture
def server(stub_server, tmp_path: Path) -> Iterator[HindsightServer]:
    started = start_hindsight_server(
        stub_url=stub_server.url,
        log_path=tmp_path / "server.log",
        extra_env={"HINDSIGHT_API_DATABASE_SCHEMA": SCHEMA, "HINDSIGHT_API_LLM_TRACE_DETAIL": "metadata"},
    )
    yield started
    started.stop()


async def test_metadata_only_history_keeps_usage_without_content(server: HindsightServer, llm):
    bank = f"{BANK_PREFIX}{uuid.uuid4().hex[:12]}"
    query = "Where does Alice live?"
    llm.on_step("extract_facts").returns(extracted(fact("Alice lives in Lisbon")))
    llm.on_step("consolidate").returns(consolidation())

    client = Hindsight(base_url=server.url)
    try:
        queued = await client.aretain(
            bank_id=bank, content="Alice lives in Lisbon.", document_id="alice", retain_async=True
        )
        await wait_until_settled(client, bank)
        await client.arecall(bank_id=bank, query=query)

        traces = LLMTracesApi(client._api_client)
        # Rows are buffered and written in batches; poll the public read endpoint.
        for _ in range(50):
            rows = (await traces.list_llm_requests(bank, limit=500)).items
            extract = next((r for r in rows if r.scope == "retain_extract_facts"), None)
            embed = next((r for r in rows if r.scope == "embedding_query" and r.operation == "recall"), None)
            if extract is not None and embed is not None:
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError(f"missing traces: {[(r.scope, r.operation) for r in rows]}")

        # No row stores what the model was sent or answered, or the request's parameters.
        assert [(r.scope, r.input, r.output, r.error) for r in rows if r.input or r.output or r.error] == []
        assert [r.scope for r in rows if "request" in r.llm_info or "tool_calls" in r.llm_info] == []

        # What usage history needs is still there.
        assert (embed.provider, embed.status) == ("openai", "success")
        assert embed.input_tokens == len(query.split())
        assert embed.duration_ms is not None and embed.llm_info["input_count"] == 1
        assert extract.model and extract.status == "success" and extract.input_tokens

        # And the rows stay linked to their document and operation.
        assert extract.metadata["document_id"] == "alice"
        by_operation = await traces.list_llm_requests(bank, operation_id=queued.operation_id)
        assert extract.id in {r.id for r in by_operation.items}

        # The usage stats count every call and its tokens. Background embeddings can still
        # land after the list above, so compare a list and a stats read taken together.
        for _ in range(50):
            rows = (await traces.list_llm_requests(bank, limit=500)).items
            buckets = (await traces.llm_request_stats(bank)).buckets
            calls, tokens = sum(b.total for b in buckets), sum(b.tokens.total for b in buckets)
            if (calls, tokens) == (len(rows), sum(r.total_tokens or 0 for r in rows)):
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError(f"stats count {calls} calls / {tokens} tokens, history has {len(rows)} rows")
        assert tokens > 0

        await client.banks.delete_bank(bank)
    finally:
        await client.aclose()
