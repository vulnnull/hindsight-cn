"""A chain's primary writing page edits that miss the page still gets the page refreshed.

A delta refresh asks the model for edits addressed to the page's sections. An edit naming
a section the page does not have reaches nothing, so the reply is unusable — but to the
transport it is a normal answer. The failover chain only moved on for errors and empty
replies, so it asked the same model again with a correction, and when that model missed
again the refresh failed while the next member was never asked (#7313).

The server chains two stub models. Member 0 always names a section that does not exist;
member 1 adds a real one. The refresh must land member 1's edit on the first ask, with no
correction re-ask spent on member 0.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests import reflect_loop, wait_until_settled
from hindsight_system_tests.payloads import DeltaOperations, RemoveBlock, add_section, consolidation, extracted, fact
from hindsight_system_tests.rulebook import ChatRequest
from hindsight_system_tests.steps import anchor_for

pytestmark = pytest.mark.asyncio

QUERY = "What are the rules for deploying the checkout service?"
REVIEWER = "Every checkout deploy needs a second reviewer."
CANARY = "A checkout deploy must pass 30 minutes in canary."
PAGE = f"## Checkout deploys\n\n{REVIEWER}"

MISSES_THE_PAGE = DeltaOperations(operations=[RemoveBlock(section_id="no-such-section", block_id="no-such-block")])


def _by_member(request: ChatRequest) -> DeltaOperations:
    """Member 0 (``stub-echo``) edits a section the page lacks; member 1 adds one."""
    return MISSES_THE_PAGE if request.model == "stub-echo" else add_section("Canary", CANARY)


async def test_an_edit_that_misses_the_page_is_answered_by_the_next_member(chain_client, llm, chain_bank):
    client, bank_id = chain_client, chain_bank
    # Consolidation runs on the chain too and is awaited; the page refreshes only when asked.
    llm.on_step("consolidate").returns(consolidation())
    llm.on_step("extract_facts", contains=REVIEWER).returns(extracted(fact(REVIEWER, entities=["checkout"])))
    await client.aretain(bank_id=bank_id, content=REVIEWER)
    reflect_loop(llm, answer=PAGE, query=QUERY)
    created = await client.mental_models.create_mental_model(
        bank_id,
        {
            "name": "Checkout deploys",
            "source_query": QUERY,
            "trigger": {
                "mode": "delta",
                "fact_types": ["world"],
                "exclude_mental_models": True,
                "refresh_after_consolidation": False,
            },
        },
    )
    await wait_until_settled(client, bank_id)

    llm.reset()
    llm.on_step("consolidate").returns(consolidation())
    llm.on_step("extract_facts", contains=CANARY).returns(extracted(fact(CANARY, entities=["checkout"])))
    await client.aretain(bank_id=bank_id, content=CANARY)
    await wait_until_settled(client, bank_id)
    reflect_loop(llm, answer=CANARY, query=QUERY)
    llm.on_step("mental_model_delta").answers_with(_by_member)
    await client.mental_models.refresh_mental_model(bank_id, created.mental_model_id)
    await wait_until_settled(client, bank_id)

    page = await client.mental_models.get_mental_model(bank_id, created.mental_model_id, detail="full")
    assert page.content.strip() == f"{PAGE}\n\n## Canary\n\n{CANARY}"
    # One ask: member 0's unusable edit went to member 1, not back to member 0 with a correction.
    anchor = anchor_for("mental_model_delta")
    assert [call.model for call in llm.calls if anchor in call.all_text] == ["stub-echo", "stub-model"]
