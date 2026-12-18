"""Reflect that may say nothing: a memory watcher asks at every step, and most steps it must stay silent.

A watcher beside a coding agent asks reflect, at each thing the agent does, whether memory holds
something the agent must hear, allowing no answer (``abstain``). ``abstain`` only allows the empty
answer: reflect retrieves and reasons as it always does on the decision-orchestrated path, and a
closing ``done`` that found nothing comes back as ``abstained`` instead of a failure.

The decision model is server-level, so the server under test is ``typesafe_server``.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator

import pytest

from hindsight_system_tests import wait_until_settled
from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

QUESTION = "Does my change to parse_quantity go against a recorded decision?"
NOTE = "Memory suffixes are binary: K is 1024, not 1000."


@pytest.fixture
async def decision_bank(typesafe_client, client, llm) -> AsyncIterator[str]:
    """A bank on the TypeSafe server holding one decision about parse_quantity.

    Asks for ``client`` only to have the main server running: it consolidates this bank.
    """
    bank = f"systest-{uuid.uuid4().hex[:12]}"
    llm.on_step("extract_facts").returns(
        extracted(
            fact("parse_quantity reads memory suffixes as binary, K is 1024", entities=["parse_quantity"]),
            fact("parse_quantity reads disk suffixes as decimal, M is 1000000", entities=["parse_quantity"]),
        )
    )
    llm.on_step("consolidate").returns(consolidation())
    await typesafe_client.aretain(
        bank_id=bank, content="We decided parse_quantity memory units are binary, disk decimal."
    )
    await wait_until_settled(typesafe_client, bank)
    yield bank
    with contextlib.suppress(Exception):
        await typesafe_client.banks.delete_bank(bank)


@pytest.fixture(autouse=True)
def _round_query(llm):
    """Reflect rewrites the request into one search before the first round; the stub answers it."""
    llm.on_step("reflect_round_query").returns_text("parse_quantity units")


async def test_a_reflect_that_finds_nothing_comes_back_empty(typesafe_client, llm, stubs, decision_bank):
    """The loop runs as for any reflect; its closing "nothing found" is silence, not a sentence."""
    stubs.rerank.cut_level = 5
    llm.on_step("reflect", tool="done").returns_tool_call("done", answer="", answer_found=False)

    response = await typesafe_client.areflect(bank_id=decision_bank, query=QUESTION, abstain=True)

    assert response.abstained and response.text == ""


async def test_a_reflect_that_finds_the_decision_answers_with_its_memories(typesafe_client, llm, stubs, decision_bank):
    stubs.rerank.cut_level = 5
    llm.on_step("reflect", tool="done").returns_tool_call("done", answer=NOTE)

    response = await typesafe_client.areflect(
        bank_id=decision_bank,
        query=QUESTION,
        context="I changed parse_quantity to read K as 1000.",
        abstain=True,
        include_facts=True,
    )

    assert not response.abstained and response.text == NOTE
    assert response.based_on and response.based_on.memories, "the note carries the memories it came from"
    assert any("I changed parse_quantity to read K as 1000." in c.all_text for c in llm.calls), (
        "the context reaches reflect"
    )


async def test_without_abstain_the_same_request_answers(typesafe_client, llm, stubs, decision_bank):
    """An ordinary reflect with the same answer is unchanged: abstain only allows silence."""
    stubs.rerank.cut_level = 5
    llm.on_step("reflect", tool="done").returns_tool_call("done", answer=NOTE)

    response = await typesafe_client.areflect(bank_id=decision_bank, query=QUESTION)

    assert not response.abstained and response.text == NOTE
