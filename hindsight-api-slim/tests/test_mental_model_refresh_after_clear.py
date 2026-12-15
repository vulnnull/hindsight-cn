"""A refresh in flight must not undo a clear or an edit made while it ran (#7454).

The refresh reads the page, spends its LLM call on that copy, then writes. A page
cleared (or edited) during the LLM call used to get the old text back. The write is
now a compare-and-set on the content the refresh started from: on a mismatch it
writes nothing and defers, so the worker reruns it on the page as it is now.

The fake ``reflect_async`` is the LLM call: it changes the page before answering,
so the ordering is fixed, with no sleeps.
"""

import uuid

import pytest

from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.engine.response_models import ReflectResult
from hindsight_api.worker.exceptions import DeferOperation
from tests.conftest import stub_refresh_has_sources

ORIGINAL = "# Team\n\nAlice leads platform.\n"
EDITED = "# Team\n\nWritten by hand.\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["clear", "edit"])
# A real answer takes the content write; an empty one takes the failure path,
# which must not stamp its failure on the newer page either.
@pytest.mark.parametrize("answer", ["# Team\n\nAlice leads platform. Bob joined.", ""])
async def test_change_during_refresh_survives(memory: MemoryEngine, request_context, monkeypatch, change, answer):
    bank_id = f"test-mm-7454-{uuid.uuid4().hex[:8]}"
    try:
        await memory.ensure_bank_profile(bank_id, request_context=request_context)
        mm = await memory.create_mental_model(
            bank_id=bank_id,
            name="Team",
            source_query="team?",
            content=ORIGINAL,
            trigger={"mode": "full"},
            request_context=request_context,
        )

        async def reflect_while_page_changes(**kwargs):
            if change == "clear":
                await memory.clear_mental_model(bank_id, mm["id"], request_context=request_context)
            else:
                await memory.update_mental_model(bank_id, mm["id"], content=EDITED, request_context=request_context)
            return ReflectResult.model_validate({"text": answer, "based_on": {}})

        monkeypatch.setattr(memory, "reflect_async", reflect_while_page_changes)
        stub_refresh_has_sources(monkeypatch, memory)

        before = await memory.get_mental_model(bank_id, mm["id"], request_context=request_context)
        with pytest.raises(DeferOperation):
            await memory.refresh_mental_model(
                bank_id=bank_id, mental_model_id=mm["id"], request_context=request_context
            )

        after = await memory.get_mental_model(bank_id, mm["id"], request_context=request_context)
        assert after is not None and before is not None
        if change == "clear":
            assert after["content"] == ""
            assert after["structured_content"] is None
        else:
            assert after["content"] == EDITED
        # The stale run wrote nothing at all: no watermark, no failure stamp.
        assert after["last_memory_seen_at"] == before["last_memory_seen_at"]
        assert after["last_refresh_failed_at"] is None
        assert "refresh_skipped" not in (after["reflect_response"] or {})
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
async def test_unchanged_page_still_refreshes(memory: MemoryEngine, request_context, monkeypatch):
    """The guard only fires on a real change: an untouched page takes the new text."""
    bank_id = f"test-mm-7454-ok-{uuid.uuid4().hex[:8]}"
    try:
        await memory.ensure_bank_profile(bank_id, request_context=request_context)
        mm = await memory.create_mental_model(
            bank_id=bank_id,
            name="Team",
            source_query="team?",
            content=ORIGINAL,
            trigger={"mode": "full"},
            request_context=request_context,
        )

        async def reflect(**kwargs):
            return ReflectResult.model_validate({"text": "# Team\n\nBob joined.", "based_on": {}})

        monkeypatch.setattr(memory, "reflect_async", reflect)
        stub_refresh_has_sources(monkeypatch, memory)

        refreshed = await memory.refresh_mental_model(
            bank_id=bank_id, mental_model_id=mm["id"], request_context=request_context
        )
        assert refreshed is not None
        assert "Bob joined." in refreshed["content"]
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
