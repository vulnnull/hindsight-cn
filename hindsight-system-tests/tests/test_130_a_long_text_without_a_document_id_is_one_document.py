"""A text too long for one retain pass, sent without a document id, is still one document with every fact (#7782).

The server cuts such a text into pieces. Without an id each piece used to pick its own document:
the queued path wrote every piece to the same document but restarted its chunks at 0, so each piece
overwrote the one before and its facts went with it, while the stored text stayed whole; the direct
path stored the whole text once per piece.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

# Well past the default 10,000-token budget for one pass, so the text is cut into several pieces.
FILLER = "Nothing to remember here. " * 4000
TEXT = f"Alice moved to Berlin.\n\n{FILLER}\n\nAlice plays cello."


@pytest.mark.parametrize("retain_async", [False, True])
async def test_a_long_text_without_a_document_id_is_one_document(client, llm, bank_id, settled, retain_async):
    llm.on_step("extract_facts", contains="Berlin").returns(
        extracted(fact("Alice moved to Berlin", who="Alice", entities=["Alice", "Berlin"]))
    )
    llm.on_step("extract_facts", contains="cello").returns(
        extracted(fact("Alice plays cello", who="Alice", entities=["Alice", "cello"]))
    )
    llm.on_step("extract_facts", contains="Nothing to remember").returns(extracted())
    llm.on_step("consolidate").returns(consolidation())

    await client.aretain(bank_id=bank_id, content=TEXT, retain_async=retain_async)
    await settled(bank_id)

    documents = (await client.documents.list_documents(bank_id)).items
    assert len(documents) == 1, "the text was stored once per piece"
    memories = await client.memory.list_memories(bank_id, limit=100)
    assert sorted(m.text for m in memories.items) == [
        "Alice moved to Berlin | Involving: Alice",
        "Alice plays cello | Involving: Alice",
    ], "a later piece overwrote the facts of an earlier one"
