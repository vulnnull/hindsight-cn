"""A deadlock in a retain's write step re-runs the write, not the LLM extraction (#7218).

PostgreSQL rolls back only the write transaction of a deadlock victim; the extracted
facts and their embeddings are still valid. The write step must run again in the same
task with them, instead of failing the task so the worker's retry pays for extraction
again. The deadlock is injected once, right before the facts are inserted, after the
document and its chunks were already written in the same (rolled-back) transaction.
"""

import uuid
from typing import Any

import pytest
from asyncpg.exceptions import DeadlockDetectedError

from hindsight_api import RequestContext
from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.engine.retain import fact_extraction, orchestrator


def _count_extractions(monkeypatch) -> list[int]:
    calls = [0]
    real = fact_extraction.extract_facts_from_contents

    async def counting(*args, **kwargs):
        calls[0] += 1
        return await real(*args, **kwargs)

    monkeypatch.setattr(fact_extraction, "extract_facts_from_contents", counting)
    return calls


def _deadlock_once(monkeypatch) -> list[int]:
    calls = [0]
    real = orchestrator._insert_facts_and_links

    async def flaky(*args, **kwargs):
        calls[0] += 1
        if calls[0] == 1:
            raise DeadlockDetectedError("deadlock detected")
        return await real(*args, **kwargs)

    monkeypatch.setattr(orchestrator, "_insert_facts_and_links", flaky)
    return calls


async def _stored(
    memory: MemoryEngine, bank_id: str, document_id: str, request_context: RequestContext
) -> dict[str, Any]:
    doc = await memory.get_document(document_id, bank_id, request_context=request_context)
    assert doc is not None, "the retried write must still store the document"
    return doc


@pytest.mark.asyncio
async def test_new_document_write_deadlock_reuses_extraction(
    memory: MemoryEngine, request_context: RequestContext, monkeypatch
):
    bank_id = f"test-7218-{uuid.uuid4().hex[:8]}"
    body = "Alice moved to Berlin in 2021. She works at Acme as a data engineer."
    extractions = _count_extractions(monkeypatch)
    writes = _deadlock_once(monkeypatch)
    try:
        await memory.retain_async(bank_id=bank_id, content=body, document_id="doc", request_context=request_context)
        assert writes[0] == 2, "the write step should run again after the deadlock"
        assert extractions[0] == 1, "the retry must reuse the facts already extracted"
        doc = await _stored(memory, bank_id, "doc", request_context)
        assert doc["original_text"] == body, "the retried write must still track the document with its full text"
        assert doc["memory_unit_count"] >= 1
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
async def test_changed_document_write_deadlock_reuses_extraction(
    memory: MemoryEngine, request_context: RequestContext, monkeypatch
):
    bank_id = f"test-7218-{uuid.uuid4().hex[:8]}"
    first = "Alice moved to Berlin in 2021.\n\nShe works at Acme as a data engineer."
    second = first + "\n\nIn 2024 she joined Globex as a staff engineer."
    try:
        await memory.retain_async(bank_id=bank_id, content=first, document_id="doc", request_context=request_context)
        extractions = _count_extractions(monkeypatch)
        writes = _deadlock_once(monkeypatch)
        await memory.retain_async(bank_id=bank_id, content=second, document_id="doc", request_context=request_context)
        assert writes[0] == 2, "the write step should run again after the deadlock"
        assert extractions[0] == 1, "the retry must reuse the facts already extracted"
        doc = await _stored(memory, bank_id, "doc", request_context)
        assert doc["original_text"] == second
        assert doc["memory_unit_count"] >= 1
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
