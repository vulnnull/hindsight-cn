"""A saved answer's cited memories come back in one request, and its gaps show (#6863).

A caller keeps the memory ids a brief cited, and reopens the brief later to show the
evidence. One request has to return every cited memory exactly as the single read
would, and a citation that is gone, because its document was deleted or because it
belongs to another bank, has to show up as missing without hiding the rest.
"""

from __future__ import annotations

import pytest
from hindsight_client_api.models.get_memory_units_request import GetMemoryUnitsRequest

from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio


async def _ids_by_text(client, bank: str) -> dict[str, str]:
    memories = await client.memory.list_memories(bank, limit=100)
    return {item.text: item.id for item in memories.items if item.fact_type == "world"}


async def test_cited_memories_reopen_in_one_request(client, llm, bank_id, settled):
    llm.on_step("extract_facts", contains="Berlin").returns(
        extracted(fact("Alice moved to Berlin", who="Alice", entities=["Alice", "Berlin"]))
    )
    llm.on_step("extract_facts", contains="cello").returns(
        extracted(fact("Alice plays cello", who="Alice", entities=["Alice", "cello"]))
    )
    llm.on_step("extract_facts", contains="Lisbon").returns(
        extracted(fact("Bob moved to Lisbon", who="Bob", entities=["Bob", "Lisbon"]))
    )
    llm.on_step("consolidate").returns(consolidation())

    await client.aretain(bank_id=bank_id, content="Alice moved to Berlin.", document_id="d-move")
    await client.aretain(bank_id=bank_id, content="Alice plays cello.", document_id="d-music")
    other_bank = f"{bank_id}-other"
    try:
        await _check(client, bank_id, other_bank, settled)
    finally:
        await client.banks.delete_bank(other_bank)


async def _check(client, bank_id: str, other_bank: str, settled) -> None:
    await client.aretain(bank_id=other_bank, content="Bob moved to Lisbon.")
    await settled(bank_id)
    await settled(other_bank)

    cited = list((await _ids_by_text(client, bank_id)).values())
    assert len(cited) == 2
    foreign = next(iter((await _ids_by_text(client, other_bank)).values()))

    found = await client.memory.get_memories(bank_id, GetMemoryUnitsRequest(ids=[*cited, foreign]))
    assert sorted(found.items) == sorted(cited)
    assert found.missing == [foreign], "another bank's memory must read as missing, never leak"
    for memory_id in cited:
        single = await client.memory.get_memory(bank_id, memory_id)
        assert found.items[memory_id].to_dict() == single.to_dict()

    # The brief outlives one of its sources: that citation goes missing, the other still loads.
    move_id = next(i for t, i in (await _ids_by_text(client, bank_id)).items() if "Berlin" in t)
    await client.documents.delete_document(bank_id, "d-move")
    await settled(bank_id)

    found = await client.memory.get_memories(bank_id, GetMemoryUnitsRequest(ids=cited))
    assert found.missing == [move_id]
    assert list(found.items) == [i for i in cited if i != move_id]
