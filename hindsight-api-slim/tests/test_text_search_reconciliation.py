"""Regression coverage for runtime text-search reconciliation.

``ensure_text_search_extension`` issues DDL against a live database at startup,
so these tests drive it through a fake connection that records every statement.
The assertions are about *which* statements are emitted (and that they are all
re-executable), not about a real schema — the shapes themselves are covered by
the migration suites.
"""

import contextlib
import re
from contextlib import contextmanager
from dataclasses import dataclass

import pytest

from hindsight_api import migrations
from hindsight_api._text_search import mental_models_text_document

_COUNT_TABLE = re.compile(r"SELECT COUNT\(\*\) FROM \S+\.(\w+)")
# Statements that change the schema; each one must be safely re-executable
# because replicas boot concurrently and all run this reconciliation.
_DDL_PREFIXES = ("ALTER", "CREATE", "DROP")


class _Result:
    def __init__(self, *, scalar=None, row=None):
        self._scalar = scalar
        self._row = row

    def scalar(self):
        return self._scalar

    def fetchone(self):
        return self._row


@dataclass(frozen=True)
class _TableState:
    column: str | None
    index: str | None
    rows: int
    indexdef: str = ""


class _Connection:
    def __init__(self, tables: dict[str, _TableState], *, pdb_literal: bool = False, vchord_tokenizer: bool = True):
        self.tables = tables
        # Whether pg_tokenizer and its llmlingua2 tokenizer exist (VectorChord BM25 needs both).
        self.vchord_tokenizer = vchord_tokenizer
        self.rebuilt_by_other_replica: str | None = None
        # Whether the fake pg_search defines pdb.literal; off, it is one without the pdb.* types.
        self.pdb_literal = pdb_literal
        self.statements: list[str] = []
        self.table_checks: list[str] = []
        self.commits = 0

    def begin_nested(self):
        return contextlib.nullcontext()

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append(sql)
        if "information_schema.tables" in sql:
            table_name = params["table_name"]
            self.table_checks.append(table_name)
            return _Result(scalar=table_name in self.tables)
        if "information_schema.columns" in sql:
            column_type = self.tables[params["table_name"]].column
            return _Result(row=("USER-DEFINED", column_type) if column_type else None)
        if "to_regclass('tokenizer_catalog.tokenizer')" in sql:
            return _Result(scalar="tokenizer_catalog.tokenizer" if self.vchord_tokenizer else None)
        if "FROM tokenizer_catalog.tokenizer" in sql:
            return _Result(row=(1,) if self.vchord_tokenizer else None)
        if "pg_get_indexdef(to_regclass(:index))" in sql:
            # The definition re-read under the table lock: what another replica left, if it got there first.
            return _Result(scalar=self.rebuilt_by_other_replica)
        if "to_regtype('pdb.literal')" in sql:
            return _Result(scalar=self.pdb_literal)
        if "pg_get_indexdef" in sql:
            table = self.tables[params["table_name"]]
            return _Result(row=(table.index, table.indexdef) if table.index else None)
        count_target = _COUNT_TABLE.search(" ".join(sql.split()))
        if count_target:
            return _Result(scalar=self.tables[count_target.group(1)].rows)
        return _Result()

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks = getattr(self, "rollbacks", 0) + 1

    @property
    def ddl(self) -> list[str]:
        normalized = (" ".join(s.split()) for s in self.statements)
        return [s for s in normalized if s.startswith(_DDL_PREFIXES)]


class _Engine:
    def __init__(self, conn):
        self.conn = conn

    @contextmanager
    def connect(self):
        yield self.conn


def _connect(monkeypatch, tables: dict[str, _TableState], *, pdb_literal: bool = False) -> _Connection:
    conn = _Connection(tables, pdb_literal=pdb_literal)
    monkeypatch.setattr(migrations, "create_engine", lambda *args, **kwargs: _Engine(conn))
    return conn


def _run(monkeypatch, tables: dict[str, _TableState], extension="pgroonga", store_owned_memories=False) -> _Connection:
    conn = _connect(monkeypatch, tables)
    migrations.ensure_text_search_extension(
        "postgresql://unused", text_search_extension=extension, store_owned_memories=store_owned_memories
    )
    return conn


def _assert_no_schema_changes(conn: _Connection) -> None:
    assert conn.ddl == []
    assert conn.commits == 0


def test_populated_legacy_mental_models_converts_to_pgroonga(monkeypatch):
    """The one populated transition that is allowed: the derived tsvector that
    reconciliation used to skip (it checked the pre-rename `reflections` name)
    is replaced by the pgroonga expression index. Nothing needs a backfill."""
    conn = _run(
        monkeypatch,
        {
            "memory_units": _TableState(column="text", index="pgroonga", rows=20),
            "mental_models": _TableState(column="tsvector", index="gin", rows=5),
        },
    )

    assert conn.table_checks == ["memory_units", "mental_models", "kb_passages", "session_turns"]
    assert conn.ddl == [
        "CREATE EXTENSION IF NOT EXISTS pgroonga CASCADE",
        "DROP INDEX IF EXISTS public.idx_mental_models_text_search",
        "ALTER TABLE public.mental_models DROP COLUMN IF EXISTS search_vector",
        "ALTER TABLE public.mental_models ADD COLUMN IF NOT EXISTS search_vector TEXT",
        "CREATE INDEX IF NOT EXISTS idx_mental_models_text_search ON public.mental_models "
        f"USING pgroonga ({mental_models_text_document()}) "
        "WITH (tokenizer='TokenBigram', normalizer='NormalizerNFKC150')",
    ]
    # memory_units already matched, so it is left alone entirely.
    assert not any("memory_units" in statement for statement in conn.ddl)
    assert conn.commits == 1


def test_pgroonga_state_is_idempotent(monkeypatch):
    conn = _run(
        monkeypatch,
        {
            "memory_units": _TableState(column="text", index="pgroonga", rows=20),
            "mental_models": _TableState(column="text", index="pgroonga", rows=5),
        },
    )

    assert conn.table_checks == ["memory_units", "mental_models", "kb_passages", "session_turns"]
    _assert_no_schema_changes(conn)


def test_populated_memory_units_backend_switch_remains_fail_closed(monkeypatch):
    conn = _connect(
        monkeypatch,
        {
            "memory_units": _TableState(column="tsvector", index="gin", rows=20),
            "mental_models": _TableState(column="tsvector", index="gin", rows=5),
        },
    )

    with pytest.raises(RuntimeError, match=r"memory_units\(20 rows\)"):
        migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="pgroonga")

    _assert_no_schema_changes(conn)


def test_populated_unknown_mental_model_index_remains_fail_closed(monkeypatch):
    """Only the native tsvector/GIN shape is derived-only; anything else may hold
    values the reconciler cannot recompute, so it must still refuse."""
    conn = _connect(
        monkeypatch,
        {
            "memory_units": _TableState(column="text", index="pgroonga", rows=20),
            "mental_models": _TableState(column="tsvector", index="bm25", rows=5),
        },
    )

    with pytest.raises(RuntimeError, match=r"mental_models\(5 rows\)"):
        migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="pgroonga")

    _assert_no_schema_changes(conn)


def test_populated_mental_models_backfill_backend_remains_fail_closed(monkeypatch):
    """vchord's bm25vector must be tokenized per row on write, so converting a
    populated table would leave every existing row unsearchable."""
    conn = _connect(
        monkeypatch,
        {
            "memory_units": _TableState(column="bm25vector", index="bm25", rows=20),
            "mental_models": _TableState(column="tsvector", index="gin", rows=5),
        },
    )

    with pytest.raises(RuntimeError, match=r"mental_models\(5 rows\)"):
        migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="vchord")

    _assert_no_schema_changes(conn)


def test_empty_mental_models_native_reconcile_creates_generated_projection(monkeypatch):
    """No write path fills mental_models.search_vector for native, so the column
    has to generate itself (see pg_search_vector_expr's native_inline=False)."""
    conn = _run(
        monkeypatch,
        {
            "memory_units": _TableState(column="tsvector", index="gin", rows=0),
            "mental_models": _TableState(column="text", index="pgroonga", rows=0),
        },
        extension="native",
    )

    assert (
        "ALTER TABLE public.mental_models ADD COLUMN IF NOT EXISTS search_vector tsvector "
        f"GENERATED ALWAYS AS ( to_tsvector('english', {mental_models_text_document()}) ) STORED" in conn.ddl
    )
    assert conn.commits == 1


def test_empty_memory_units_native_reconcile_creates_plain_column(monkeypatch):
    conn = _run(
        monkeypatch,
        {
            "memory_units": _TableState(column="text", index="pgroonga", rows=0),
            "mental_models": _TableState(column="tsvector", index="gin", rows=0),
        },
        extension="native",
    )

    assert "ALTER TABLE public.memory_units ADD COLUMN IF NOT EXISTS search_vector tsvector" in conn.ddl


@pytest.mark.parametrize("extension", ["native", "vchord", "pg_textsearch", "pgroonga", "pg_search"])
def test_reconcile_ddl_is_re_executable(monkeypatch, extension):
    """Replicas boot concurrently during a rolling restart and each runs this
    reconciliation, so the loser of the race must not crash on DDL the winner
    already committed."""
    conn = _run(
        monkeypatch,
        {
            "memory_units": _TableState(column=None, index=None, rows=0),
            "mental_models": _TableState(column=None, index=None, rows=0),
        },
        extension=extension,
    )

    assert conn.ddl, "expected reconciliation to emit DDL"
    for statement in conn.ddl:
        assert re.match(
            r"(CREATE (INDEX|EXTENSION) IF NOT EXISTS|DROP INDEX IF EXISTS"
            r"|ALTER TABLE \S+ (ADD|DROP) COLUMN IF (NOT )?EXISTS)",
            statement,
        ), f"non re-executable DDL: {statement}"


@pytest.mark.parametrize("extension", ["native", "vchord", "pg_textsearch", "pgroonga", "pg_search"])
def test_store_owned_memories_drops_mental_models_bm25_index_and_reconciles_nothing(monkeypatch, extension):
    """A custom store answers page search, so the mental_models BM25 index has no reader —
    yet on native Postgres maintains it on every page write. memory_units holds no rows at all."""
    conn = _run(
        monkeypatch,
        {
            "memory_units": _TableState(column="text", index="pgroonga", rows=0),
            "mental_models": _TableState(column="tsvector", index="gin", rows=5),
        },
        extension=extension,
        store_owned_memories=True,
    )

    assert conn.table_checks == ["kb_passages", "session_turns"]
    assert conn.ddl == ["DROP INDEX IF EXISTS public.idx_mental_models_text_search"]


def test_populated_mental_models_missing_index_is_rebuilt_in_place(monkeypatch):
    """What a deployment leaves behind when it moves from a custom store back to Postgres: the
    column is in shape and populated, only the index is gone. Rebuilding it needs no backfill, so
    it must neither refuse (as a backend switch would) nor drop the column."""
    conn = _run(
        monkeypatch,
        {
            "memory_units": _TableState(column="tsvector", index="gin", rows=20),
            "mental_models": _TableState(column="tsvector", index=None, rows=5),
        },
        extension="native",
    )

    assert conn.ddl == [
        "CREATE INDEX IF NOT EXISTS idx_mental_models_text_search ON public.mental_models USING gin(search_vector)"
    ]
    assert conn.commits == 1


def test_populated_missing_pgroonga_index_ensures_the_extension_first(monkeypatch):
    conn = _run(
        monkeypatch,
        {
            "memory_units": _TableState(column="text", index="pgroonga", rows=20),
            "mental_models": _TableState(column="text", index=None, rows=5),
        },
    )

    assert conn.ddl == [
        "CREATE EXTENSION IF NOT EXISTS pgroonga CASCADE",
        "CREATE INDEX IF NOT EXISTS idx_mental_models_text_search ON public.mental_models "
        f"USING pgroonga ({mental_models_text_document()}) "
        "WITH (tokenizer='TokenBigram', normalizer='NormalizerNFKC150')",
    ]


# --- knowledge-bank passages (#7057) ------------------------------------------------------------

_MEMORY_NATIVE = {
    "memory_units": _TableState(column="tsvector", index="gin", rows=20),
    "mental_models": _TableState(column="tsvector", index="gin", rows=5),
}


def _memory_on(extension: str) -> dict[str, _TableState]:
    column, index = {
        "native": ("tsvector", "gin"),
        "vchord": ("bm25vector", "bm25"),
        "pg_textsearch": ("text", "bm25"),
        "pgroonga": ("text", "pgroonga"),
        "pg_search": ("text", "bm25"),
    }[extension]
    indexdef = "WITH (key_field='id')" if extension == "pg_search" else ""
    state = _TableState(column=column, index=index, rows=3, indexdef=indexdef)
    return {"memory_units": state, "mental_models": state}


def test_kb_passages_as_migrated_is_left_alone_on_native(monkeypatch):
    """The default: the migration's tsvector column and GIN index, under their original name
    idx_kb_passages_search, already match — no DDL, no second index under a new name."""
    conn = _run(
        monkeypatch,
        {**_MEMORY_NATIVE, "kb_passages": _TableState(column="tsvector", index="gin", rows=50)},
        extension="native",
    )

    assert conn.table_checks == ["memory_units", "mental_models", "kb_passages", "session_turns"]
    _assert_no_schema_changes(conn)


@pytest.mark.parametrize(
    ("extension", "column_ddl", "index_ddl"),
    [
        (
            "pg_search",
            "ALTER TABLE public.kb_passages ADD COLUMN IF NOT EXISTS search_vector TEXT GENERATED ALWAYS AS "
            "((length(bank_id)::text || ':' || bank_id || length(document_id)::text || ':' || document_id "
            "|| ':' || idx::text)) STORED",
            "CREATE INDEX IF NOT EXISTS idx_kb_passages_search ON public.kb_passages "
            "USING bm25 (search_vector, text) WITH (key_field='search_vector')",
        ),
        (
            "pg_textsearch",
            "ALTER TABLE public.kb_passages ADD COLUMN IF NOT EXISTS search_vector TEXT",
            "CREATE INDEX IF NOT EXISTS idx_kb_passages_search ON public.kb_passages "
            "USING bm25(text) WITH (text_config='simple')",
        ),
        (
            "pgroonga",
            "ALTER TABLE public.kb_passages ADD COLUMN IF NOT EXISTS search_vector TEXT",
            "CREATE INDEX IF NOT EXISTS idx_kb_passages_search ON public.kb_passages "
            "USING pgroonga (text) WITH (tokenizer='TokenBigram', normalizer='NormalizerNFKC150')",
        ),
        (
            "vchord",
            "ALTER TABLE public.kb_passages ADD COLUMN IF NOT EXISTS search_vector bm25_catalog.bm25vector",
            "CREATE INDEX IF NOT EXISTS idx_kb_passages_search ON public.kb_passages "
            "USING bm25 (search_vector bm25_catalog.bm25_ops)",
        ),
    ],
)
def test_empty_kb_passages_take_the_configured_backend(monkeypatch, extension, column_ddl, index_ddl):
    conn = _run(
        monkeypatch,
        {**_memory_on(extension), "kb_passages": _TableState(column="tsvector", index="gin", rows=0)},
        extension=extension,
    )

    assert "DROP INDEX IF EXISTS public.idx_kb_passages_search" in conn.ddl
    assert "ALTER TABLE public.kb_passages DROP COLUMN IF EXISTS search_vector" in conn.ddl
    assert column_ddl in conn.ddl
    assert conn.ddl[-1] == index_ddl
    assert not any("memory_units" in s or "mental_models" in s for s in conn.ddl)


@pytest.mark.parametrize("extension", ["pg_search", "pg_textsearch", "pgroonga", "vchord"])
def test_populated_kb_passages_refuse_a_backend_switch(monkeypatch, extension):
    """Knowledge-bank passages refuse a switch exactly as the memory tables do: no in-place conversion."""
    conn = _connect(
        monkeypatch,
        {**_memory_on(extension), "kb_passages": _TableState(column="tsvector", index="gin", rows=50)},
    )

    with pytest.raises(RuntimeError, match=r"(?s)kb_passages\(50 rows\).*repair-knowledge-bank --all") as refused:
        migrations.ensure_text_search_extension("postgresql://unused", text_search_extension=extension)
    # Only knowledge banks are off: deleting memories or moving the server back would not help (#7264).
    assert "DELETE FROM" not in str(refused.value)

    _assert_no_schema_changes(conn)


def test_kb_passages_pg_search_tokenizer_reaches_the_index(monkeypatch):
    conn = _connect(
        monkeypatch,
        {**_memory_on("pg_search"), "kb_passages": _TableState(column="tsvector", index="gin", rows=0)},
    )
    migrations.ensure_text_search_extension(
        "postgresql://unused", text_search_extension="pg_search", pg_search_tokenizer="jieba"
    )

    assert conn.ddl[-1] == (
        "CREATE INDEX IF NOT EXISTS idx_kb_passages_search ON public.kb_passages "
        "USING bm25 (search_vector, (text::pdb.jieba)) WITH (key_field='search_vector')"
    )


def test_store_owned_memories_still_reconciles_kb_passages(monkeypatch):
    """A custom memories store owns the memories, not the knowledge banks."""
    conn = _run(
        monkeypatch,
        {**_MEMORY_NATIVE, "kb_passages": _TableState(column="tsvector", index="gin", rows=0)},
        extension="pgroonga",
        store_owned_memories=True,
    )

    assert conn.table_checks == ["kb_passages", "session_turns"]
    assert conn.ddl[0] == "DROP INDEX IF EXISTS public.idx_mental_models_text_search"
    assert conn.ddl[-1].startswith(
        "CREATE INDEX IF NOT EXISTS idx_kb_passages_search ON public.kb_passages USING pgroonga"
    )


def test_a_knowledge_only_refusal_names_the_passages_own_backend(monkeypatch):
    """The empty memory tables may sit on yet another shape: the message names what kb_passages is on."""
    empty_elsewhere = _TableState(column="text", index="bm25", rows=0)
    conn = _connect(
        monkeypatch,
        {
            "memory_units": empty_elsewhere,
            "mental_models": empty_elsewhere,
            "kb_passages": _TableState(column="tsvector", index="gin", rows=50),
        },
    )

    with pytest.raises(RuntimeError, match="passages are on text search native, but pgroonga is configured"):
        migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="pgroonga")


# --- pg_search filter columns (#7479) -----------------------------------------------------------


def _pg_search_tables(indexdef: str) -> dict[str, _TableState]:
    state = _TableState(column="text", index="bm25", rows=3, indexdef=indexdef)
    return {"memory_units": state, "mental_models": state}


def test_populated_pg_search_index_without_filter_columns_is_rebuilt_with_them(monkeypatch):
    """bank_id / fact_type outside the BM25 index each cost a match-all scan with a heap
    fetch per row. An index built before them is rebuilt in place: it needs no backfill, so a
    populated table neither refuses (as a backend switch would) nor loses its column."""
    conn = _connect(
        monkeypatch,
        _pg_search_tables("USING bm25 (id, text, context, text_signals) WITH (key_field=id)"),
        pdb_literal=True,
    )
    migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="pg_search")

    assert conn.ddl == [
        "DROP INDEX IF EXISTS public.idx_memory_units_text_search",
        "CREATE INDEX IF NOT EXISTS idx_memory_units_text_search ON public.memory_units USING bm25 "
        "(id, text, text_signals, (bank_id::pdb.literal), (fact_type::pdb.literal)) WITH (key_field='id')",
        "DROP INDEX IF EXISTS public.idx_mental_models_text_search",
        "CREATE INDEX IF NOT EXISTS idx_mental_models_text_search ON public.mental_models USING bm25 "
        "(id, name, content, (bank_id::pdb.literal)) WITH (key_field='id')",
    ]
    # Each table is locked before its index is dropped, so a replica booting alongside waits.
    locks = [i for i, sql in enumerate(conn.statements) if sql.startswith("LOCK TABLE")]
    drops = [i for i, sql in enumerate(conn.statements) if sql.startswith("DROP INDEX")]
    assert len(locks) == 2 and all(lock < drop for lock, drop in zip(locks, drops))
    assert conn.commits == 2


def test_pg_search_rebuild_left_to_the_replica_that_got_there_first(monkeypatch):
    """Replicas boot together and all see the old index; the first rebuilds under the table lock,
    the others wait on it and must not drop the index it just built."""
    conn = _connect(
        monkeypatch,
        _pg_search_tables("USING bm25 (id, text, context, text_signals) WITH (key_field=id)"),
        pdb_literal=True,
    )
    conn.rebuilt_by_other_replica = "USING bm25 (id, text, text_signals, ((bank_id)::pdb.literal))"
    migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="pg_search")

    assert conn.ddl == []


def test_pg_search_index_with_filter_columns_is_left_alone(monkeypatch):
    conn = _connect(
        monkeypatch,
        _pg_search_tables("USING bm25 (id, text, text_signals, ((bank_id)::pdb.literal)) WITH (key_field=id)"),
        pdb_literal=True,
    )
    migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="pg_search")

    _assert_no_schema_changes(conn)


def test_pg_search_without_pdb_literal_keeps_its_index(monkeypatch):
    """A pg_search older than the pdb.* types cannot index the filter columns: no rebuild."""
    conn = _connect(monkeypatch, _pg_search_tables("USING bm25 (id, text, context, text_signals) WITH (key_field=id)"))
    migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="pg_search")

    _assert_no_schema_changes(conn)


def test_vchord_without_its_tokenizer_gets_one(monkeypatch):
    """VectorChord BM25 calls tokenize(..., 'llmlingua2') on every write and query; only the docker
    compose recipe's init step used to create pg_tokenizer and that tokenizer."""
    conn = _Connection(_memory_on("vchord"), vchord_tokenizer=False)
    monkeypatch.setattr(migrations, "create_engine", lambda *args, **kwargs: _Engine(conn))
    migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="vchord")

    assert conn.ddl == ["CREATE EXTENSION IF NOT EXISTS pg_tokenizer CASCADE"]
    assert any("create_tokenizer('llmlingua2'" in sql for sql in conn.statements)
    assert conn.commits == 1


def test_vchord_tokenizer_created_by_another_replica_is_not_an_error(monkeypatch):
    """Two replicas both see no tokenizer; the second's create_tokenizer fails with "already exists"."""

    class _Racing(_Connection):
        def execute(self, statement, params=None):
            if "create_tokenizer" in str(statement):
                self.vchord_tokenizer = True  # the other replica committed first
                raise RuntimeError('tokenizer "llmlingua2" already exists')
            return super().execute(statement, params)

    conn = _Racing(_memory_on("vchord"), vchord_tokenizer=False)
    monkeypatch.setattr(migrations, "create_engine", lambda *args, **kwargs: _Engine(conn))
    migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="vchord")

    assert conn.commits == 1


def test_vchord_with_its_tokenizer_is_left_alone(monkeypatch):
    _assert_no_schema_changes(_run(monkeypatch, _memory_on("vchord"), extension="vchord"))


def test_pg_search_rebuild_waits_for_a_busy_table_only_so_long(monkeypatch):
    """Queued behind a long transaction of a replica still serving, the lock would hold every read and
    write of the table behind it. Past the timeout the rebuild is skipped and the old index kept."""
    from sqlalchemy.exc import OperationalError

    class _LockNotAvailable(Exception):
        pgcode = "55P03"

    class _Busy(_Connection):
        def execute(self, statement, params=None):
            if str(statement).startswith("LOCK TABLE"):
                self.statements.append(str(statement))
                raise OperationalError("LOCK TABLE", {}, _LockNotAvailable())
            return super().execute(statement, params)

    conn = _Busy(
        _pg_search_tables("USING bm25 (id, text, context, text_signals) WITH (key_field=id)"), pdb_literal=True
    )
    monkeypatch.setattr(migrations, "create_engine", lambda *args, **kwargs: _Engine(conn))
    migrations.ensure_text_search_extension("postgresql://unused", text_search_extension="pg_search")

    assert conn.ddl == []
    assert any("lock_timeout = '5s'" in sql for sql in conn.statements)
