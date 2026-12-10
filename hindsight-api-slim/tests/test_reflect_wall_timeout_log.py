"""A reflect that hits its wall-clock limit logs where the time went (#7310)."""

import asyncio
import logging
import uuid

import pytest

from hindsight_api.config import get_config
from hindsight_api.engine import memory_engine


@pytest.mark.asyncio
async def test_wall_timeout_logs_the_setup_steps(memory, request_context, monkeypatch, caplog):
    async def hang(**kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(memory_engine, "run_reflect_agent", hang)
    monkeypatch.setattr(get_config()._config, "reflect_wall_timeout", 1)
    bank_id = f"test-wall-timeout-{uuid.uuid4().hex[:8]}"
    try:
        with caplog.at_level(logging.ERROR), pytest.raises(TimeoutError):
            await memory.reflect_async(bank_id=bank_id, query="What happened?", request_context=request_context)
        line = next(r.getMessage() for r in caplog.records if "Wall-clock timeout" in r.getMessage())
        for step in ("freshness=", "directives_and_pages=", "agent="):
            assert step in line
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
