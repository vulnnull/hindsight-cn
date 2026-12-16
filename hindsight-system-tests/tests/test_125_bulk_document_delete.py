"""Deleting a set of documents in one request, after previewing what it takes (#6979).

The cleanup this was built for: a bank full of `git:<sha>` diff documents that are
no longer wanted, next to documents that are. The caller names the set by prefix,
asks what it would cost, then runs it as one background operation.

What this story pins is where bulk delete meets consolidation. One observation is
built from facts of all three documents. The preview must count it once — not once
per selected document — and count the one surviving document's fact as the single
fact sent back to consolidation. The real run must then report the same numbers,
remove the observation, and leave the surviving document and its fact whole.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from hindsight_client_api.models.delete_documents_request import DeleteDocumentsRequest

from hindsight_system_tests.payloads import consolidation, extracted, fact, observes

pytestmark = pytest.mark.asyncio

OBSERVATION = "Alice works on the Berlin repository"
KEPT = "Alice wrote the release notes | Involving: Alice"
EXPECTED_COUNTS = {"documents": 2, "memory_units": 2, "observations": 1, "sources_requeued": 1}


@dataclass
class Memories:
    """A bank's memory texts, split into observations and the raw facts under them."""

    observations: list[str]
    raw: list[str]


async def _memories(client, bank: str) -> Memories:
    memories = await client.memory.list_memories(bank, limit=100)
    return Memories(
        observations=sorted(m.text for m in memories.items if m.fact_type == "observation"),
        raw=sorted(m.text for m in memories.items if m.fact_type != "observation"),
    )


async def test_a_prefix_delete_previews_then_removes_exactly_its_documents(client, llm, bank_id, settled):
    llm.on_step("extract_facts", contains="parser").returns(
        extracted(fact("Alice fixed the parser", who="Alice", entities=["Alice", "parser"]))
    )
    llm.on_step("extract_facts", contains="lexer").returns(
        extracted(fact("Alice sped up the lexer", who="Alice", entities=["Alice", "lexer"]))
    )
    llm.on_step("extract_facts", contains="release notes").returns(
        extracted(fact("Alice wrote the release notes", who="Alice", entities=["Alice"]))
    )
    llm.on_step("consolidate").answers_with(observes(OBSERVATION))

    await client.aretain_batch(
        bank_id=bank_id,
        items=[
            {"content": "Alice fixed the parser.", "document_id": "git:a1"},
            {"content": "Alice sped up the lexer.", "document_id": "git:b2"},
            {"content": "Alice wrote the release notes.", "document_id": "notes:1"},
        ],
    )
    await settled(bank_id)
    assert (await _memories(client, bank_id)).observations == [OBSERVATION]

    preview = await client.documents.delete_documents(bank_id, DeleteDocumentsRequest(id_prefix="git:", dry_run=True))
    assert preview.dry_run is True
    assert preview.operation_id is None
    assert preview.counts.to_dict() == EXPECTED_COUNTS

    # The preview changed nothing.
    listing = await client.documents.list_documents(bank_id)
    assert sorted(d.id for d in listing.items) == ["git:a1", "git:b2", "notes:1"]
    assert (await _memories(client, bank_id)).observations == [OBSERVATION]

    # The surviving fact goes back to consolidation; answer that pass with nothing new.
    llm.reset()
    llm.on_step("consolidate").returns(consolidation())
    run = await client.documents.delete_documents(bank_id, DeleteDocumentsRequest(id_prefix="git:"))
    assert run.dry_run is False
    await settled(bank_id)

    status = await client.operations.get_operation_status(bank_id, run.operation_id)
    assert status.status == "completed"
    metadata = status.result_metadata or {}
    assert {k: metadata[k] for k in EXPECTED_COUNTS} == EXPECTED_COUNTS
    assert metadata["documents_selected"] == 2

    listing = await client.documents.list_documents(bank_id)
    assert [d.id for d in listing.items] == ["notes:1"]
    assert await _memories(client, bank_id) == Memories(observations=[], raw=[KEPT])

    # Re-sending finds nothing left to delete.
    again = await client.documents.delete_documents(bank_id, DeleteDocumentsRequest(id_prefix="git:", dry_run=True))
    assert again.counts.to_dict() == {k: 0 for k in EXPECTED_COUNTS}
