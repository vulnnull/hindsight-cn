"""Link expansion ranks on ids and fetches wide columns only for the kept rows (#7314).

Each arm used to sort, group or materialize whole ``memory_units`` rows — text,
context, tags — while ranking thousands of candidates down to the budget. Under
PostgreSQL's default 4MB ``work_mem`` that spilled to temp files on most recall
and consolidation calls. These tests read the planner's own output lists
(``EXPLAIN VERBOSE``) so they hold on an empty bank: no node that buffers rows
while an arm is still ranking may carry a wide column.
"""

import json
import uuid
from typing import Any

import pytest

from hindsight_api.engine.db.ops import UpdatedWindow
from hindsight_api.engine.db.ops_postgresql import PostgreSQLOps
from hindsight_api.engine.schema import fq_store_table_explicit

# Nodes that hold many rows in work_mem (and spill past it), plus CTE subplans,
# which PostgreSQL materializes when a CTE is read more than once. Only the ones
# that run while an arm is still ranking count: beneath a Limit, or a CTE. A final
# re-sort of the <= budget rows an arm kept is bounded by that budget.
_BUFFERING_NODES = {"Sort", "Incremental Sort", "Aggregate", "Unique", "WindowAgg", "Materialize"}
_WIDE_COLUMNS = (".text", ".context", ".tags")


class _CapturingConnection:
    """Stands in for a connection: records the statement instead of running it."""

    def __init__(self) -> None:
        self.sql = ""
        self.args: tuple[Any, ...] = ()

    async def fetch(self, sql: str, *args: Any) -> list:
        self.sql, self.args = sql, args
        return []


def _wide_buffering_nodes(node: dict, found: list[str], ranking: bool = False) -> list[str]:
    ranking = ranking or node["Node Type"] == "Limit"
    is_cte = str(node.get("Subplan Name", "")).startswith("CTE ")
    if is_cte or (ranking and node["Node Type"] in _BUFFERING_NODES):
        wide = [col for col in node.get("Output", []) if any(w in col for w in _WIDE_COLUMNS)]
        if wide:
            found.append(f"{node['Node Type']} {node.get('Subplan Name', '')}: {wide}")
    for child in node.get("Plans", []):
        _wide_buffering_nodes(child, found, ranking)
    return found


async def _explain(conn, sql: str, *args: Any) -> dict:
    plan = await conn.fetchval(f"EXPLAIN (VERBOSE, FORMAT JSON) {sql}", *args)
    return json.loads(plan)[0]["Plan"]


@pytest.mark.memory_backend_incompatible
@pytest.mark.asyncio
async def test_observation_expansion_buffers_no_wide_columns(memory):
    mu, ue, ml = (fq_store_table_explicit(t) for t in ("memory_units", "unit_entities", "memory_links"))
    captured = _CapturingConnection()
    await PostgreSQLOps().expand_observations(
        captured, mu, ue, ml, [uuid.uuid4()], 100, 200, UpdatedWindow(after=None, before=None, first_param_index=3)
    )

    pool = await memory._get_pool()
    async with pool.acquire() as conn:
        plan = await _explain(conn, captured.sql, *captured.args)

    assert _wide_buffering_nodes(plan, []) == []


@pytest.mark.memory_backend_incompatible
@pytest.mark.asyncio
async def test_combined_expansion_buffers_no_wide_columns(memory):
    mu, ue, ml = (fq_store_table_explicit(t) for t in ("memory_units", "unit_entities", "memory_links"))
    ops = PostgreSQLOps()
    window = UpdatedWindow(after=None, before=None, first_param_index=4)
    sql = f"""
        WITH {ops.build_entity_expansion_cte(mu, ue, 200, window)},
        {ops.build_semantic_causal_cte(ml, mu, window)}
        SELECT * FROM entity_expanded
        UNION ALL SELECT * FROM semantic_expanded
        UNION ALL SELECT * FROM causal_expanded
    """

    pool = await memory._get_pool()
    async with pool.acquire() as conn:
        plan = await _explain(conn, sql, [uuid.uuid4()], "world", 100)

    assert _wide_buffering_nodes(plan, []) == []


async def _tied_bank(conn, bank_id: str, mu: str, ue: str, fact_type: str) -> list[uuid.UUID]:
    """Six units sharing one entity, so every candidate ties on score 1."""
    from tests.test_observation_expansion_scoring import _ensure_bank, _insert_unit

    await _ensure_bank(conn, bank_id)
    entity_id = uuid.uuid4()
    await conn.execute(
        f"INSERT INTO {fq_store_table_explicit('entities')} (id, bank_id, canonical_name) VALUES ($1, $2, $3)",
        entity_id,
        bank_id,
        "Acme",
    )
    facts = [await _insert_unit(conn, mu, bank_id, f"fact {i}", fact_type) for i in range(6)]
    for fid in facts:
        await conn.execute(f"INSERT INTO {ue} (unit_id, entity_id) VALUES ($1, $2)", fid, entity_id)
    return facts


@pytest.mark.memory_backend_incompatible
@pytest.mark.asyncio
async def test_score_ties_at_the_budget_break_on_id(memory, request_context):
    """Which tied rows make the cut is fixed by id, not by the plan (#7314)."""
    from tests.test_observation_expansion_scoring import _insert_unit

    mu, ue, ml = (fq_store_table_explicit(t) for t in ("memory_units", "unit_entities", "memory_links"))
    ops = PostgreSQLOps()
    bank_id = f"test_ties_{uuid.uuid4().hex[:8]}"
    try:
        pool = await memory._get_pool()
        async with pool.acquire() as conn:
            facts = await _tied_bank(conn, bank_id, mu, ue, "world")

            # Non-observation entity arm: the seed fact shares its one entity with the five others.
            window = UpdatedWindow(after=None, before=None, first_param_index=4)
            combined = await conn.fetch(
                f"WITH {ops.build_entity_expansion_cte(mu, ue, 200, window)} SELECT * FROM entity_expanded",
                [facts[0]],
                "world",
                2,
            )

            # Observation entity arm: each candidate cites one of the connected facts.
            seed = await _insert_unit(conn, mu, bank_id, "seed obs", "observation", [facts[0]])
            observations = [
                await _insert_unit(conn, mu, bank_id, f"obs {i}", "observation", [fid])
                for i, fid in enumerate(facts[1:])
            ]
            expanded = await ops.expand_observations(
                conn, mu, ue, ml, [seed], 2, 200, UpdatedWindow(after=None, before=None, first_param_index=3)
            )
    finally:
        await memory.delete_bank(bank_id=bank_id, request_context=request_context)

    assert [r["id"] for r in combined] == sorted(facts[1:])[:2]
    assert [r["id"] for r in expanded.entity] == sorted(observations)[:2]
