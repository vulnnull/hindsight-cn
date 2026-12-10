"""A chunk cut from a longer document is labelled with its place in it, not "1/1" (#7305)."""

import dataclasses
import json
import re
from datetime import datetime, timezone

import pytest


@pytest.fixture
def _small_chunks(memory, monkeypatch):
    # The engine copies the server config once at start, so an env var set here would not reach it.
    config = memory._config_resolver._global_config
    small = dataclasses.replace(
        config, retain_chunk_size=1000, enable_auto_consolidation=False, enable_observations=False
    )
    monkeypatch.setattr(memory._config_resolver, "_global_config", small)


def _labels(memory, seen: int) -> list[str]:
    calls = memory._retain_llm_config._provider_impl.get_mock_calls()[seen:]
    prompts = [c["messages"][-1]["content"] for c in calls if c.get("scope") == "retain_extract_facts"]
    return sorted(m.group(1) for p in prompts if (m := re.search(r"^Chunk: (\d+/\d+)$", p, re.M)))


def _conversation(*messages: str) -> str:
    return json.dumps([{"role": "user", "content": m} for m in messages])


def _calls(memory) -> int:
    return len(memory._retain_llm_config._provider_impl.get_mock_calls())


@pytest.mark.asyncio
@pytest.mark.memory_backend_incompatible
async def test_each_chunk_is_labelled_with_its_place_in_its_document(memory, request_context, _small_chunks):
    bank_id = f"test_chunk_label_{datetime.now(timezone.utc).timestamp()}"
    seen = _calls(memory)
    try:
        long_doc = {"content": _conversation(*(f"turn {i} " + "word " * 180 for i in range(5))), "document_id": "long"}
        short_doc = {"content": "Alice moved to Rome.", "document_id": "short"}
        await memory.retain_batch_async(
            bank_id=bank_id, contents=[long_doc, short_doc], request_context=request_context
        )
        labels = _labels(memory, seen)
        total = len(labels) - 1
        assert total > 1, labels
        assert labels == sorted([f"{i}/{total}" for i in range(1, total + 1)] + ["1/1"]), labels
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
@pytest.mark.memory_backend_incompatible
async def test_an_appended_chunk_is_labelled_with_its_place_in_the_document(memory, request_context, _small_chunks):
    bank_id = f"test_chunk_label_append_{datetime.now(timezone.utc).timestamp()}"
    try:
        first = {"content": _conversation(*(f"turn {i} " + "word " * 180 for i in range(4))), "document_id": "c"}
        await memory.retain_batch_async(bank_id=bank_id, contents=[first], request_context=request_context)
        seen = _calls(memory)
        reply = {"content": _conversation("reply " * 180), "document_id": "c", "update_mode": "append"}
        await memory.retain_batch_async(bank_id=bank_id, contents=[reply], request_context=request_context)
        labels = _labels(memory, seen)
        # The append reads back only the last stored chunks; the label still counts the whole document.
        assert labels, labels
        for label in labels:
            index, total = map(int, label.split("/"))
            assert 3 < index <= total, labels
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
@pytest.mark.memory_backend_incompatible
async def test_a_slice_of_an_oversized_document_continues_the_documents_numbering(memory, request_context, monkeypatch):
    # A small budget cuts the document into slices retained one at a time; none knows the total. The
    # budget is read off the live server config object, so it is patched in place, not replaced.
    cfg = memory._config_resolver._global_config
    monkeypatch.setattr(cfg, "retain_chunk_size", 1000)
    monkeypatch.setattr(cfg, "retain_batch_tokens", 600)
    monkeypatch.setattr(cfg, "enable_auto_consolidation", False)
    monkeypatch.setattr(cfg, "enable_observations", False)
    bank_id = f"test_chunk_label_slices_{datetime.now(timezone.utc).timestamp()}"
    seen = _calls(memory)
    try:
        doc = {"content": _conversation(*(f"turn {i} " + "word " * 180 for i in range(8))), "document_id": "big"}
        await memory.retain_batch_async(bank_id=bank_id, contents=[doc], request_context=request_context)
        calls = memory._retain_llm_config._provider_impl.get_mock_calls()[seen:]
        prompts = [c["messages"][-1]["content"] for c in calls if c.get("scope") == "retain_extract_facts"]
        places = [m.group(1) for p in prompts if (m := re.search(r"^Chunk: (\d+) of a longer document$", p, re.M))]
        assert len(places) == len(prompts) > 2, prompts
        assert sorted(map(int, places)) == list(range(1, len(places) + 1)), places
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
