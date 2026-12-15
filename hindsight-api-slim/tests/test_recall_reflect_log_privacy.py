"""Recall and reflect log the length of the query at INFO, not the user's words (#7428).

The query is personal data, and application logs usually have wider access and longer
retention than the database. The preview is still there at DEBUG.
"""

import asyncio
import logging
import uuid

import pytest

from hindsight_api.config import get_config
from hindsight_api.engine import memory_engine

SECRET = "what did Alice say about her divorce"


def _messages(caplog: pytest.LogCaptureFixture, level: int) -> str:
    return "\n".join(r.getMessage() for r in caplog.records if r.levelno >= level)


@pytest.mark.asyncio
@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
async def test_recall_logs_the_query_only_at_debug(memory, request_context, caplog, level):
    bank_id = f"test-recall-log-privacy-{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id, request_context=request_context)
    try:
        with caplog.at_level(level, logger="hindsight_api.engine.memory_engine"):
            await memory.recall_async(bank_id=bank_id, query=SECRET, request_context=request_context)
        log = _messages(caplog, level)
        assert f"query_length={len(SECRET)}" in log
        assert ("divorce" in log) is (level == logging.DEBUG)
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
async def test_reflect_start_logs_the_query_only_at_debug(memory, request_context, monkeypatch, caplog, level):
    # Stop at the agent: the agent's own summary line is covered in test_reflect_agent.py.
    async def hang(**kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(memory_engine, "run_reflect_agent", hang)
    monkeypatch.setattr(get_config()._config, "reflect_wall_timeout", 1)
    bank_id = f"test-reflect-log-privacy-{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id, request_context=request_context)
    try:
        with caplog.at_level(level, logger="hindsight_api.engine.memory_engine"), pytest.raises(TimeoutError):
            await memory.reflect_async(bank_id=bank_id, query=SECRET, request_context=request_context)
        log = _messages(caplog, level)
        assert f"Starting agentic reflect, query_length={len(SECRET)}" in log
        assert ("divorce" in log) is (level == logging.DEBUG)
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
