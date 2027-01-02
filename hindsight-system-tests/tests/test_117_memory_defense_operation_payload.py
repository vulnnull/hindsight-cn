"""What Memory Defense removes from a queued retain is gone from the operation's payload too.

A background retain is stored as an operation holding the text as submitted, and a worker
screens that text later. The finished operation can be read back with its payload, so the
secret has to leave both places: the document, and the record of the job that wrote it.
"""

from __future__ import annotations

import json

import pytest
from hindsight_client_api.models import Content, MemoryItem, RetainRequest

from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

TOKEN = "ghp_" + "A" * 36
DOCUMENT_ID = "deploy-note"
REDACTED = "Alice deploys with token [REDACTED:github_token]."
POLICY = {"memory_defense": {"enabled": True, "rules": [{"on": "sensitive_data", "action": "redact"}]}}


async def test_a_finished_operation_no_longer_holds_the_secret(client, llm, bank_id, settled):
    llm.on_step("extract_facts").returns(extracted(fact("Alice deploys with a token", entities=["Alice"])))
    llm.on_step("consolidate").returns(consolidation())
    await client.banks.update_bank_config(bank_id, {"updates": POLICY})

    item = MemoryItem(content=Content(actual_instance=f"Alice deploys with token {TOKEN}."), document_id=DOCUMENT_ID)
    await client.memory.retain_memories(bank_id, RetainRequest(items=[item], var_async=True))
    await settled(bank_id)

    document = await client.documents.get_document(bank_id, DOCUMENT_ID)
    assert document.original_text == REDACTED

    listed = await client.operations.list_operations(bank_id)
    operations = [
        (await client.operations.get_operation_status(bank_id, op.id, include_payload=True)).to_dict()
        for op in listed.operations
    ]
    assert REDACTED in json.dumps(operations), "the retain's payload is what this story reads"
    assert TOKEN not in json.dumps(operations)
