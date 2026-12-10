"""Exact-name lookup before fuzzy matching in entity resolution (#7244).

A mention whose name already exists in the bank (ignoring case) resolves to that row
directly: an identical name scores 1.0, which nothing can beat, so the similarity probe
and the co-occurrence read are skipped. Every other name keeps the fuzzy path, including
names that differ from an existing one only by punctuation.
"""

import uuid
from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from hindsight_api.engine.db import create_database_backend
from hindsight_api.engine.memories.pg.entity_resolver import EntityResolver
from hindsight_api.pg0 import resolve_database_url

EVENT_DATE = datetime(2024, 1, 15, tzinfo=UTC)


@pytest.fixture()
async def backend(pg0_db_url):
    backend = create_database_backend("postgresql")
    await backend.initialize(await resolve_database_url(pg0_db_url), min_size=1, max_size=2, command_timeout=30)
    yield backend
    await backend.shutdown()


@pytest.fixture()
async def bank_id(backend):
    bank_id = f"test-exact-first-{uuid.uuid4().hex[:8]}"
    yield bank_id
    async with backend.acquire() as conn:
        await conn.execute("DELETE FROM entities WHERE bank_id = $1", bank_id)


async def _seed(conn, bank_id: str, *names: str) -> dict[str, uuid.UUID]:
    ids = {}
    for name in names:
        ids[name] = await conn.fetchval(
            """
            INSERT INTO entities (bank_id, canonical_name, first_seen, last_seen, mention_count)
            VALUES ($1, $2, $3, $3, 1)
            RETURNING id
            """,
            bank_id,
            name,
            EVENT_DATE,
        )
    return ids


async def _resolve(backend, bank_id: str, texts: list[str]) -> tuple[list, list[str]]:
    """Resolve the texts as one batch; returns the resolved entities and every SQL it read with."""
    resolver = EntityResolver(pool=backend, entity_lookup="trigram")
    async with backend.acquire() as conn:
        sqls: list[str] = []
        original_fetch = conn.fetch

        async def _spy(sql, *args):
            sqls.append(sql)
            return await original_fetch(sql, *args)

        with patch.object(conn, "fetch", side_effect=_spy):
            resolved = await resolver.resolve_entities_batch(
                bank_id=bank_id,
                entities_data=[
                    {"text": t, "nearby_entities": [{"text": o} for o in texts if o != t], "event_date": EVENT_DATE}
                    for t in texts
                ],
                context="exact-first",
                unit_event_date=EVENT_DATE,
                conn=conn,
            )
    return resolved, sqls


@pytest.mark.asyncio
async def test_known_names_skip_similarity_probe_and_cooccurrence(backend, bank_id):
    async with backend.acquire() as conn:
        ids = await _seed(conn, bank_id, "Alice", "Acme Corp")

    resolved, sqls = await _resolve(backend, bank_id, ["alice", "Acme Corp"])

    assert [str(r.entity_id) for r in resolved] == [str(ids["Alice"]), str(ids["Acme Corp"])]
    assert [r.canonical_name for r in resolved] == ["Alice", "Acme Corp"]
    assert not [s for s in sqls if "% LOWER(q.query_text)" in s], "a known name was fuzzy-probed"
    assert not [s for s in sqls if "entity_cooccurrences" in s], "co-occurrence was read for known names"


@pytest.mark.asyncio
async def test_new_name_in_the_batch_still_takes_the_fuzzy_path(backend, bank_id):
    async with backend.acquire() as conn:
        await _seed(conn, bank_id, "Alice")

    resolved, sqls = await _resolve(backend, bank_id, ["Alice", "Bob"])

    assert [r.canonical_name for r in resolved] == ["Alice", "Bob"]
    probes = [s for s in sqls if "% LOWER(q.query_text)" in s]
    assert len(probes) == 1


@pytest.mark.asyncio
async def test_punctuation_variant_still_matches_through_fuzzy_scoring(backend, bank_id):
    """The exact lookup ignores case only; "service 1" still reaches "service-1" by scoring."""
    async with backend.acquire() as conn:
        ids = await _seed(conn, bank_id, "service-1")

    resolved, sqls = await _resolve(backend, bank_id, ["service 1"])

    assert [str(r.entity_id) for r in resolved] == [str(ids["service-1"])]
    assert [s for s in sqls if "% LOWER(q.query_text)" in s]


@pytest.mark.asyncio
async def test_exact_spelling_wins_over_its_punctuation_twin(backend, bank_id):
    """Both spellings score 1.0 on name; the exact one is picked, never the lower id."""
    async with backend.acquire() as conn:
        ids = await _seed(conn, bank_id, "service-1", "service 1")

    for spelling in ("service-1", "service 1"):
        resolved, _ = await _resolve(backend, bank_id, [spelling])
        assert [str(r.entity_id) for r in resolved] == [str(ids[spelling])]
