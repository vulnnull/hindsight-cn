"""A turn whose append is retried still lands in the order it was sent (#7449).

Appends to one document run in the order they were sent, and the document is their text in
that order. A retain waiting out its retry delay used to step out of the line, so a turn that
hit a provider blip landed after every turn sent behind it: the conversation came back out of
order, and nothing reported it.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests.payloads import consolidation, extracted
from hindsight_system_tests.waiting import wait_until_settled

pytestmark = pytest.mark.asyncio

DOCUMENT_ID = "session-retry"
FIRST = "Alice asked about the train to Berlin."
SECOND = "Bob said it leaves at nine."


async def test_a_retried_append_lands_before_the_turn_sent_after_it(worker_retry_client, llm, worker_retry_bank):
    client, bank = worker_retry_client, worker_retry_bank
    await client.acreate_bank(bank_id=bank, name="Session")
    llm.on_step("consolidate").returns(consolidation())
    # The first turn's first extraction hits a blip; its retry extracts fine.
    llm.on_step("extract_facts", contains=FIRST).fails_with_status(503, times=1)
    llm.on_step("extract_facts").returns(extracted())

    # Hold the first turn's call, and send the second only once the first is running: the two are
    # then never folded into one execution (which would fail and retry together and keep their
    # order for free), and the second is already queued when the blip happens.
    async with llm.hold("extract_facts", contains=FIRST) as first_running:
        first = await client.aretain(
            bank_id=bank, content=FIRST, document_id=DOCUMENT_ID, update_mode="append", retain_async=True
        )
        await first_running.reached()
        second = await client.aretain(
            bank_id=bank, content=SECOND, document_id=DOCUMENT_ID, update_mode="append", retain_async=True
        )
    # allow_failed: the blipped retain carries its error until its retry finishes; its end
    # state is asserted below instead.
    await wait_until_settled(client, bank, allow_failed=True)

    document = await client.documents.get_document(bank, DOCUMENT_ID)
    assert document.original_text == f"{FIRST}\n{SECOND}"
    for operation in (first, second):
        status = await client.operations.get_operation_status(bank, operation.operation_id)
        assert status.status == "completed"
