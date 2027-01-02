"""What Memory Defense removes must not survive in the stored operation payload.

A queued retain is stored with the text as submitted, and screened only when a worker runs
it. The payload stays readable with ``include_payload=true`` after the operation finishes.
"""

import asyncio
import json
import uuid
from dataclasses import dataclass

import pytest

from hindsight_api.engine.retain.payload_screening import (
    BLOCKED_ITEM_KEY,
    BLOCKED_PLACEHOLDER,
    ScreenedText,
    scrub_contents,
)
from hindsight_api.worker.poller import ClaimedTask, WorkerPoller
from tests.conftest import enable_audit_default

pytestmark = pytest.mark.xdist_group("worker_tests")

SECRET = "ghp_" + "A" * 36
OTHER_SECRET = "ghp_" + "B" * 36


def _policy(action: str) -> dict:
    return {"memory_defense": {"enabled": True, "rules": [{"on": "sensitive_data", "action": action}]}}


async def _bank(api_client, action: str | None) -> str:
    bank = f"md-payload-{uuid.uuid4().hex[:8]}"
    await api_client.put(f"/v1/default/banks/{bank}", json={})
    if action:
        r = await api_client.patch(f"/v1/default/banks/{bank}/config", json={"updates": _policy(action)})
        assert r.status_code == 200, r.text
    return bank


async def _retain_payload(api_client, memory, bank: str, items: list[dict]) -> dict:
    """Queue a retain, let it run, and read its payload back the way a caller would."""
    r = await api_client.post(f"/v1/default/banks/{bank}/memories", json={"items": items, "async": True})
    assert r.status_code == 200, r.text
    async with memory._pool.acquire() as conn:
        child = await conn.fetchval(
            "SELECT operation_id FROM async_operations WHERE bank_id = $1 AND operation_type = 'retain'", bank
        )
    r = await api_client.get(f"/v1/default/banks/{bank}/operations/{child}", params={"include_payload": "true"})
    assert r.status_code == 200, r.text
    return r.json()


async def test_completed_operation_keeps_only_the_redacted_text(api_client, memory):
    bank = await _bank(api_client, "redact")
    op = await _retain_payload(api_client, memory, bank, [{"content": f"the token is {SECRET} ok", "document_id": "d"}])
    assert op["status"] == "completed", op
    assert op["task_payload"]["contents"][0]["content"] == "the token is [REDACTED:github_token] ok"
    assert SECRET not in json.dumps(op)


async def test_oversized_item_is_scrubbed_too(api_client, memory, monkeypatch):
    from hindsight_api.config import _get_raw_config

    monkeypatch.setattr(_get_raw_config(), "retain_batch_tokens", 200)
    bank = await _bank(api_client, "redact")
    turns = [{"role": "user", "content": f"line {i} about the roadmap and the plan"} for i in range(80)]
    turns[60]["content"] = f"use {SECRET} here"
    # indent: the stored slices are re-serialized, so none of them is a substring of this text.
    op = await _retain_payload(
        api_client, memory, bank, [{"content": json.dumps(turns, indent=2), "document_id": "big"}]
    )
    assert op["status"] == "completed", op
    content = op["task_payload"]["contents"][0]["content"]
    assert SECRET not in content
    assert "line 5 about the roadmap" in content


@pytest.mark.parametrize("action", [None, "redact"])
async def test_payload_is_untouched_when_nothing_matched(api_client, memory, action):
    bank = await _bank(api_client, action)
    text = "the meeting is friday" if action else f"no policy here, {SECRET}"
    op = await _retain_payload(api_client, memory, bank, [{"content": text, "document_id": "d"}])
    assert op["task_payload"]["contents"][0]["content"] == text


async def test_only_the_blocked_item_loses_its_text(api_client, memory):
    bank = await _bank(api_client, "block")
    op = await _retain_payload(
        api_client,
        memory,
        bank,
        [{"content": f"key {SECRET}"}, {"content": "lunch is at noon"}],
    )
    first, second = op["task_payload"]["contents"]
    assert first["content"] == BLOCKED_PLACEHOLDER and first[BLOCKED_ITEM_KEY] is True
    assert second["content"] == "lunch is at noon" and BLOCKED_ITEM_KEY not in second


@dataclass(frozen=True)
class InsertedOperation:
    operation_id: uuid.UUID
    payload: dict


async def _insert(memory, bank: str, items: list[dict]) -> InsertedOperation:
    op = uuid.uuid4()
    payload = {"type": "batch_retain", "operation_id": str(op), "bank_id": bank, "contents": items}
    async with memory._pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO async_operations (operation_id, bank_id, operation_type, status, task_payload, worker_id, "
            "claimed_at) VALUES ($1, $2, 'retain', 'processing', $3::jsonb, 'w-md', now())",
            op,
            bank,
            json.dumps(payload),
        )
    return InsertedOperation(operation_id=op, payload=payload)


async def _stored(memory, op: uuid.UUID) -> dict:
    async with memory._pool.acquire() as conn:
        value = await conn.fetchval("SELECT task_payload FROM async_operations WHERE operation_id = $1", op)
    return json.loads(value) if isinstance(value, str) else value


async def test_a_failed_attempt_is_scrubbed_and_can_be_retried(api_client, memory, request_context, monkeypatch):
    """The payload is what a retry runs, so it must stay runnable, minus the secret."""
    from hindsight_api.engine.retain import orchestrator

    bank = await _bank(api_client, "redact")
    op = await _insert(memory, bank, [{"content": f"Alice said {SECRET}", "document_id": "d"}])

    async def _boom(*args, **kwargs):
        raise RuntimeError("extraction is down")

    with monkeypatch.context() as m:
        m.setattr(orchestrator, "_persist_operation_document_id", _boom)
        m.setattr(orchestrator, "_streaming_retain_batch", _boom)
        with pytest.raises(Exception, match="extraction is down"):
            await memory.execute_task(dict(op.payload))
    stored = await _stored(memory, op.operation_id)
    assert stored["contents"][0]["content"] == "Alice said [REDACTED:github_token]"

    await memory.execute_task(stored)
    document = await memory.get_document("d", bank, request_context=request_context)
    assert document["original_text"] == "Alice said [REDACTED:github_token]"


async def test_a_blocked_item_stays_blocked_on_retry_after_the_policy_is_removed(api_client, memory, request_context):
    bank = await _bank(api_client, "block")
    op = await _insert(memory, bank, [{"content": f"key {SECRET}", "document_id": "d"}])
    with pytest.raises(Exception, match="blocked by Memory Defense"):
        await memory.execute_task(op.payload)
    r = await api_client.patch(
        f"/v1/default/banks/{bank}/config", json={"updates": {"memory_defense": {"enabled": False}}}
    )
    assert r.status_code == 200, r.text

    with pytest.raises(Exception, match="blocked by Memory Defense"):
        await memory.execute_task(await _stored(memory, op.operation_id))
    assert await memory.get_document("d", bank, request_context=request_context) is None


async def test_every_folded_operation_is_scrubbed_and_keeps_its_own_text(api_client, memory):
    bank = await _bank(api_client, "redact")

    def item(text: str) -> dict:
        return {"content": text, "document_id": "chat", "update_mode": "append"}

    texts = [f"Alice has {SECRET}", "Bob moved to Paris", f"Carol has {OTHER_SECRET}"]
    ops = [await _insert(memory, bank, [item(t)]) for t in texts]
    primary = ops[0]
    fold = {
        **primary.payload,
        "contents": [item(t) for t in texts],
        "_fold_members": [{"operation_id": str(op.operation_id), "items_count": 1} for op in ops],
    }
    poller = WorkerPoller(backend=await memory._get_backend(), worker_id="w-md", executor=memory.execute_task)
    await poller.execute_task(
        ClaimedTask(
            operation_id=str(primary.operation_id),
            task_dict=fold,
            schema=None,
            folded_operation_ids=[str(op.operation_id) for op in ops[1:]],
        )
    )
    assert await poller.wait_for_active_tasks(timeout=30.0)
    assert [(await _stored(memory, op.operation_id))["contents"][0]["content"] for op in ops] == [
        "Alice has [REDACTED:github_token]",
        "Bob moved to Paris",
        "Carol has [REDACTED:github_token]",
    ]


async def test_only_operations_whose_text_changed_are_written(api_client, memory):
    """Writing the row restarts its retention, so a fold member nothing matched in is left alone."""
    bank = await _bank(api_client, "redact")
    dirty = await _insert(memory, bank, [{"content": f"Alice has {SECRET}"}])
    clean = await _insert(memory, bank, [{"content": "Bob moved to Paris"}])

    async def _updated_at(op: InsertedOperation):
        async with memory._pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT updated_at FROM async_operations WHERE operation_id = $1", op.operation_id
            )

    before = [await _updated_at(op) for op in (dirty, clean)]
    await memory._scrub_retain_payloads(
        {},
        [str(op.operation_id) for op in (dirty, clean)],
        [ScreenedText(f"Alice has {SECRET}", "Alice has [REDACTED:github_token]")],
    )
    after = [await _updated_at(op) for op in (dirty, clean)]
    assert after[0] > before[0] and after[1] == before[1]
    assert SECRET not in json.dumps(await _stored(memory, dirty.operation_id))


async def test_the_audit_entry_of_the_job_does_not_keep_it_either(api_client, memory):
    memory._audit_logger._enabled = True
    enable_audit_default(memory, True)
    try:
        bank = await _bank(api_client, "redact")
        await _retain_payload(api_client, memory, bank, [{"content": f"rotate {SECRET}", "document_id": "d"}])
        rows = []
        for _ in range(30):
            async with memory._pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT action, row_to_json(a)::text AS j FROM audit_log a WHERE bank_id = $1", bank
                )
            if any(r["action"] == "batch_retain" for r in rows):
                break
            await asyncio.sleep(0.1)
        job = [r["j"] for r in rows if r["action"] == "batch_retain"]
        assert job, [r["action"] for r in rows]
        assert SECRET not in job[0] and "[REDACTED:github_token]" in job[0]
    finally:
        memory._audit_logger._enabled = False
        enable_audit_default(memory, False)


# --- scrub_contents -------------------------------------------------------------------


def test_the_same_decision_twice_does_not_withhold_the_item():
    items = [{"content": f"x {SECRET}"}]
    decision = ScreenedText(f"x {SECRET}", "x [REDACTED:github_token]")
    assert scrub_contents(items, [decision, decision])
    assert items == [{"content": "x [REDACTED:github_token]"}]


def test_text_that_cannot_be_placed_is_withheld():
    items = [{"content": "a"}, {"content": "b"}]
    assert scrub_contents(items, [ScreenedText("unrelated", None)])
    assert [i["content"] for i in items] == [BLOCKED_PLACEHOLDER] * 2
