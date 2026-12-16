"""Bulk document delete (#6979): selection filters, dry-run counts and batched execution.

Facts, observations and their consolidation markers are seeded with SQL: the mock LLM cannot
prescribe which observation cites which fact, and the counts under test depend on exactly that.
Every assertion on the outcome reads through the engine API.
"""

import json
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

import hindsight_api.engine.memory_engine as memory_engine_module
from hindsight_api.engine.memories.base import DocumentSelector
from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.engine.response_models import DocumentDeleteCounts
from hindsight_api.models import RequestContext

pytestmark = [pytest.mark.asyncio, pytest.mark.memory_backend_incompatible]


async def _bank(memory: MemoryEngine, request_context: RequestContext) -> str:
    bank_id = f"bulk-del-{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id=bank_id, request_context=request_context)
    return bank_id


async def _document(conn, bank_id: str, doc_id: str, *, tags=None, metadata=None) -> uuid.UUID:
    """A document with one consolidated world fact; returns the fact's id."""
    await conn.execute(
        "INSERT INTO documents(id, bank_id, tags, retain_params) VALUES($1, $2, $3, $4::jsonb)",
        doc_id,
        bank_id,
        tags or [],
        json.dumps({"metadata": metadata}) if metadata else None,
    )
    unit_id = uuid.uuid4()
    await conn.execute(
        "INSERT INTO memory_units(id, bank_id, document_id, text, fact_type, consolidated_at) "
        "VALUES($1, $2, $3, $4, 'world', $5)",
        unit_id,
        bank_id,
        doc_id,
        f"fact of {doc_id}",
        datetime.now(UTC),
    )
    return unit_id


async def _observation(conn, bank_id: str, sources: list[uuid.UUID]) -> None:
    await conn.execute(
        "INSERT INTO memory_units(bank_id, text, fact_type, source_memory_ids) VALUES($1, 'obs', 'observation', $2)",
        bank_id,
        sources,
    )


async def _seed_issue_case(memory: MemoryEngine, bank_id: str) -> None:
    """The issue's acceptance case: X cites A, B and C; Y cites A and C."""
    pool = await memory._get_pool()
    async with pool.acquire() as conn:
        a = await _document(conn, bank_id, "A")
        b = await _document(conn, bank_id, "B")
        c = await _document(conn, bank_id, "C")
        await _observation(conn, bank_id, [a, b, c])
        await _observation(conn, bank_id, [a, c])


async def _total(memory: MemoryEngine, bank_id: str, request_context: RequestContext, **filters) -> int:
    page = await memory.list_memory_units(bank_id, request_context=request_context, **filters)
    return page["total"]


async def _document_ids(memory: MemoryEngine, bank_id: str, request_context: RequestContext) -> list[str]:
    page = await memory.list_documents(bank_id=bank_id, limit=100, request_context=request_context)
    return sorted(d["id"] for d in page["items"])


ISSUE_COUNTS = DocumentDeleteCounts(documents=2, memory_units=2, observations=2, sources_requeued=1)


async def test_dry_run_counts_shared_observations_once_and_changes_nothing(
    memory: MemoryEngine, request_context: RequestContext
):
    bank_id = await _bank(memory, request_context)
    await _seed_issue_case(memory, bank_id)

    counts = await memory.preview_delete_documents(
        bank_id, DocumentSelector(document_ids=["A", "B"]), request_context=request_context
    )

    assert counts == ISSUE_COUNTS
    assert await _document_ids(memory, bank_id, request_context) == ["A", "B", "C"]
    assert await _total(memory, bank_id, request_context, fact_type="world", consolidation_state="done") == 3
    assert await _total(memory, bank_id, request_context, fact_type="observation") == 2


@pytest.mark.parametrize("batch_size", [1, 100])
async def test_delete_reports_the_dry_run_counts_whatever_the_batching(
    memory: MemoryEngine, request_context: RequestContext, monkeypatch, batch_size: int
):
    """A and B in one batch or in two: same totals, and C (not B) is the one fact requeued."""
    monkeypatch.setattr(memory_engine_module, "BULK_DOCUMENT_DELETE_BATCH", batch_size)
    graph_maintenance = AsyncMock(return_value={"operation_id": "x"})
    monkeypatch.setattr(memory, "submit_async_graph_maintenance", graph_maintenance)
    # Stubbed so the requeued fact stays pending for the assertion below (the sync task
    # backend would otherwise consolidate it again before the call returns).
    consolidation = AsyncMock(return_value={"operation_id": "y"})
    monkeypatch.setattr(memory, "submit_async_consolidation", consolidation)
    bank_id = await _bank(memory, request_context)
    await _seed_issue_case(memory, bank_id)

    counts = await memory.delete_documents(
        bank_id, DocumentSelector(document_ids=["A", "B"]), request_context=request_context
    )

    assert counts == ISSUE_COUNTS
    assert await _document_ids(memory, bank_id, request_context) == ["C"]
    assert await _total(memory, bank_id, request_context, fact_type="observation") == 0
    assert await _total(memory, bank_id, request_context, fact_type="world") == 1
    assert await _total(memory, bank_id, request_context, fact_type="world", consolidation_state="pending") == 1
    # One graph maintenance for the whole set, not one per document or per batch.
    assert graph_maintenance.await_count == 1
    assert consolidation.await_count == 1

    # Re-sending is safe: the documents are gone, so nothing is selected or counted.
    assert (
        await memory.delete_documents(
            bank_id, DocumentSelector(document_ids=["A", "B"]), request_context=request_context
        )
        == DocumentDeleteCounts()
    )
    assert graph_maintenance.await_count == 1


async def test_bulk_delete_leaves_the_same_ids_in_another_bank_alone(
    memory: MemoryEngine, request_context: RequestContext, monkeypatch
):
    """Document ids are unique only per bank: deleting "A", "B" (or every "git:" document) in one
    bank must not reach the same ids in another (#3429 is that bug for the single delete)."""
    monkeypatch.setattr(memory, "submit_async_graph_maintenance", AsyncMock(return_value={"operation_id": "x"}))
    monkeypatch.setattr(memory, "submit_async_consolidation", AsyncMock(return_value={"operation_id": "y"}))
    first = await _bank(memory, request_context)
    second = await _bank(memory, request_context)
    await _seed_issue_case(memory, first)
    await _seed_issue_case(memory, second)

    assert (
        await memory.delete_documents(first, DocumentSelector(document_ids=["A", "B"]), request_context=request_context)
        == ISSUE_COUNTS
    )

    assert await _document_ids(memory, first, request_context) == ["C"]
    assert await _document_ids(memory, second, request_context) == ["A", "B", "C"]
    assert await _total(memory, second, request_context, fact_type="world", consolidation_state="done") == 3
    assert await _total(memory, second, request_context, fact_type="observation") == 2


async def test_filters_select_by_prefix_tags_metadata_and_ids(memory: MemoryEngine, request_context: RequestContext):
    bank_id = await _bank(memory, request_context)
    pool = await memory._get_pool()
    async with pool.acquire() as conn:
        await _document(conn, bank_id, "git:1", tags=["repo"], metadata={"source": "git-diff"})
        await _document(conn, bank_id, "git:2", tags=["repo"], metadata={"source": "git-log"})
        await _document(conn, bank_id, "gitlog:x", tags=["other"])
        # A LIKE wildcard in the prefix is literal: "a_" must not match "ab".
        await _document(conn, bank_id, "a_1")
        await _document(conn, bank_id, "ab")

    async def selected(**kwargs) -> int:
        counts = await memory.preview_delete_documents(
            bank_id, DocumentSelector(**kwargs), request_context=request_context
        )
        return counts.documents

    assert await selected(id_prefix="git:") == 2
    assert await selected(id_prefix="git") == 3
    assert await selected(id_prefix="a_") == 1
    assert await selected(tags=["repo"]) == 2
    assert await selected(metadata={"source": "git-diff"}) == 1
    assert await selected(id_prefix="git", metadata={"source": "git-log"}) == 1
    assert await selected(document_ids=["git:1", "ab", "missing"]) == 2
    assert await selected(document_ids=["git:1", "ab"], id_prefix="git:") == 1

    with pytest.raises(ValueError):
        await memory.preview_delete_documents(bank_id, DocumentSelector(), request_context=request_context)


async def test_invalidate_takes_the_bank_row_before_its_memory(memory: MemoryEngine, request_context: RequestContext):
    """The deadlock in #6979: document delete locks the bank row and then the memories, so an
    invalidate must take the bank row first too, or the two can each hold what the other needs.
    Holding the bank row as a delete does must therefore park the invalidate until it is released."""
    import asyncio

    bank_id = await _bank(memory, request_context)
    pool = await memory._get_pool()
    async with pool.acquire() as conn:
        unit_id = await _document(conn, bank_id, "A")

    async with pool.acquire() as holder:
        # The lock a document delete takes first, held across the invalidate.
        tx = holder.transaction()
        await tx.start()
        await holder.execute("SELECT bank_id FROM banks WHERE bank_id = $1 FOR NO KEY UPDATE", bank_id)
        invalidate = asyncio.create_task(
            memory.update_memory_unit(bank_id, str(unit_id), state="invalidated", request_context=request_context)
        )
        await asyncio.sleep(1.0)
        # Its write transaction is parked on the bank row: the memory has not moved yet. (The
        # call as a whole would block later anyway, on the consolidation it submits after
        # commit — so "not done" alone would pass without the bank lock.)
        assert await _total(memory, bank_id, request_context, fact_type="world") == 1
        await tx.rollback()
    assert await asyncio.wait_for(invalidate, timeout=30) is not None
    assert await _total(memory, bank_id, request_context, fact_type="world") == 0


async def test_http_dry_run_and_async_delete(api_client, memory: MemoryEngine, request_context: RequestContext):
    bank_id = await _bank(memory, request_context)
    await _seed_issue_case(memory, bank_id)
    url = f"/v1/default/banks/{bank_id}/documents/delete"

    preview = await api_client.post(url, json={"document_ids": ["A", "B"], "dry_run": True})
    assert preview.status_code == 200, preview.text
    assert preview.json() == {"dry_run": True, "counts": ISSUE_COUNTS.model_dump(), "operation_id": None}

    assert (await api_client.post(url, json={"dry_run": True})).status_code == 422

    run = await api_client.post(url, json={"document_ids": ["A", "B"]})
    assert run.status_code == 200, run.text
    operation_id = run.json()["operation_id"]
    status = await memory.get_operation_status(bank_id, operation_id, request_context=request_context)
    assert status["status"] == "completed"
    # The progress the docs promise: the same counts as the dry run, plus the selection size.
    metadata = status["result_metadata"]
    assert {k: metadata[k] for k in ISSUE_COUNTS.model_dump()} == ISSUE_COUNTS.model_dump()
    assert metadata["documents_selected"] == 2
    assert await _document_ids(memory, bank_id, request_context) == ["C"]
