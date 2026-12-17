"""A scope's consolidation never rewrites an observation of another scope (#7546).

Consolidation runs groups of different scopes at once, each under its own scope's lock.
That is only safe if a group touches its own scope's observations alone. It used to look
for every observation carrying *at least* its tags, so the `product:app` group was shown,
and could rewrite, the `product:app + platform:ios` observation: run next to the iOS
group, one overwrote the other and the loser's text and source facts were gone. Untagged
facts saw every observation in the bank.

Here an app-wide fact arrives after an iOS observation exists. The stub rewrites any
observation it is shown, so the iOS one would be overwritten if the app group saw it.
Each scope now finds only the observations with exactly its tags: the iOS observation
keeps its text and its one source, and the app-wide fact gets an observation of its own.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests.payloads import (
    Consolidation,
    Observation,
    ObservationUpdate,
    extracted,
    fact,
    fact_ids_in,
    observes,
    shown_observations,
)

pytestmark = pytest.mark.asyncio

APP = ["product:app"]
IOS = ["product:app", "platform:ios"]
IOS_OBSERVATION = "On iOS the app syncs bookmarks from the reader view every 30 seconds."
APP_OBSERVATION = "The app syncs bookmarks every 60 seconds on every platform."


async def test_the_app_scope_does_not_rewrite_the_ios_observation(client, llm, bank_id, settled):
    llm.on_step("extract_facts", contains="reader view").returns(
        extracted(fact("On iOS the sync runs from the reader view every 30 seconds", entities=["iOS"]))
    )
    llm.on_step("consolidate").answers_with(observes(IOS_OBSERVATION))
    await client.aretain(
        bank_id=bank_id, content="On iOS the sync runs from the reader view every 30 seconds.", tags=IOS
    )
    await settled(bank_id)

    llm.reset()
    llm.on_step("extract_facts", contains="every platform").returns(
        extracted(fact("On every platform the sync interval is 60 seconds", entities=["app"]))
    )

    def rewrite_whatever_is_shown(request) -> Consolidation:
        ids = fact_ids_in(request.all_text)
        shown = shown_observations(request)
        if shown:
            return Consolidation(
                updates=[
                    ObservationUpdate(text=APP_OBSERVATION, observation_id=oid, source_fact_ids=ids)
                    for oid in shown.values()
                ]
            )
        return Consolidation(creates=[Observation(text=APP_OBSERVATION, source_fact_ids=ids)])

    llm.on_step("consolidate").answers_with(rewrite_whatever_is_shown)
    await client.aretain(bank_id=bank_id, content="On every platform the sync interval is 60 seconds.", tags=APP)
    await settled(bank_id)

    memories = await client.memory.list_memories(bank_id, limit=100)
    observations = {o.text: o for o in memories.items if o.fact_type == "observation"}
    assert sorted((text, sorted(o.tags)) for text, o in observations.items()) == sorted(
        [(IOS_OBSERVATION, sorted(IOS)), (APP_OBSERVATION, APP)]
    )

    ios = await client.aget_memory(bank_id=bank_id, memory_id=observations[IOS_OBSERVATION].id)
    assert [s.text for s in ios.source_memories or []] == [
        m.text for m in memories.items if m.fact_type == "world" and "reader view" in m.text
    ]
