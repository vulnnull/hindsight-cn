"""#7291: a reprocess that resumes after a worker restart must not extract committed sub-batches again.

A long document is retained in sub-batches that share one operation. When the worker dies
mid-reprocess the operation runs again from sub-batch 1. Sub-batch 1 is skipped by the
operation checkpoint; later sub-batches must skip the chunks they already committed too,
otherwise their facts are extracted and stored a second time.
"""

import asyncio
from datetime import datetime, timezone

import pytest

from hindsight_api.config import clear_config_cache

pytestmark = pytest.mark.xdist_group("worker_tests")


@pytest.fixture(autouse=True)
def _split_env(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_API_RETAIN_CHUNK_SIZE", "500")
    monkeypatch.setenv("HINDSIGHT_API_RETAIN_BATCH_TOKENS", "700")
    monkeypatch.setenv("HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION", "false")
    monkeypatch.setenv("HINDSIGHT_API_ENABLE_OBSERVATIONS", "false")
    clear_config_cache()
    yield
    clear_config_cache()


def _body() -> str:
    return "\n\n".join(
        f"[Turn {i}] Assistant: progress {i}: " + " ".join(f"w{i:03d}t{j:03d}" for j in range(60)) for i in range(18)
    )


async def _units(memory, bank_id, document_id, request_context) -> list[str]:
    result = await memory.list_memory_units(
        bank_id, document_id=document_id, limit=10000, request_context=request_context
    )
    return [u["id"] for u in result["items"]]


async def _reprocess(memory, bank_id, document_id, request_context) -> dict:
    """Reprocess the document and wait for the operation to complete."""
    submitted = await memory.reprocess_document(
        bank_id=bank_id, document_id=document_id, request_context=request_context
    )
    status = None
    for _ in range(600):
        status = await memory.get_operation_status(
            bank_id=bank_id, operation_id=submitted["operation_id"], request_context=request_context
        )
        if status["status"] in ("completed", "failed"):
            break
        await asyncio.sleep(0.1)
    assert status and status["status"] == "completed", status
    return status


@pytest.mark.asyncio
@pytest.mark.timeout(600)
async def test_resumed_reprocess_skips_committed_subbatches(memory, request_context):
    bank_id = f"test_reprocess_resume_{datetime.now(timezone.utc).timestamp()}"
    document_id = "doc-resume"
    body = _body()
    try:
        await memory.retain_batch_async(
            bank_id=bank_id, contents=[{"content": body, "document_id": document_id}], request_context=request_context
        )
        original = await _units(memory, bank_id, document_id, request_context)
        status = await _reprocess(memory, bank_id, document_id, request_context)
        child_id = status["child_operations"][0]["operation_id"]

        after_reprocess = await _units(memory, bank_id, document_id, request_context)
        # An uninterrupted reprocess still re-extracts every sub-batch: the checkpoint the first one
        # stamps must not make the later ones keep the facts from before the reprocess.
        assert after_reprocess and not set(after_reprocess) & set(original)
        chunks = await memory.list_document_chunks(bank_id, document_id, limit=10000, request_context=request_context)
        assert len(chunks["items"]) >= 8, "body too small to split into several sub-batches"

        # The worker restarts and runs the same reprocess operation again, from the top.
        await memory.retain_batch_async(
            bank_id=bank_id,
            contents=[{"content": body, "document_id": document_id, "update_mode": "replace", "force_reextract": True}],
            operation_id=child_id,
            request_context=request_context,
        )

        after_resume = await _units(memory, bank_id, document_id, request_context)
        assert sorted(after_resume) == sorted(after_reprocess), (
            f"resume changed the document's facts: {len(after_reprocess)} -> {len(after_resume)}"
        )
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
@pytest.mark.timeout(600)
async def test_reprocess_keeps_a_chunk_whose_text_repeats_in_a_later_subbatch(memory, request_context):
    """An uninterrupted reprocess extracts every chunk, also one whose text an earlier sub-batch already wrote.

    The resume check reads only the sub-batch's own positions; read across the whole document it
    would take the repeated chunk for one this sub-batch committed before a restart and skip it.
    """
    bank_id = f"test_reprocess_repeat_{datetime.now(timezone.utc).timestamp()}"
    document_id = "doc-repeat"
    repeated = "Repeated notice: " + " ".join(f"rep{j:03d}" for j in range(60))
    paragraphs = _body().split("\n\n")
    paragraphs[0] = repeated
    paragraphs[-1] = repeated
    body = "\n\n".join(paragraphs)
    try:
        await memory.retain_batch_async(
            bank_id=bank_id, contents=[{"content": body, "document_id": document_id}], request_context=request_context
        )
        await _reprocess(memory, bank_id, document_id, request_context)

        chunks = await memory.list_document_chunks(bank_id, document_id, limit=10000, request_context=request_context)
        texts = [c["chunk_text"] for c in sorted(chunks["items"], key=lambda c: c["chunk_index"])]
        assert texts[0] == repeated and texts[-1] == repeated, "the repeated paragraph must stay a chunk of its own"
        assert [c["chunk_index"] for c in chunks["items"]] == list(range(len(texts)))
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
