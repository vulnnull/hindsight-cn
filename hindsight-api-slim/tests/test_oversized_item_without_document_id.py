"""An oversized item with no document_id is split into sub-batches; they must still land in ONE
document, with chunks covering the whole body (#7782).

Before the fix the async path wrote every sub-batch to the same generated document but each one
restarted at chunk_index 0, overwriting the previous one's chunks and facts; the sync path gave
every sub-batch its own generated document, each holding the whole text.
"""

import asyncio
import uuid
from datetime import datetime, timezone

import pytest

from hindsight_api.config import clear_config_cache


@pytest.fixture(autouse=True)
def _small_batches(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_API_RETAIN_BATCH_TOKENS", "100")
    monkeypatch.setenv("HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION", "false")
    monkeypatch.setenv("HINDSIGHT_API_ENABLE_OBSERVATIONS", "false")
    clear_config_cache()
    yield
    clear_config_cache()


_BODY = "\n".join(
    f"[role: user] turn {i}: alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike"
    for i in range(40)
)


async def _assert_one_full_document(memory, bank_id, request_context):
    docs = (await memory.list_documents(bank_id, request_context=request_context))["items"]
    assert len(docs) == 1, f"expected one document, got {len(docs)}"
    doc_id = docs[0]["id"]
    chunks = (await memory.list_document_chunks(bank_id, doc_id, limit=10000, request_context=request_context))["items"]
    indices = sorted(c["chunk_index"] for c in chunks)
    assert indices == list(range(len(indices))), f"chunk_index not contiguous: {indices}"
    covered = sum(len(c["chunk_text"]) for c in chunks)
    assert covered >= len(_BODY) * 0.9, f"chunks cover only {covered}/{len(_BODY)} chars"


@pytest.mark.asyncio
async def test_sync_oversized_item_without_document_id(memory, request_context):
    bank_id = f"test_7782_sync_{datetime.now(timezone.utc).timestamp()}"
    try:
        await memory.retain_batch_async(bank_id, [{"content": _BODY}], request_context=request_context)
        await _assert_one_full_document(memory, bank_id, request_context)
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
@pytest.mark.timeout(600)
async def test_async_oversized_item_without_document_id(memory, request_context):
    bank_id = f"test_7782_async_{datetime.now(timezone.utc).timestamp()}"
    try:
        op = await memory.submit_async_retain(
            bank_id=bank_id, contents=[{"content": _BODY}], request_context=request_context
        )
        status = None
        for _ in range(600):
            status = await memory.get_operation_status(
                bank_id=bank_id, operation_id=op["operation_id"], request_context=request_context
            )
            if status["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.1)
        assert status is not None and status["status"] == "completed"
        await _assert_one_full_document(memory, bank_id, request_context)
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
async def test_retried_operation_writes_to_the_same_document(memory, request_context):
    """The generated id comes from the operation, so running it again does not start a second document."""
    bank_id = f"test_7782_retry_{datetime.now(timezone.utc).timestamp()}"
    operation_id = uuid.uuid4()
    # The operation row is written directly: retain reads and stamps it, and this test runs the same
    # operation twice without a worker, which no public call does.
    pool = await memory._get_pool()
    await pool.execute("INSERT INTO banks (bank_id, name) VALUES ($1, $1) ON CONFLICT DO NOTHING", bank_id)
    await pool.execute(
        "INSERT INTO async_operations (operation_id, bank_id, operation_type, status) VALUES ($1, $2, 'retain', 'processing')",
        operation_id,
        bank_id,
    )
    try:
        for _ in range(2):
            await memory.retain_batch_async(
                bank_id, [{"content": _BODY}], operation_id=str(operation_id), request_context=request_context
            )
        await _assert_one_full_document(memory, bank_id, request_context)
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
