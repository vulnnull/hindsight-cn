"""Temporal proximity is the distance to the asked window, not to its midpoint (#7280).

A date-only fact is stored at midnight. Scored against the midpoint of a one-day window
(noon), with half a day as the normaliser, it came out ~0 — below a fact from the same
or a nearby day stored closer to noon. Everything inside the window is equally on time;
facts outside it decay by distance to the nearest edge.

A fact with an occurred range is held to the same rule as a span: it is on time if the range
overlaps the window, not scored at the range's midpoint (#7332).

Pure mechanics (no LLM), so these assert directly.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from hindsight_api.engine.memories.pg.recall import _row_proximity, _window_proximity, retrieve_temporal_combined_sql
from hindsight_api.engine.response_models import Budget
from hindsight_api.engine.retain.embedding_utils import generate_embeddings_batch
from hindsight_api.engine.schema import fq_store_table_explicit as fq_table

from .test_temporal_spreading_best_path import _QUERY, _insert_unit

DAY_START = datetime(2025, 6, 22, tzinfo=UTC)
DAY_END = DAY_START + timedelta(days=1) - timedelta(microseconds=1)


@pytest.mark.asyncio
async def test_date_only_fact_on_the_asked_day_scores_as_on_time(memory):
    bank_id = "test_temporal_window_proximity"
    pool = await memory._get_pool()
    async with pool.acquire() as conn:
        await conn.execute(f"DELETE FROM {fq_table('memory_units')} WHERE bank_id = $1", bank_id)
        midnight = await _insert_unit(conn, bank_id, "date-only", DAY_START + timedelta(microseconds=10))
        late_morning = await _insert_unit(conn, bank_id, "timed", DAY_START + timedelta(hours=11))
        results = await retrieve_temporal_combined_sql(conn, _QUERY, bank_id, ["world"], DAY_START, DAY_END, budget=10)

    by_id = {r.id: r.temporal_proximity for r in results["world"]}
    assert by_id[str(midnight)] == pytest.approx(1.0)
    assert by_id[str(late_morning)] == pytest.approx(1.0)


def test_inside_window_is_one_outside_decays_from_nearest_edge():
    week_start = datetime(2025, 6, 16, tzinfo=UTC)
    week_end = week_start + timedelta(days=7)
    # Monday midnight and Thursday noon are both inside "last week".
    assert _window_proximity(week_start, week_start, week_end) == 1.0
    assert _window_proximity(week_start + timedelta(days=3, hours=12), week_start, week_end) == 1.0
    # Outside: decays by distance to the nearest edge, over half the window's length.
    assert _window_proximity(week_end + timedelta(days=1.75), week_start, week_end) == pytest.approx(0.5)
    assert _window_proximity(week_start - timedelta(days=1.75), week_start, week_end) == pytest.approx(0.5)
    assert _window_proximity(week_end + timedelta(days=30), week_start, week_end) == 0.0
    # Zero-length window: the instant itself is on time, anything else is not.
    assert _window_proximity(week_start, week_start, week_start) == 1.0
    assert _window_proximity(week_end, week_start, week_start) == 0.0


@pytest.mark.asyncio
async def test_recall_for_a_day_does_not_penalise_its_date_only_facts(memory, request_context):
    """End to end: a question naming a day reaches the reranker with every fact dated that
    day scored fully on time, whatever hour it is stored at."""
    bank_id = f"test_temporal_window_proximity_{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id, request_context=request_context)
    try:
        texts = {
            "date-only": ("Alice adopted a grey cat named Miso", DAY_START + timedelta(microseconds=10)),
            "timed": ("Alice bought a scratching post for her cat", DAY_START + timedelta(hours=11)),
        }
        embeddings = await generate_embeddings_batch(memory.embeddings, [t for t, _ in texts.values()])
        # Seeded in SQL, not via store_seed or a retain: the test needs each fact's exact
        # timestamp, which store_seed leaves unset and a retain leaves to the LLM.
        ids = {}
        pool = await memory._get_pool()
        async with pool.acquire() as conn:
            for (key, (text, when)), emb in zip(texts.items(), embeddings):
                ids[key] = await _insert_unit(conn, bank_id, text, when, embedding=str(emb))

        result = await memory.recall_async(
            bank_id=bank_id,
            query="What did Alice do on June 22, 2025?",
            fact_type=["world"],
            budget=Budget.LOW,
            max_tokens=1024,
            enable_trace=True,
            question_date=datetime(2025, 7, 1, tzinfo=UTC),
            request_context=request_context,
        )
        constraint = result.trace["query"]["temporal_constraint"]
        assert constraint is not None and constraint["start"].date() == DAY_START.date()
        temporal_by_id = {r["node_id"]: r["score_components"]["temporal"] for r in result.trace["reranked"]}
        assert temporal_by_id[str(ids["date-only"])] == pytest.approx(1.0)
        assert temporal_by_id[str(ids["timed"])] == pytest.approx(1.0)
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


def _score(
    start: datetime | None = None, end: datetime | None = None, mentioned: datetime | None = None
) -> float | None:
    row = {"occurred_start": start, "occurred_end": end, "mentioned_at": mentioned}
    return _row_proximity(row, DAY_START, DAY_END)


def test_a_range_overlapping_the_asked_day_is_on_time():
    june_1, june_30, july_10 = (datetime(2025, m, d, tzinfo=UTC) for m, d in ((6, 1), (6, 30), (7, 10)))
    # "In Lisbon all of June", a trip ending at noon on the day, a trip starting that morning.
    assert _score(june_1, june_30) == 1.0
    assert _score(DAY_START - timedelta(days=2), DAY_START + timedelta(hours=12)) == 1.0
    assert _score(DAY_START + timedelta(hours=9), july_10) == 1.0
    # A range outside the window decays from its nearest end: 6h off a one-day window is 0.5.
    assert _score(june_1, DAY_START - timedelta(hours=6)) == pytest.approx(0.5, abs=1e-6)
    assert _score(DAY_END + timedelta(hours=6), july_10) == pytest.approx(0.5, abs=1e-6)
    # Single dates and mention-only facts are unchanged; no date at all is None.
    assert _score(start=DAY_START) == 1.0
    assert _score(mentioned=june_1) == 0.0
    assert _score() is None


@pytest.mark.asyncio
async def test_recall_for_a_day_does_not_penalise_spans_covering_it(memory, request_context):
    """End to end: a question naming a day reaches the reranker with every fact whose
    occurred range covers that day scored fully on time, not at its range's midpoint (#7332)."""
    bank_id = f"test_temporal_span_recall_{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id, request_context=request_context)
    try:
        spans = {
            "month": (
                "Alice lived in Lisbon for the whole of June 2025",
                datetime(2025, 6, 1, tzinfo=UTC),
                datetime(2025, 6, 30, tzinfo=UTC),
            ),
            "trip": (
                "Alice went on a hiking trip with her cat",
                DAY_START - timedelta(days=2),
                DAY_START + timedelta(hours=12),
            ),
        }
        embeddings = await generate_embeddings_batch(memory.embeddings, [t for t, _, _ in spans.values()])
        # Seeded in SQL for the same reason as above: the test needs exact occurred ranges.
        ids = {}
        pool = await memory._get_pool()
        async with pool.acquire() as conn:
            for (key, (text, start, end)), emb in zip(spans.items(), embeddings):
                ids[key] = await conn.fetchval(
                    f"""INSERT INTO {fq_table("memory_units")}
                        (bank_id, text, fact_type, embedding, occurred_start, occurred_end, mentioned_at)
                        VALUES ($1, $2, 'world', $3::vector, $4, $5, $5) RETURNING id""",
                    bank_id,
                    text,
                    str(emb),
                    start,
                    end,
                )

        result = await memory.recall_async(
            bank_id=bank_id,
            query="What did Alice do on June 22, 2025?",
            fact_type=["world"],
            budget=Budget.LOW,
            max_tokens=1024,
            enable_trace=True,
            question_date=datetime(2025, 7, 1, tzinfo=UTC),
            request_context=request_context,
        )
        constraint = result.trace["query"]["temporal_constraint"]
        assert constraint is not None and constraint["start"].date() == DAY_START.date()
        temporal_by_id = {r["node_id"]: r["score_components"]["temporal"] for r in result.trace["reranked"]}
        assert temporal_by_id[str(ids["month"])] == pytest.approx(1.0)
        assert temporal_by_id[str(ids["trip"])] == pytest.approx(1.0)
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
