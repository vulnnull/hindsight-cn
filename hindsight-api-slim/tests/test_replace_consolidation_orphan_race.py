"""A consolidation committing between the stale sweep's read and its lock must not orphan (#7435).

Consolidation checks its source facts ``FOR SHARE`` and inserts the observation in one
transaction. A document replace sweeps the observations citing its outgoing facts, then
deletes them. If the consolidation commits after the sweep read the citing observations but
before the sweep locked the facts, its observation was never seen and outlived its sources.
The interleaving is scheduled exactly: the commit runs right after the sweep's read.
"""

import uuid

import asyncpg
import pytest

from hindsight_api.engine.db.postgresql import PostgreSQLBackend
from hindsight_api.engine.memories.pg import writes
from hindsight_api.engine.retain.fact_storage import handle_document_tracking

pytestmark = [pytest.mark.asyncio, pytest.mark.memory_backend_incompatible]

ORPHANS = """
SELECT count(*) FROM memory_units m
WHERE m.bank_id = $1 AND m.fact_type = 'observation'
  AND EXISTS (SELECT 1 FROM unnest(m.source_memory_ids) s
              WHERE NOT EXISTS (SELECT 1 FROM memory_units u WHERE u.id = s))
"""


async def test_replace_sweeps_observation_committed_after_its_read(pg0_db_url, monkeypatch):
    setup = await asyncpg.connect(pg0_db_url)
    bank = f"replace-race-{uuid.uuid4().hex}"
    fact = uuid.uuid4()
    backend = PostgreSQLBackend()
    await backend.initialize(pg0_db_url, min_size=1, max_size=1, command_timeout=15)
    try:
        await setup.execute("INSERT INTO banks(bank_id) VALUES($1)", bank)
        await setup.execute("INSERT INTO documents(id, bank_id) VALUES('a', $1)", bank)
        await setup.execute(
            "INSERT INTO memory_units(id, bank_id, document_id, text, fact_type) VALUES($1, $2, 'a', 'fact', 'world')",
            fact,
            bank,
        )

        real_read = writes.observations_for_sources
        committed = False

        async def read_then_consolidation_commits(**kwargs):
            nonlocal committed
            found = await real_read(**kwargs)
            if not committed:
                committed = True
                # What _apply_create_observation does, on its own connection and committed.
                async with setup.transaction():
                    assert await setup.fetchval("SELECT id FROM memory_units WHERE id=$1 FOR SHARE", fact)
                    await setup.execute(
                        "INSERT INTO memory_units(bank_id, text, fact_type, source_memory_ids) "
                        "VALUES($1, 'racing observation', 'observation', $2)",
                        bank,
                        [fact],
                    )
            return found

        monkeypatch.setattr(writes, "observations_for_sources", read_then_consolidation_commits)

        async with backend.acquire() as conn:
            async with conn.transaction():
                await handle_document_tracking(
                    conn, bank, "a", "replacement", is_first_batch=True, ops=backend.ops, store_document_text=True
                )

        assert committed
        assert await setup.fetchval(ORPHANS, bank) == 0
    finally:
        await backend.shutdown()
        await setup.execute("DELETE FROM memory_units WHERE bank_id=$1", bank)
        await setup.execute("DELETE FROM documents WHERE bank_id=$1", bank)
        await setup.execute("DELETE FROM banks WHERE bank_id=$1", bank)
        await setup.close()
