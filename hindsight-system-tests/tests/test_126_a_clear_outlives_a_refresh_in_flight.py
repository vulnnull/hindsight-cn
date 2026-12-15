"""A refresh that started before a clear does not undo it.

A refresh reads the page, spends its model calls on that copy, then writes. A clear
that landed during those calls used to be undone by that write: the refresh put back
text built from the page as it was before the clear (#7454). The write is now a
compare-and-set on the content the refresh started from; when the page moved, the
refresh writes nothing and runs again on the page as it is now.

The held reflect fixes the order: the clear lands while the first run is parked in
its first model call. The two runs answer differently, so the final content says
which one wrote it.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests import LLMStub, reflect_loop
from hindsight_system_tests.payloads import consolidation, extracted, fact
from hindsight_system_tests.rulebook import ToolCall

pytestmark = pytest.mark.asyncio

FIRST = "Alice lives in Berlin."
STALE = "Alice lives in Berlin. Written by the run that started before the clear."
FRESH = "Alice lives in Berlin. Written by the run that read the cleared page."

#: Every reflect run opens with a forced turn offering only this tool.
_OPENING_TOOLS = ("search_mental_models",)


@pytest.fixture
async def model(client, llm, bank_id, settled) -> str:
    llm.on_step("extract_facts").returns(
        extracted(fact("Alice moved to Berlin", who="Alice", entities=["Alice", "Berlin"]))
    )
    llm.on_step("consolidate").returns(consolidation())
    reflect_loop(llm, answer=FIRST)
    await client.aretain(bank_id=bank_id, content="Alice moved to Berlin.")
    await settled(bank_id)

    created = await client.mental_models.create_mental_model(
        bank_id, {"name": "Housing", "source_query": "Where does Alice live?", "trigger": {"mode": "full"}}
    )
    await settled(bank_id)
    return created.mental_model_id


def _answer_by_run(llm: LLMStub) -> None:
    """``reflect_loop``, except the first run answers STALE and every later one FRESH."""

    def answer() -> str:
        runs = sum(1 for call in llm.calls if call.tools == _OPENING_TOOLS)
        return STALE if runs <= 1 else FRESH

    llm.on_step("reflect", tool="done").answers_with_tool_call(lambda _r: ToolCall("done", {"answer": answer()}))
    llm.on_step("reflect", tool="answer_ready").returns_tool_call("answer_ready", answer_found=True)
    llm.on_step("reflect").calls_the_offered_tool(query="system test")
    llm.on_step("reflect").answers_text_with(lambda _r: answer())


async def test_a_refresh_that_started_before_a_clear_does_not_undo_it(client, llm, bank_id, model, settled):
    assert (await client.mental_models.get_mental_model(bank_id, model)).content.strip() == FIRST

    llm.reset()
    _answer_by_run(llm)

    async with llm.hold("reflect") as held:
        operation = (await client.mental_models.refresh_mental_model(bank_id, model)).operation_id
        await held.reached()
        await client.mental_models.clear_mental_model(bank_id, model)

    await settled(bank_id)

    after = await client.mental_models.get_mental_model(bank_id, model)
    assert after.content.strip() == FRESH, "the run that read the page before the clear wrote over it"
    status = await client.operations.get_operation_status(bank_id, operation)
    assert status.status == "completed", "the refresh must still finish, on the cleared page"
