"""Cancelling one member of a folded retain must not lose the others (#7449).

Several queued appends to one document are claimed as one execution (a fold).
The engine's cancellation checkpoint used to look only at the primary: cancel
it and the whole execution stopped before writing anything, returned normally,
and the poller marked every still-processing peer 'completed' — so a peer's
turn was reported stored but never was, and replaying it returned the
"completed" original. Cancelling a peer did the opposite: it was ignored, and
the cancelled turn was stored anyway.
"""

import json
import uuid

import pytest

from hindsight_api.worker import WorkerPoller
from hindsight_api.worker.poller import ClaimedTask

pytestmark = pytest.mark.xdist_group("worker_tests")


def _item(document_id: str, text: str) -> dict:
    return {"content": text, "document_id": document_id, "update_mode": "append"}


async def _insert_processing(pool, operation_id: uuid.UUID, bank_id: str, payload: dict) -> None:
    await pool.execute(
        """
        INSERT INTO async_operations
            (operation_id, bank_id, operation_type, status, task_payload, worker_id, claimed_at)
        VALUES ($1, $2, 'retain', 'processing', $3::jsonb, 'w-fold-cancel', now())
        """,
        operation_id,
        bank_id,
        json.dumps(payload),
    )


async def _run(memory, task: ClaimedTask) -> None:
    poller = WorkerPoller(backend=await memory._get_backend(), worker_id="w-fold-cancel", executor=memory.execute_task)
    await poller.execute_task(task)
    assert await poller.wait_for_active_tasks(timeout=30.0)


@pytest.mark.parametrize("cancelled", ["primary", "peer"])
@pytest.mark.asyncio
async def test_cancelling_one_fold_member_requeues_the_others(memory, request_context, cancelled):
    bank_id = f"test-fold-cancel-{uuid.uuid4().hex[:8]}"
    document_id = "conversation"
    pool = await memory._get_pool()
    await pool.execute("INSERT INTO banks (bank_id, name) VALUES ($1, $1) ON CONFLICT DO NOTHING", bank_id)

    primary, peer = uuid.uuid4(), uuid.uuid4()
    texts = {primary: "TURN_B Alice moved to Berlin.", peer: "TURN_C Bob moved to Paris."}
    payloads = {
        op: {"type": "batch_retain", "operation_id": str(op), "bank_id": bank_id, "contents": [_item(document_id, t)]}
        for op, t in texts.items()
    }
    for op, payload in payloads.items():
        await _insert_processing(pool, op, bank_id, payload)

    # The task the claim builds for a fold: the primary's payload over every member's contents.
    fold_payload = {
        **payloads[primary],
        "contents": [_item(document_id, texts[primary]), _item(document_id, texts[peer])],
        "_fold_members": [{"operation_id": str(op), "items_count": 1} for op in (primary, peer)],
    }
    target, survivor = (primary, peer) if cancelled == "primary" else (peer, primary)
    # Same effect as DELETE /operations/{id} on a processing child: the status flips, the run stops at its checkpoint.
    await pool.execute("UPDATE async_operations SET status = 'cancelled' WHERE operation_id = $1", target)

    try:
        await _run(
            memory,
            ClaimedTask(
                operation_id=str(primary), task_dict=fold_payload, schema=None, folded_operation_ids=[str(peer)]
            ),
        )

        statuses = {
            r["operation_id"]: r["status"]
            for r in await pool.fetch(
                "SELECT operation_id, status FROM async_operations WHERE operation_id = ANY($1::uuid[])",
                [primary, peer],
            )
        }
        assert statuses[target] == "cancelled"
        assert statuses[survivor] == "pending", "a live member whose turn was not stored must go back to the queue"

        # The survivor runs again on its own and its turn — only its turn — lands.
        await pool.execute("UPDATE async_operations SET status = 'processing' WHERE operation_id = $1", survivor)
        await _run(memory, ClaimedTask(operation_id=str(survivor), task_dict=payloads[survivor], schema=None))
        assert (
            await pool.fetchval("SELECT status FROM async_operations WHERE operation_id = $1", survivor) == "completed"
        )
        doc = await memory.get_document(document_id, bank_id, request_context=request_context)
        assert texts[survivor] in doc["original_text"]
        assert texts[target] not in doc["original_text"]
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
