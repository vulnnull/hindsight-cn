"""A queued append that runs again must not append its text a second time (#7444).

The worker runs an operation again when it died before marking it completed, and when a later part
of the retain failed. The first run may already have written the document by then, so the body the
second run reads as its base ends with the very turn it is about to append.
"""

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from hindsight_api.config import clear_config_cache
from hindsight_api.engine.memories import set_memories
from hindsight_api.engine.memories.base import DOC_META_APPLIED_APPENDS
from hindsight_api.engine.providers.mock_llm import MockLLM
from hindsight_api.engine.response_models import LLMCallResult, TokenUsage
from hindsight_api.engine.retain.fold import FoldMemberRef
from tests.test_memories_extension import InMemoryMemories

# The appends wait in the shared async_operations table, where a concurrent worker test could claim them.
pytestmark = pytest.mark.xdist_group("worker_tests")

DOCUMENT = "conversation"


def _turn(number: int, words: int = 8) -> dict:
    said = " ".join(f"Turn {number} fact {k}: bed {number} gets watered on day {k}." for k in range(words))
    return {"role": "user", "content": said, "source_message_id": f"m{number}"}


async def _queue_append(memory, request_context, bank_id: str, turns: list[dict]) -> dict:
    """Queue an append without running it; returns the child task a worker would claim."""
    backend = memory._task_backend
    memory._task_backend = MagicMock(submit_task=AsyncMock())
    try:
        await memory.submit_async_retain(
            bank_id=bank_id,
            contents=[{"content": json.dumps(turns), "document_id": DOCUMENT, "update_mode": "append"}],
            request_context=request_context,
        )
        return memory._task_backend.submit_task.await_args.args[0]
    finally:
        memory._task_backend = backend


async def _messages(memory, bank_id: str, request_context) -> list[str]:
    document = await memory.get_document(DOCUMENT, bank_id, request_context=request_context)
    return [turn["source_message_id"] for turn in json.loads(document["original_text"])]


async def _wait_for(check: Callable[[], Awaitable[bool]], what: str) -> None:
    """Poll until an earlier batch's commit is visible, so the failure lands after it."""
    for _ in range(200):
        if await check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


async def _facts(memory, bank_id: str, request_context) -> list[str]:
    page = await memory.list_memory_units(bank_id, document_id=DOCUMENT, limit=1000, request_context=request_context)
    # The mock model also returns the prompt's own lines ("Chunk: 1/3", "Context: none") as facts.
    return sorted(item["text"] for item in page["items"] if item["text"].startswith("Turn "))


async def _has_fact(memory, bank_id: str, request_context, prefix: str) -> bool:
    return any(prefix in fact for fact in await _facts(memory, bank_id, request_context))


@pytest_asyncio.fixture
async def bank_id(memory, request_context):
    config = memory._config_resolver._global_config
    saved = {
        name: getattr(config, name)
        for name in (
            "enable_auto_consolidation",
            "retain_chunk_size",
            "retain_structured_chunk_size",
            "retain_chunk_batch_size",
        )
    }
    config.enable_auto_consolidation = False
    # One turn per chunk, one chunk per transaction.
    config.retain_chunk_size = config.retain_structured_chunk_size = 600
    config.retain_chunk_batch_size = 1
    bank_id = f"append-retry-{uuid.uuid4().hex[:8]}"
    yield bank_id
    for name, value in saved.items():
        setattr(config, name, value)
    await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_turns", [0, 1, 6], ids=["new-document", "one-chunk", "many-chunks"])
async def test_an_append_run_again_after_it_was_written_changes_nothing(memory, request_context, bank_id, stored_turns):
    """The worker died between the document's commit and marking the operation completed."""
    if stored_turns:
        await memory._handle_batch_retain(
            await _queue_append(memory, request_context, bank_id, [_turn(n) for n in range(stored_turns)])
        )
    task = await _queue_append(memory, request_context, bank_id, [_turn(90)])

    await memory._handle_batch_retain(task)
    expected = [f"m{n}" for n in range(stored_turns)] + ["m90"]
    assert await _messages(memory, bank_id, request_context) == expected
    facts = await _facts(memory, bank_id, request_context)

    await memory._handle_batch_retain(task)

    assert await _messages(memory, bank_id, request_context) == expected
    assert await _facts(memory, bank_id, request_context) == facts


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_turns", [0, 6], ids=["new-document", "many-chunks"])
async def test_an_append_that_failed_halfway_is_finished_not_repeated(
    memory, request_context, bank_id, monkeypatch, stored_turns
):
    """The model call failed for a later batch of chunks, after the first batch was committed."""
    if stored_turns:
        await memory._handle_batch_retain(
            await _queue_append(memory, request_context, bank_id, [_turn(n) for n in range(stored_turns)])
        )
    appended = [_turn(n) for n in range(90, 96)]
    task = await _queue_append(memory, request_context, bank_id, appended)

    call = MockLLM.call

    async def fail_on_the_last_turn(self, *args, **kwargs):
        if kwargs.get("scope") == "retain_extract_facts" and "Turn 95 fact 1" in json.dumps(kwargs.get("messages")):
            await _wait_for(lambda: _has_fact(memory, bank_id, request_context, "Turn 90 "), "the first batch's commit")
            raise RuntimeError("provider returned 503")
        return await call(self, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(MockLLM, "call", fail_on_the_last_turn)
        with pytest.raises(Exception, match="503"):
            await memory._handle_batch_retain(task)

    assert any("Turn 90 " in fact for fact in await _facts(memory, bank_id, request_context)), "fixture precondition"

    await memory._handle_batch_retain(task)

    expected = [f"m{n}" for n in range(stored_turns)] + [turn["source_message_id"] for turn in appended]
    assert await _messages(memory, bank_id, request_context) == expected
    facts = await _facts(memory, bank_id, request_context)
    assert len(facts) == len(set(facts))
    for number in range(90, 96):
        assert any(f"Turn {number} " in fact for fact in facts), f"turn {number} was never extracted"


@pytest.mark.asyncio
async def test_an_append_whose_first_batch_had_no_facts_is_not_repeated(memory, request_context, bank_id, monkeypatch):
    """A first batch with no facts writes the body through its own path, which must mark it too."""
    appended = [_turn(n) for n in range(90, 96)]
    task = await _queue_append(memory, request_context, bank_id, appended)

    async def no_facts_then_fail(self, *args, **kwargs):
        if "Turn 95 fact 1" in json.dumps(kwargs.get("messages")):

            async def body_written() -> bool:
                document = await memory.get_document(DOCUMENT, bank_id, request_context=request_context)
                return bool(document and document.get("original_text"))

            await _wait_for(body_written, "the first batch's commit")
            raise RuntimeError("provider returned 503")
        return LLMCallResult(content={"facts": []}, usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2))

    with monkeypatch.context() as patched:
        patched.setattr(MockLLM, "call", no_facts_then_fail)
        with pytest.raises(Exception, match="503"):
            await memory._handle_batch_retain(task)

    expected = [turn["source_message_id"] for turn in appended]
    assert await _messages(memory, bank_id, request_context) == expected, "fixture precondition"

    await memory._handle_batch_retain(task)

    assert await _messages(memory, bank_id, request_context) == expected


def _fold(tasks: list[dict]) -> dict:
    """What the worker hands over after folding the later tasks into the first."""
    return {
        **tasks[0],
        "contents": [item for task in tasks for item in task["contents"]],
        "_fold_members": [
            FoldMemberRef(operation_id=task["operation_id"], items_count=len(task["contents"])).to_payload()
            for task in tasks
        ],
    }


@pytest.mark.asyncio
async def test_folded_appends_run_again_in_another_fold_are_applied_once(memory, request_context, bank_id):
    """A retry folds what is queued at that moment: fewer of the same appends, or a new one as well."""
    first, second, third, later = [
        await _queue_append(memory, request_context, bank_id, [_turn(number)]) for number in (90, 91, 92, 93)
    ]
    await memory._handle_batch_retain(_fold([first, second, third]))
    assert await _messages(memory, bank_id, request_context) == ["m90", "m91", "m92"]

    await memory._handle_batch_retain(_fold([first, second]))
    await memory._handle_batch_retain(_fold([third, later]))

    assert await _messages(memory, bank_id, request_context) == ["m90", "m91", "m92", "m93"]
    facts = await _facts(memory, bank_id, request_context)
    assert len(facts) == len(set(facts))
    for number in range(90, 94):
        assert any(f"Turn {number} " in fact for fact in facts), f"turn {number} was never extracted"


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_turns", [0, 6], ids=["new-document", "many-chunks"])
async def test_an_oversized_append_run_again_is_not_repeated(
    memory, request_context, bank_id, monkeypatch, stored_turns
):
    """An append over the batch token limit is cut into slices that all carry the whole body."""
    if stored_turns:
        await memory._handle_batch_retain(
            await _queue_append(memory, request_context, bank_id, [_turn(n) for n in range(stored_turns)])
        )
    monkeypatch.setenv("HINDSIGHT_API_RETAIN_BATCH_TOKENS", "300")
    clear_config_cache()
    appended = [_turn(n) for n in range(90, 96)]
    task = await _queue_append(memory, request_context, bank_id, appended)

    await memory._handle_batch_retain(task)
    expected = [f"m{n}" for n in range(stored_turns)] + [turn["source_message_id"] for turn in appended]
    assert await _messages(memory, bank_id, request_context) == expected

    await memory._handle_batch_retain(task)

    assert await _messages(memory, bank_id, request_context) == expected
    facts = await _facts(memory, bank_id, request_context)
    assert len(facts) == len(set(facts))
    for number in range(90, 96):
        assert any(f"Turn {number} " in fact for fact in facts), f"turn {number} was never extracted"


@pytest.mark.asyncio
async def test_two_appends_of_the_same_text_are_both_kept(memory, request_context, bank_id):
    """The mark belongs to the operation: a caller may append the same message twice."""
    for _ in range(2):
        await memory._handle_batch_retain(await _queue_append(memory, request_context, bank_id, [_turn(90)]))

    assert await _messages(memory, bank_id, request_context) == ["m90", "m90"]


# A store that owns its documents writes the body outside any SQL transaction, so the mark rides the
# store's own record write instead of the operation row (#7522). The stub store does not replace a
# document's facts on a re-run, so these check the stored body; the suite run against a real store
# that owns its documents checks the facts with the tests above.


@pytest.fixture
def store_owned():
    store = InMemoryMemories()
    set_memories(store)
    yield store
    set_memories(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_turns", [0, 1, 6], ids=["new-document", "one-chunk", "many-chunks"])
async def test_a_store_owned_append_run_again_after_it_was_written_changes_nothing(
    memory, request_context, bank_id, store_owned, stored_turns
):
    if stored_turns:
        await memory._handle_batch_retain(
            await _queue_append(memory, request_context, bank_id, [_turn(n) for n in range(stored_turns)])
        )
    task = await _queue_append(memory, request_context, bank_id, [_turn(90)])

    await memory._handle_batch_retain(task)
    expected = [f"m{n}" for n in range(stored_turns)] + ["m90"]
    assert await _messages(memory, bank_id, request_context) == expected

    await memory._handle_batch_retain(task)

    assert await _messages(memory, bank_id, request_context) == expected


@pytest.mark.asyncio
async def test_a_store_owned_append_run_again_after_a_later_append_changes_nothing(
    memory, request_context, bank_id, store_owned
):
    """The worker died after the store write, and another append landed before the re-run.

    The later append rewrote the record's metadata, so it must have carried the earlier mark forward.
    """
    first, later = [await _queue_append(memory, request_context, bank_id, [_turn(n)]) for n in (90, 91)]
    await memory._handle_batch_retain(first)
    await memory._handle_batch_retain(later)

    await memory._handle_batch_retain(first)

    assert await _messages(memory, bank_id, request_context) == ["m90", "m91"]


@pytest.mark.asyncio
async def test_folded_store_owned_appends_run_again_in_another_fold_are_applied_once(
    memory, request_context, bank_id, store_owned
):
    first, second, third, later = [
        await _queue_append(memory, request_context, bank_id, [_turn(number)]) for number in (90, 91, 92, 93)
    ]
    await memory._handle_batch_retain(_fold([first, second, third]))

    await memory._handle_batch_retain(_fold([first, second]))
    await memory._handle_batch_retain(_fold([third, later]))

    assert await _messages(memory, bank_id, request_context) == ["m90", "m91", "m92", "m93"]


@pytest.mark.asyncio
async def test_a_store_owned_record_drops_the_marks_of_finished_appends(memory, request_context, bank_id, store_owned):
    """A mark is needed only while its operation can still run again, so the record stays bounded."""
    first, later = [await _queue_append(memory, request_context, bank_id, [_turn(n)]) for n in (90, 91)]
    await memory._handle_batch_retain(first)
    async with (await memory._get_pool()).acquire() as conn:
        await conn.execute(
            "UPDATE async_operations SET status = 'completed' WHERE operation_id = $1",
            uuid.UUID(first["operation_id"]),
        )
    # A mark no operation could carry is dropped too, not an error.
    metadata = store_owned.documents[DOCUMENT]["metadata"]
    marks = json.loads(metadata[DOC_META_APPLIED_APPENDS])
    metadata[DOC_META_APPLIED_APPENDS] = json.dumps([*marks, "not-an-operation-id"])

    await memory._handle_batch_retain(later)

    metadata = store_owned.documents[DOCUMENT]["metadata"]
    assert json.loads(metadata[DOC_META_APPLIED_APPENDS]) == [later["operation_id"]]


@pytest.mark.asyncio
async def test_two_store_owned_appends_of_the_same_text_are_both_kept(memory, request_context, bank_id, store_owned):
    """The mark belongs to the operation: a caller may append the same message twice."""
    for _ in range(2):
        await memory._handle_batch_retain(await _queue_append(memory, request_context, bank_id, [_turn(90)]))

    assert await _messages(memory, bank_id, request_context) == ["m90", "m90"]
