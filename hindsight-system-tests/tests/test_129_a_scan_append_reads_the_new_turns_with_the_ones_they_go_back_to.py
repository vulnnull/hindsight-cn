"""An append to a scan-chunked conversation reads only its new turns, shown with the earlier turns they go back to.

Scan stores a conversation as one chunk. Before #7736 an append re-cut that chunk with the new turn, so every
append re-split and re-extracted the whole conversation: its cost grew with the conversation. Now a conversation
past ``APPEND_CHUNK_CHARS`` keeps its chunk as stored and the new turns start their own. Reading only those turns
loses what they refer to when they go back to an earlier task without naming it, so one call picks the earlier
turns they continue, wherever they are, and extraction sees them as context. Four things must hold together:

- the stored conversation is not split or extracted again; only the new turn is;
- the pick call reads the outline of the earlier turns and the new turn in full;
- the picked turns, and only those, reach the new turn's extraction as context;
- the stored chunk and its facts are kept, and the new turn's fact is added next to them.
"""

from __future__ import annotations

import json
import re

import pytest
from pydantic import BaseModel

from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

TURNS = 12
TASK_STARTS = [0, 6]
# Long enough that the stored conversation is over the 4,000-character append chunk.
CONVERSATION = "\n".join(
    json.dumps(
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"{'TaskAlpha' if i < TASK_STARTS[1] else 'TaskBeta'} turn Turn{i:02d}: " + "details " * 50,
        }
    )
    for i in range(TURNS)
)
# Goes back to the first task without naming it.
FOLLOW_UP = json.dumps({"role": "user", "content": "Turn12: about the earlier thing, it still fails."})
PICKED = [0, 1]

_TURN = re.compile(r"Turn(\d{2})")


class Split(BaseModel):
    starts: list[int]


class Related(BaseModel):
    turns: list[int]


@pytest.fixture
async def appended(client, llm, bank_id, settled) -> str:
    await client.acreate_bank(bank_id=bank_id, name="Alice")
    await client.banks.update_bank_config(bank_id, {"updates": {"retain_chunking": "scan"}})

    def one_fact_naming_the_task(request):
        name = next(t for t in ("TaskAlpha", "TaskBeta") if t in request.all_text)
        return extracted(fact(f"Worked on {name}", who="Alice", entities=["Alice"]))

    llm.on_step("scan_split").returns(Split(starts=TASK_STARTS))
    llm.on_step("scan_relate").returns(Related(turns=PICKED))
    # The follow-up's own rule first: its prompt also carries TaskAlpha, in the picked context.
    llm.on_step("extract_facts", contains="Turn12").returns(
        extracted(fact("Followed up on TaskAlpha: it still fails", who="Alice", entities=["Alice"]))
    )
    llm.on_step("extract_facts").answers_with(one_fact_naming_the_task)
    llm.on_step("consolidate").returns(consolidation())

    await client.aretain(bank_id=bank_id, content=CONVERSATION, document_id="talk")
    await settled(bank_id)
    await client.aretain(bank_id=bank_id, content=FOLLOW_UP, document_id="talk", update_mode="append")
    await settled(bank_id)
    return bank_id


async def test_only_the_new_turn_is_extracted_and_nothing_is_split_again(llm, appended):
    assert len(llm.prompts_for("scan_split")) == 1, "the stored conversation must not be split again"
    follow_ups = [p for p in llm.prompts_for("extract_facts") if "Turn12" in p]
    assert len(follow_ups) == 1
    earlier = [p for p in llm.prompts_for("extract_facts") if "Turn12" not in p]
    assert len(earlier) == 2, "the two tasks are extracted once, by the first retain only"


async def test_the_pick_call_reads_the_earlier_outline_and_the_new_turn(llm, appended):
    (prompt,) = llm.prompts_for("scan_relate")
    earlier, new = prompt.split("NEW TURNS:")

    assert [int(t) for t in _TURN.findall(earlier)] == list(range(TURNS))
    assert [int(t) for t in _TURN.findall(new)] == [12]


async def test_the_picked_turns_and_only_those_reach_the_new_turns_extraction(llm, appended):
    (prompt,) = [p for p in llm.prompts_for("extract_facts") if "Turn12" in p]

    assert sorted({int(t) for t in _TURN.findall(prompt)}) == [*PICKED, 12]


async def test_the_stored_chunk_and_its_facts_are_kept(client, appended):
    chunks = await client.documents.list_document_chunks(appended, "talk")
    memories = await client.memory.list_memories(appended, limit=200)

    assert [c.chunk_text for c in sorted(chunks.items, key=lambda c: c.chunk_index)] == [CONVERSATION, FOLLOW_UP]
    assert sorted((m.fact_type, m.text) for m in memories.items) == sorted(
        ("world", f"{text} | Involving: Alice")
        for text in ("Worked on TaskAlpha", "Worked on TaskBeta", "Followed up on TaskAlpha: it still fails")
    )
