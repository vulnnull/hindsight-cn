"""A bank's own text reaches the model exactly as written, braces and all (#7688).

A bank carries three pieces of free text that end up inside the pipeline's
prompts: the observations mission (consolidation), the custom extraction
instructions (retain) and the reflect mission. People write JSON into them —
"shape each record like {"user": {"prefs": ...}}" — and the server once read that
text as part of a prompt template. Nested braces then lost one brace, a literal
`{{x}}` turned into `{x}`, the reflect mission and retain instructions arrived with
every brace doubled, and a three-deep object made every consolidation of the bank
fail before any model call, so its facts never became observations.

One bank holds all three, so the story covers each pipeline and the hand-off
between them: the facts retain extracts under its instructions are the ones
consolidation must still turn into an observation, under its own mission.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests import reflect_loop
from hindsight_system_tests.payloads import extracted, fact, observes

pytestmark = pytest.mark.asyncio

OBSERVATIONS_MISSION = 'Keep one observation per record, shaped like {"user": {"prefs": {"theme": "dark"}}}.'
CUSTOM_INSTRUCTIONS = 'Extract settings as {"setting": {"name": "...", "value": "..."}} and keep {{literal}} as is.'
REFLECT_MISSION = 'Answer as JSON like {"answer": "..."}, and never print {facts_text}.'

OBSERVATION = "Alice prefers the dark theme"
ANSWER = "Alice prefers the dark theme."


def _carry_verbatim(prompts: list[str], text: str, opening: str) -> None:
    """Every prompt that carries the text carries all of it, unchanged.

    `opening` is the text up to its first brace, so a prompt that holds a mangled
    copy — a brace lost or doubled — is still found and fails, rather than being
    skipped as a prompt that never carried the text.
    """
    carrying = [prompt for prompt in prompts if opening in prompt]
    assert carrying, f"no prompt carried {opening!r}"
    for prompt in carrying:
        assert text in prompt, f"the text reached the model changed: {prompt[prompt.index(opening) :][:200]!r}"


async def test_bank_text_with_braces_reaches_every_step_as_written(client, llm, bank_id, settled):
    await client.banks.update_bank_config(
        bank_id,
        {
            "updates": {
                "observations_mission": OBSERVATIONS_MISSION,
                "retain_extraction_mode": "custom",
                "retain_custom_instructions": CUSTOM_INSTRUCTIONS,
                "reflect_mission": REFLECT_MISSION,
            }
        },
    )
    llm.on_step("extract_facts").returns(
        extracted(fact("Alice switched her editor to the dark theme", who="Alice", entities=["Alice"]))
    )
    llm.on_step("consolidate").answers_with(observes(OBSERVATION))

    await client.aretain(bank_id=bank_id, content="Alice switched her editor to the dark theme.")
    await settled(bank_id)

    _carry_verbatim(llm.prompts_for("extract_facts"), CUSTOM_INSTRUCTIONS, "Extract settings as ")
    _carry_verbatim(llm.prompts_for("consolidate"), OBSERVATIONS_MISSION, "Keep one observation per record")
    memories = await client.memory.list_memories(bank_id, limit=100)
    assert [m.text for m in memories.items if m.fact_type == "observation"] == [OBSERVATION], (
        "consolidation under a mission holding nested JSON must still write its observation"
    )

    reflect_loop(llm, answer=ANSWER)
    response = await client.areflect(bank_id=bank_id, query="Which theme does Alice prefer?")

    assert response.text == ANSWER
    _carry_verbatim(llm.prompts_for("reflect"), REFLECT_MISSION, "Answer as JSON like ")
