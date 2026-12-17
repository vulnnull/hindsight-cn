"""Consolidation only finds, and so only rewrites, observations of exactly its own scope (#7546).

Groups of different scopes run in parallel under different locks. When a group found every
observation that had *at least* its tags, ``{a}`` and ``{a, b}`` both picked the ``{a, b}``
observation and one overwrote the other's text and source facts.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from hindsight_api import RequestContext
from hindsight_api.engine.consolidation import consolidator as C
from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
from hindsight_api.engine.memory_engine import MemoryEngine
from tests.consolidation_actions import execute_create_action
from tests.test_retain_same_document_concurrency import _StubEmbeddings

pytestmark = [pytest.mark.asyncio, pytest.mark.memory_backend_incompatible]


@pytest_asyncio.fixture
async def memory(pg0_db_url: str) -> AsyncIterator[MemoryEngine]:
    engine = MemoryEngine(
        db_url=pg0_db_url,
        memory_llm_provider="mock",
        memory_llm_api_key="",
        memory_llm_model="mock",
        embeddings=_StubEmbeddings(),
        cross_encoder=RRFPassthroughCrossEncoder(),
        pool_min_size=1,
        pool_max_size=3,
        run_migrations=False,
    )
    await engine.initialize()
    try:
        yield engine
    finally:
        await engine.close()


@pytest.mark.parametrize(
    ("scope", "expected"),
    [(["product:app"], "app"), (["product:app", "platform:ios"], "ios"), ([], "untagged")],
)
async def test_observation_search_matches_the_scope_exactly(memory: MemoryEngine, scope, expected) -> None:
    context = RequestContext()
    bank_id = f"test-scope-isolation-{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id=bank_id, request_context=context)
    observations = {
        "app": ["product:app"],
        "ios": ["product:app", "platform:ios"],
        "untagged": [],
    }
    try:
        for name, tags in observations.items():
            source_id = uuid.uuid4()
            # Seeded with SQL so no extraction job runs; the observation itself comes from the
            # production create action, as in test_consolidation_current_tags.
            async with memory._pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO memory_units (id, bank_id, text, fact_type, tags) VALUES ($1, $2, $3, 'world', $4)",
                    source_id,
                    bank_id,
                    f"The app syncs bookmarks every 120 seconds ({name}).",
                    tags,
                )
            await execute_create_action(
                pool=await memory._get_backend(),
                memory_engine=memory,
                bank_id=bank_id,
                source_memory_ids=[source_id],
                text=f"The app syncs bookmarks every 120 seconds ({name}).",
                source_fact_tags=tags,
            )

        found = await C._find_related_observations(
            memory_engine=memory,
            bank_id=bank_id,
            query="How often does the app sync bookmarks?",
            request_context=context,
            tags=scope,
        )

        assert [sorted(o.tags or []) for o in found.results] == [sorted(observations[expected])]
    finally:
        await memory.delete_bank(bank_id, request_context=context)
