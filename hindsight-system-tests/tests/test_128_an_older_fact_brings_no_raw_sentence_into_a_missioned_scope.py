"""An older fact adds no raw sentence to an observation written under a mission (#7379).

A 1:1 chat is projected into the company scope, whose strategy mission leaves out why a person
is away. When a fact arrives that is older than the observation it changes, consolidation keeps
the observation's current value and, without a mission, adds the fact as its dated earlier
state. That note is the fact's own sentence: no model wrote it under the mission. Here it would
put "off for surgery" into the company-wide observation. Under a mission the observation keeps
its text and only cites the older fact.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests.payloads import (
    Consolidation,
    ObservationUpdate,
    extracted,
    fact,
    fact_ids_in,
    observes,
    shown_observations,
)

pytestmark = pytest.mark.asyncio

TAGS = ["user:marta", "company:acme"]
COMPANY = [["company:acme"]]
AWAY = "Marta is away from 10 January."


async def test_an_older_fact_leaves_the_company_observation_as_the_mission_wrote_it(client, llm, bank_id, settled):
    await client.banks.update_bank_config(
        bank_id,
        {
            "updates": {
                "consolidation_strategies": [
                    {"scopes": [{"tags": ["company:*"]}], "observations_mission": "Leave out why a person is away."}
                ]
            }
        },
    )
    llm.on_step("extract_facts", contains="10 January").returns(
        extracted(fact("Marta is away from 10 January", entities=["Marta"]))
    )
    llm.on_step("consolidate").answers_with(observes(AWAY))
    await client.aretain_batch(
        bank_id=bank_id,
        items=[{"content": AWAY, "tags": TAGS, "observation_scopes": COMPANY, "timestamp": "2026-10-20T09:00:00Z"}],
    )
    await settled(bank_id)

    llm.reset()
    llm.on_step("extract_facts", contains="surgery").returns(
        extracted(fact("Marta is off for surgery", entities=["Marta"]))
    )

    def changes_what_is_shown(request) -> Consolidation:
        # "changes" with no text of its own: the older fact's answer, as #7379 reports it.
        ids = fact_ids_in(request.all_text)
        return Consolidation(
            updates=[
                ObservationUpdate(text="", observation_id=oid, source_fact_ids=ids)
                for oid in shown_observations(request).values()
            ]
        )

    llm.on_step("consolidate").answers_with(changes_what_is_shown)
    await client.aretain_batch(
        bank_id=bank_id,
        items=[
            {
                "content": "Marta is off for surgery.",
                "tags": TAGS,
                "observation_scopes": COMPANY,
                "timestamp": "2026-10-01T09:00:00Z",
            }
        ],
    )
    await settled(bank_id)

    memories = await client.memory.list_memories(bank_id, limit=100)
    observations = [m for m in memories.items if m.fact_type == "observation"]
    assert [(o.text, sorted(o.tags)) for o in observations] == [(AWAY, ["company:acme"])]

    away = await client.aget_memory(bank_id=bank_id, memory_id=observations[0].id)
    assert any("surgery" in s.text for s in away.source_memories or []), "the older fact is still cited"
