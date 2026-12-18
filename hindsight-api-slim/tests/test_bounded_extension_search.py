"""Searches bounded on large tables (#7005, #7440).

- pgroonga: the keyword query keeps the rarest of its terms. CI has no pgroonga, so the generated
  SQL runs on the test Postgres against stand-ins for the three pgroonga functions it calls, in a
  transaction that is rolled back: the selection, the escaping and the result parsing are real.
- The similarity floor sits on the nearest rows, outside the ANN scan's LIMIT, in the graph seeds
  and the temporal pool (the recall arm's own test is in test_db_abstraction).
"""

from datetime import UTC, datetime

import asyncpg
import pytest

from hindsight_api.engine.memories.pg import link_expansion
from hindsight_api.engine.memories.pg.recall import retrieve_temporal_combined_sql
from hindsight_api.engine.sql.postgresql import pgroonga_query_expr

# Rows each term matches in the stand-in index (a term missing here matches nothing).
_MATCHES = {
    '"the"': 1_000_000,
    '"agent"': 500_000,
    '"quokka"': 10,
    '"abc-123"': 3,
    # The identifier's pieces match far more rows than it does; they must not be searched.
    '"abc"': 50,
    '"123"': 80,
    '"say\\"hi\\\\"': 5,
}

# Stand-ins with pgroonga's signatures and result shapes. Tokens split on whitespace and "-" (as
# TokenBigram splits ABC-123 into abc, -, 123), lower-cased, so a token can carry the quote and
# backslash the real TokenBigram emits as separate tokens.
_STAND_INS = """
CREATE SCHEMA pgroonga_stand_in;
CREATE TABLE pgroonga_stand_in.matches (q text PRIMARY KEY, n bigint);
CREATE FUNCTION pgroonga_stand_in.pgroonga_table_name(text) RETURNS text
    LANGUAGE sql AS $$ SELECT 'Sources1' $$;
CREATE FUNCTION pgroonga_stand_in.pgroonga_tokenize(text, VARIADIC text[]) RETURNS jsonb[]
    LANGUAGE sql AS $$
    SELECT coalesce(array_agg(jsonb_build_object('value', t) ORDER BY o), '{}')
    FROM regexp_split_to_table(lower($1), '[\\s-]+') WITH ORDINALITY AS s(t, o) WHERE t <> '' $$;
CREATE FUNCTION pgroonga_stand_in.pgroonga_command(text, text[]) RETURNS text
    LANGUAGE sql AS $$
    SELECT '[[0,0,0],[[[' || coalesce((SELECT n FROM pgroonga_stand_in.matches
        WHERE q = $2[array_position($2, 'query') + 1]), 0) || '],[["_id","UInt32"]]]]]' $$;
"""


@pytest.fixture
async def pgroonga_conn(pg0_db_url):
    conn = await asyncpg.connect(pg0_db_url)
    tx = conn.transaction()
    await tx.start()
    try:
        await conn.execute(_STAND_INS)
        await conn.executemany("INSERT INTO pgroonga_stand_in.matches VALUES ($1, $2)", list(_MATCHES.items()))
        await conn.execute("SET LOCAL search_path = pgroonga_stand_in, public")
        yield conn
    finally:
        await tx.rollback()
        await conn.close()


async def _query(conn, text: str, *, max_terms: int = 16, max_matches: int = 3000) -> str | None:
    return await conn.fetchval("SELECT " + pgroonga_query_expr("$1", "idx", max_terms, max_matches), text)


async def test_pgroonga_keeps_the_rarest_terms_within_the_budget(pgroonga_conn):
    # 3 + 10 = 13 rows fit the budget; "agent" (500k) and "the" (1M) would not. "zzz" matches nothing.
    # ABC-123 is one lower-cased phrase; its pieces "abc" and "123" would fit too, but are not searched.
    long = "You are the agent . Check the ticket ABC-123 about the quokka zzz"
    assert await _query(pgroonga_conn, long) == '"abc-123" OR "quokka"'
    assert await _query(pgroonga_conn, long, max_matches=0) == '"abc-123" OR "quokka" OR "agent" OR "the"'


async def test_pgroonga_query_of_common_words_keeps_its_rarest(pgroonga_conn):
    assert await _query(pgroonga_conn, "the agent the") == '"agent"'


async def test_pgroonga_term_cap_and_no_budget(pgroonga_conn):
    assert await _query(pgroonga_conn, "quokka agent the", max_terms=2, max_matches=0) == '"quokka" OR "agent"'
    assert await _query(pgroonga_conn, "quokka agent the", max_terms=0, max_matches=0) == (
        '"quokka" OR "agent" OR "the"'
    )


async def test_pgroonga_query_with_no_matching_term_matches_nothing(pgroonga_conn):
    assert await _query(pgroonga_conn, "zzz qqq") is None
    assert await _query(pgroonga_conn, "") is None


async def test_pgroonga_terms_are_quoted_so_query_syntax_never_reaches_groonga(pgroonga_conn):
    # A token carrying a quote and a backslash comes out as one escaped phrase; OR / ( ) are
    # plain words or dropped punctuation, never operators.
    assert await _query(pgroonga_conn, 'say"hi\\ OR ( )') == '"say\\"hi\\\\"'


class _RecordingConn:
    def __init__(self) -> None:
        self.sql: list[str] = []

    async def fetch(self, sql: str, *args):
        self.sql.append(sql)
        return []


def _floor_after_limit(sql: str, floor: str) -> None:
    inner, _, outer = sql.partition("LIMIT")
    assert floor not in inner, "the floor must not thin the ANN scan"
    assert f"WHERE similarity >= {floor}" in outer


async def test_graph_seeds_floor_the_nearest_rows_not_the_scan():
    conn = _RecordingConn()
    await link_expansion._find_semantic_seeds(conn, "[0.1]", "bank", "world", limit=20, threshold=0.4)
    _floor_after_limit(conn.sql[0], "$4")


async def test_temporal_pool_floors_the_nearest_rows_not_the_scan():
    conn = _RecordingConn()
    start, end = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)
    await retrieve_temporal_combined_sql(conn, "[0.1]", "bank", ["world"], start, end, budget=10)
    _floor_after_limit(conn.sql[0], "$5")


class _PgroongaRecallConn:
    backend_type = "postgresql"

    def __init__(self) -> None:
        self.fetchvals: list[tuple[str, tuple]] = []
        self.query = ""
        self.params: tuple = ()

    async def fetchval(self, sql: str, *args):
        self.fetchvals.append((sql, args))
        return '"quokka"'

    async def fetch(self, sql: str, *args):
        self.query, self.params = sql, args
        return []


async def test_pgroonga_recall_builds_the_query_once_and_binds_it(monkeypatch):
    """One count of the query's terms per recall, not one per fact-type arm, and the arms bind the
    built query: raw text in &@~ would reach Groonga's query parser (`a OR (` fails the recall)."""
    from types import SimpleNamespace

    from hindsight_api.engine.memories.pg import recall as recall_mod

    config = SimpleNamespace(
        semantic_min_similarity=0.0,
        bm25_min_score=0.0,
        text_search_extension="pgroonga",
        text_search_extension_native_language="english",
        text_search_extension_pg_search_function_schema="paradedb",
        text_search_extension_pg_search_tokenizer="",
        bm25_max_query_terms=16,
        bm25_selective_terms=True,
        text_search_extension_native_max_term_doc_freq=1.0,
        text_search_extension_pgroonga_max_query_matches=3000,
    )
    monkeypatch.setattr(recall_mod, "get_config", lambda: config)
    monkeypatch.setattr(recall_mod, "fq_table", lambda name: f"tenant.{name}")
    conn = _PgroongaRecallConn()

    await recall_mod.retrieve_semantic_bm25_combined_sql(
        conn, "[0.0]", "a OR ( quokka", "bank-1", ["world", "experience", "observation"], 10
    )

    assert len(conn.fetchvals) == 1
    sql, args = conn.fetchvals[0]
    assert "pgroonga_table_name('tenant.idx_memory_units_text_search')" in sql
    assert args == ("a OR ( quokka",)
    assert conn.query.count("&@~ $4") == 3
    assert "pgroonga_tokenize" not in conn.query
    assert conn.params[3] == '"quokka"'
