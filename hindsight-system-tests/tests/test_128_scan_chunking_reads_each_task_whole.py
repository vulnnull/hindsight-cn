"""A bank on scan chunking reads each task of a conversation whole, and still cuts prose by size.

Fixed chunking cuts every retain_chunk_size characters, so a task's request, attempts and verdict land in different
extraction calls. With ``retain_chunking: scan`` a conversation (JSON lines of turns) gets one call that says where
each task starts, then one extraction call per task with every turn of it. Three things must hold together:

- the conversation is split once, and each task reaches the model whole, never mixed with the next one;
- the stored document is what was sent, in one chunk, and its facts are recallable;
- prose on the same bank is not a conversation: it is chunked by size exactly as before, with no split call.
"""

from __future__ import annotations

import json
import re

import pytest
from pydantic import BaseModel

from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

CHUNK_SIZE = 200
TURNS = 12
TASK_STARTS = [0, 6]

# Each turn names its task and its own index, so a prompt shows exactly which turns reached the model.
CONVERSATION = "\n".join(
    json.dumps(
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"{'TaskAlpha' if i < TASK_STARTS[1] else 'TaskBeta'} turn Turn{i:02d}: " + "details " * 30,
        }
    )
    for i in range(TURNS)
)
PROSE = " ".join(f"Prose{i:03d} is a sentence about Alice and Berlin and the cello." for i in range(30))

_TURN = re.compile(r"Turn(\d{2})")
_PROSE = re.compile(r"Prose\d{3}")


class Split(BaseModel):
    starts: list[int]


@pytest.fixture
async def scan_bank(client, llm, bank_id, settled) -> str:
    await client.acreate_bank(bank_id=bank_id, name="Alice")
    await client.banks.update_bank_config(
        bank_id, {"updates": {"retain_chunking": "scan", "retain_chunk_size": CHUNK_SIZE}}
    )

    def one_fact_naming_the_task(request):
        """A fact naming the task (or the prose sentence) the call was shown."""
        text = request.all_text
        name = next((t for t in ("TaskAlpha", "TaskBeta") if t in text), None) or _PROSE.findall(text)[0]
        return extracted(fact(f"Worked on {name}", who="Alice", entities=["Alice"]))

    llm.on_step("scan_split").returns(Split(starts=TASK_STARTS))
    llm.on_step("extract_facts").answers_with(one_fact_naming_the_task)
    llm.on_step("consolidate").returns(consolidation())

    await client.aretain(bank_id=bank_id, content=CONVERSATION, document_id="talk")
    await client.aretain(bank_id=bank_id, content=PROSE, document_id="prose")
    await settled(bank_id)
    return bank_id


async def test_the_conversation_is_split_once_and_each_task_reaches_the_model_whole(llm, scan_bank):
    assert len(llm.prompts_for("scan_split")) == 1, "prose must not be sent to the split call"

    turns_seen = [[int(t) for t in _TURN.findall(p)] for p in llm.prompts_for("extract_facts") if "Turn" in p]
    assert sorted(turns_seen) == [list(range(0, 6)), list(range(6, TURNS))]


async def test_the_conversation_is_stored_as_sent_in_one_chunk(client, scan_bank):
    document = await client.documents.get_document(scan_bank, "talk")
    chunks = await client.documents.list_document_chunks(scan_bank, "talk")

    assert document.original_text == CONVERSATION
    assert chunks.total == 1
    assert chunks.items[0].chunk_text == CONVERSATION


async def test_prose_on_the_same_bank_is_chunked_by_size(client, llm, scan_bank):
    chunks = await client.documents.list_document_chunks(scan_bank, "prose")
    prose_prompts = [p for p in llm.prompts_for("extract_facts") if "Turn" not in p]

    assert chunks.total > 1
    assert len(prose_prompts) == chunks.total


async def test_each_task_and_prose_chunk_is_one_stored_fact(client, scan_bank):
    memories = await client.memory.list_memories(scan_bank, limit=200)
    prose_chunks = await client.documents.list_document_chunks(scan_bank, "prose")
    # One fact per extraction call: one per task of the conversation, one per prose chunk (named by its first
    # sentence, which is what the scripted extraction reads).
    names = ["TaskAlpha", "TaskBeta", *(_PROSE.findall(c.chunk_text)[0] for c in prose_chunks.items)]

    assert sorted((item.fact_type, item.text) for item in memories.items) == sorted(
        ("world", f"Worked on {name} | Involving: Alice") for name in names
    )
