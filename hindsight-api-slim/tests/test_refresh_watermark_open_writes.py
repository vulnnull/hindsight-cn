"""The refresh watermark is held below still-open writes (#7477), and degrades safely.

The end-to-end case (two real writers committing out of order) lives in
``test_mental_model_delta.py``; these cover the cap arithmetic and the fallback when
``pg_stat_activity`` cannot be read.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from hindsight_api.engine.memories.pg import reads
from hindsight_api.engine.memory_engine import _cap_below_open_writes

NEWEST = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)


def test_no_open_write_keeps_the_newest_seen():
    assert _cap_below_open_writes(NEWEST, None) == NEWEST


def test_an_open_write_started_after_the_newest_seen_does_not_lower_it():
    assert _cap_below_open_writes(NEWEST, NEWEST + timedelta(seconds=1)) == NEWEST


def test_an_open_write_started_before_the_newest_seen_holds_the_watermark_below_it():
    started = NEWEST - timedelta(seconds=5)
    capped = _cap_below_open_writes(NEWEST, started)
    # Strictly below: the next delta reads `updated_at > watermark`, and the open
    # write's rows are stamped exactly at its start.
    assert capped < started
    assert capped == started - timedelta(microseconds=1)


def test_an_open_write_started_with_the_newest_seen_still_holds_it_back():
    assert _cap_below_open_writes(NEWEST, NEWEST) < NEWEST


class _FailingConn:
    backend_type = "postgresql"

    def __init__(self) -> None:
        self.calls = 0

    async def fetchval(self, *args, **kwargs):
        self.calls += 1
        raise PermissionError("permission denied for view pg_stat_activity")


class _OracleConn:
    backend_type = "oracle"

    async def fetchval(self, *args, **kwargs):
        raise AssertionError("Oracle must not query pg_stat_activity")


async def test_a_failing_pg_stat_read_falls_back_and_warns_once(monkeypatch, caplog):
    monkeypatch.setattr(reads, "_open_writes_warned", False)
    conn = _FailingConn()
    with caplog.at_level(logging.DEBUG, logger=reads.logger.name):
        assert await reads.open_writes_floor(conn=conn) is None
        assert await reads.open_writes_floor(conn=conn) is None
    assert conn.calls == 2
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1


async def test_oracle_has_no_floor():
    assert await reads.open_writes_floor(conn=_OracleConn()) is None


@pytest.mark.memory_backend_incompatible
async def test_postgres_floor_sees_an_open_write(memory):
    """On the real server the floor is at most the oldest open writer's start."""
    assert memory._pool is not None
    async with memory._pool.acquire() as writer, memory._pool.acquire() as reader:
        tx = writer.transaction()
        await tx.start()
        try:
            # txid_current() assigns an xid, as any write does.
            await writer.execute("SELECT txid_current()")
            started = await writer.fetchval("SELECT now()")
            floor = await reads.open_writes_floor(conn=reader)
        finally:
            await tx.rollback()
    assert floor is not None
    assert floor <= started
