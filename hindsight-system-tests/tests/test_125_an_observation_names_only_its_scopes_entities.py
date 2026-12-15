"""A company observation built partly on a private fact does not name what only the private fact said (#7380).

An explicit `observation_scopes` list lets a private memory feed a wider scope: a note
that Marta sees Dr. Bianchi on Mondays is evidence for the company-wide observation that
Marta is away on Mondays. The bank's mission keeps the doctor out of the company text,
and the stubbed consolidation here writes it that way. But an observation has no
entities of its own; it is labelled with its sources'. It used to take every source's,
so "Dr. Bianchi" came back as a label everywhere the company scope reads the
observation: its recall entities, its memory view, the scope's entity list, the graph
view and the topic labels of the scope's observation tree. (The tree groups by those
same entities; a single observation makes no topic, so the tree half is pinned in
api-slim's `test_observation_entities_scope.py`, where the tree's own observations are
checked.)

Now a source lends its entities only when its tags contain the observation's or are
contained by them; the private fact shares no tag with the company scope. The company
fact here carries one more (`user:marta`) and still lends Marta and Paolo, so the
labels the company text deserves stay. The private fact keeps its own entities; only
the company observation stops borrowing them.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests.payloads import Consolidation, Observation, extracted, fact, fact_ids_in

pytestmark = pytest.mark.asyncio

COMPANY = "audience:company"
PRIVATE = "audience:private"
COVER = "Paolo covers Marta's orders on Mondays"
DOCTOR = "Marta sees Dr. Bianchi on Mondays"
OBSERVATION = "Marta is away on Mondays; Paolo covers her orders."
SCOPE = {"observation_scopes": [[COMPANY]]}
# Retain stores a fact with who it involves appended.
STORED_COVER = f"{COVER} | Involving: Paolo"
STORED_DOCTOR = f"{DOCTOR} | Involving: Marta"


@pytest.fixture
async def company_observation(client, llm, bank_id, settled) -> str:
    """One company observation citing the company fact and the private one; returns its id."""
    llm.on_step("extract_facts", contains="orders").returns(
        extracted(fact(COVER, who="Paolo", entities=["Marta", "Paolo"]))
    )
    llm.on_step("extract_facts", contains="Bianchi").returns(
        extracted(fact(DOCTOR, who="Marta", entities=["Marta", "Dr. Bianchi"]))
    )
    # Both memories name the same single scope, so they share one consolidation call.
    llm.on_step("consolidate").answers_with(
        lambda request: Consolidation(
            creates=[Observation(text=OBSERVATION, source_fact_ids=fact_ids_in(request.all_text), reason="system test")]
        )
    )
    await client.aretain_batch(
        bank_id=bank_id,
        items=[
            {"content": "Paolo covers Marta's orders on Mondays.", "tags": [COMPANY, "user:marta"], **SCOPE},
            {"content": "Marta sees Dr. Bianchi on Mondays.", "tags": [PRIVATE], **SCOPE},
        ],
    )
    await settled(bank_id)

    memories = await client.memory.list_memories(bank_id, limit=100)
    observations = [m for m in memories.items if m.fact_type == "observation"]
    assert [(m.text, m.tags) for m in observations] == [(OBSERVATION, [COMPANY])]
    return observations[0].id


async def test_the_company_scope_reads_no_label_only_the_private_fact_carries(client, bank_id, company_observation):
    recall = await client.arecall(
        bank_id=bank_id,
        query="Marta away Mondays",
        types=["observation"],
        tags=[COMPANY],
        tags_match="any_strict",
        include_entities=True,
    )
    assert [(r.text, sorted(r.entities or [])) for r in recall.results] == [(OBSERVATION, ["Marta", "Paolo"])]
    assert sorted(recall.entities or {}) == ["Marta", "Paolo"]

    view = await client.aget_memory(bank_id=bank_id, memory_id=company_observation)
    assert view.entities == ["Marta", "Paolo"]
    # It does cite the private fact: the evidence is kept, only its labels are not borrowed.
    assert sorted(s.text for s in view.source_memories or []) == sorted([STORED_COVER, STORED_DOCTOR])

    listing = await client.entities.list_entities(bank_id, tags=[COMPANY], tags_match="any_strict")
    # Marta and Paolo: the company fact, plus the observation through it.
    assert {e.canonical_name: e.mention_count for e in listing.items} == {"Marta": 2, "Paolo": 2}

    graph = await client.memory.get_graph(bank_id, type="observation", tags=[COMPANY])
    assert [(r.id, sorted(r.entities.split(", "))) for r in graph.table_rows] == [
        (company_observation, ["Marta", "Paolo"])
    ]


async def test_the_private_fact_keeps_its_own_entities(client, bank_id, company_observation):
    memories = await client.memory.list_memories(bank_id, limit=100)
    doctor = next(m for m in memories.items if m.text == STORED_DOCTOR)

    view = await client.aget_memory(bank_id=bank_id, memory_id=doctor.id)
    assert view.entities == ["Dr. Bianchi", "Marta"]
