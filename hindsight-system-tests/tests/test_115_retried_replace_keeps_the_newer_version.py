"""A replace that hits a blip is retried before the newer version sent after it (#6763, #7449).

Retains of one document run in the order they were sent. A retain waiting out its retry delay
used to step out of that line, so when the first version of a document hit a provider blip the
second version ran and landed first, and the first one's retry then ran on top of it: the
document went back to the older body and its facts with it (#6763). The retry now holds the
line, so the newer version waits for it and is the one left standing.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests.payloads import consolidation, extracted, fact
from hindsight_system_tests.waiting import wait_until_settled

pytestmark = pytest.mark.asyncio

DOCUMENT_ID = "alice-home"
OLDER = "Alice lives in Paris and walks to work along the river every morning."
NEWER = "Alice lives in Berlin now and cycles to work through the park every morning."


async def test_a_retried_older_replace_leaves_the_newer_version_in_place(worker_retry_client, llm, worker_retry_bank):
    client, bank = worker_retry_client, worker_retry_bank
    await client.acreate_bank(bank_id=bank, name="Alice")
    llm.on_step("consolidate").returns(consolidation())
    # The older version's first extraction hits a blip; its retry would extract it fine.
    llm.on_step("extract_facts", contains="Paris").fails_with_status(503, times=1)
    llm.on_step("extract_facts", contains="Paris").returns(
        extracted(fact("Alice lives in Paris", who="Alice", entities=["Alice", "Paris"]))
    )
    llm.on_step("extract_facts", contains="Berlin").returns(
        extracted(fact("Alice lives in Berlin", who="Alice", entities=["Alice", "Berlin"]))
    )

    # Hold the older version's first call until both are queued, so the newer one is already
    # waiting when the blip happens — otherwise the story could pass without reaching the case.
    async with llm.hold("extract_facts", contains="Paris") as older_running:
        older = await client.aretain(bank_id=bank, content=OLDER, document_id=DOCUMENT_ID, retain_async=True)
        newer = await client.aretain(bank_id=bank, content=NEWER, document_id=DOCUMENT_ID, retain_async=True)
        await older_running.reached()
    # allow_failed: the blipped retain carries its error until its retry finishes; its end
    # state is asserted below instead.
    await wait_until_settled(client, bank, allow_failed=True)

    document = await client.documents.get_document(bank, DOCUMENT_ID)
    assert document.original_text == NEWER
    memories = await client.memory.list_memories(bank, limit=100)
    assert sorted(m.text for m in memories.items if m.fact_type != "observation") == [
        "Alice lives in Berlin | Involving: Alice"
    ]
    # The blip, its retry, and only then the newer version: the retry kept its place in line.
    calls = llm.prompts_for("extract_facts")
    assert ["Paris" in p for p in calls] == [True, True, False]
    for operation in (older, newer):
        status = await client.operations.get_operation_status(bank, operation.operation_id)
        assert status.status == "completed"
