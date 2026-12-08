"""A vector backend switch over existing knowledge-bank passages refuses to start, as memory banks do.

The knowledge store builds its vector indexes itself on first use; the startup reconcile
(`ensure_vector_extension`) only has to refuse when passages already sit under an index of another type.
"""

import contextlib
import logging
from dataclasses import replace

import pytest
from sqlalchemy import create_engine, text
from typer.testing import CliRunner

from hindsight_api import migrations
from hindsight_api.admin import cli
from hindsight_api.config import HindsightConfig, _get_raw_config, clear_config_cache
from hindsight_api.migrations import (
    _kb_vector_tables_on_other_index,
    convert_knowledge_backends,
    ensure_text_search_extension,
    ensure_vector_extension,
    run_migrations,
)


def _config(vector_extension: str, text_search_extension: str) -> HindsightConfig:
    return replace(_get_raw_config(), vector_extension=vector_extension, text_search_extension=text_search_extension)


def _reset(engine, schema: str) -> None:
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


def _kb_on_ivfflat(engine, schema: str, *, rows: int) -> None:
    """Passages under an index that is not the configured pgvector's HNSW: the state a backend switch leaves."""
    with engine.connect() as conn:
        conn.execute(text(f'ALTER TABLE "{schema}".kb_passages ALTER COLUMN embedding TYPE vector(3)'))
        conn.execute(text("SET session_replication_role = replica"))  # skip the kb_documents foreign key
        for i in range(rows):
            conn.execute(
                text(
                    f'INSERT INTO "{schema}".kb_passages (bank_id, document_id, idx, modality, embedding) '
                    "VALUES ('b', 'd', :i, 'text', '[1,0,0]')"
                ),
                {"i": i},
            )
        conn.execute(text("SET session_replication_role = DEFAULT"))
        conn.execute(
            text(f'CREATE INDEX idx_kbp_emb_x ON "{schema}".kb_passages USING ivfflat (embedding vector_cosine_ops)')
        )
        conn.commit()


@pytest.mark.xdist_group("vecidx_pg0")
def test_populated_kb_passages_refuse_a_vector_backend_switch(fresh_db_url):
    schema = "kbvec_populated"
    engine = create_engine(fresh_db_url)
    try:
        _reset(engine, schema)
        run_migrations(fresh_db_url, schema=schema)
        _kb_on_ivfflat(engine, schema, rows=2)

        with pytest.raises(RuntimeError, match=r"(?s)kb_passages\(2 rows\).*repair-knowledge-bank --all") as refused:
            ensure_vector_extension(fresh_db_url, vector_extension="pgvector", schema=schema)
        # Only knowledge banks are off: deleting memories or moving the server back would not help (#7264).
        assert "DELETE FROM" not in str(refused.value) and "HINDSIGHT_API_VECTOR_EXTENSION" not in str(refused.value)
    finally:
        _reset(engine, schema)
        engine.dispose()


@pytest.mark.xdist_group("vecidx_pg0")
def test_empty_kb_passages_leave_the_rebuild_to_the_store(fresh_db_url):
    schema = "kbvec_empty"
    engine = create_engine(fresh_db_url)
    try:
        _reset(engine, schema)
        run_migrations(fresh_db_url, schema=schema)
        _kb_on_ivfflat(engine, schema, rows=0)

        ensure_vector_extension(fresh_db_url, vector_extension="pgvector", schema=schema)  # no error
    finally:
        _reset(engine, schema)
        engine.dispose()


@pytest.mark.xdist_group("vecidx_pg0")
def test_convert_knowledge_backends_lets_a_refused_switch_start(fresh_db_url):
    """`hindsight-admin repair-knowledge-bank`: what startup refuses boots after it, passages untouched."""
    schema = "kbvec_convert"
    engine = create_engine(fresh_db_url)
    try:
        _reset(engine, schema)
        run_migrations(fresh_db_url, schema=schema)
        _kb_on_ivfflat(engine, schema, rows=2)
        with engine.connect() as conn:
            # Text search on another backend's shape: pg_textsearch's dummy TEXT column, no index.
            conn.execute(text(f'DROP INDEX "{schema}".idx_kb_passages_search'))
            conn.execute(text(f'ALTER TABLE "{schema}".kb_passages DROP COLUMN search_vector'))
            conn.execute(text(f'ALTER TABLE "{schema}".kb_passages ADD COLUMN search_vector TEXT'))
            conn.execute(text(f"UPDATE \"{schema}\".kb_passages SET text = 'hello world'"))
            conn.commit()
        with pytest.raises(RuntimeError, match="repair-knowledge-bank"):
            ensure_vector_extension(fresh_db_url, vector_extension="pgvector", schema=schema)
        with pytest.raises(RuntimeError, match="repair-knowledge-bank"):
            ensure_text_search_extension(fresh_db_url, text_search_extension="native", schema=schema)

        preview = convert_knowledge_backends(fresh_db_url, _config("pgvector", "native"), schema=schema, dry_run=True)
        assert preview.dropped_vector_indexes == ["idx_kbp_emb_x"] and preview.text_search_converted
        with pytest.raises(RuntimeError, match="repair-knowledge-bank"):  # the dry run changed nothing
            ensure_vector_extension(fresh_db_url, vector_extension="pgvector", schema=schema)

        result = convert_knowledge_backends(fresh_db_url, _config("pgvector", "native"), schema=schema)
        assert result.dropped_vector_indexes == ["idx_kbp_emb_x"]
        assert result.text_search_converted

        ensure_vector_extension(fresh_db_url, vector_extension="pgvector", schema=schema)  # no error
        ensure_text_search_extension(fresh_db_url, text_search_extension="native", schema=schema)  # no error
        with engine.connect() as conn:
            matches = conn.execute(
                text(
                    f'SELECT COUNT(*) FROM "{schema}".kb_passages '
                    "WHERE search_vector @@ to_tsquery('simple', 'hello')"
                )
            ).scalar()
        assert matches == 2  # every stored passage is searchable again
        # A second run finds nothing left to do.
        again = convert_knowledge_backends(fresh_db_url, _config("pgvector", "native"), schema=schema)
        assert again.dropped_vector_indexes == [] and not again.text_search_converted
    finally:
        _reset(engine, schema)
        engine.dispose()


@pytest.mark.xdist_group("vecidx_pg0")
def test_convert_knowledge_backends_drops_pre_131_hnsw_for_pgvectorscale(fresh_db_url, monkeypatch):
    """#7264: before 1.3.1 knowledge banks always built HNSW, so a pgvectorscale deployment refused to boot."""
    schema = "kbvec_pre131"
    engine = create_engine(fresh_db_url)
    try:
        _reset(engine, schema)
        run_migrations(fresh_db_url, schema=schema)
        _kb_on_ivfflat(engine, schema, rows=2)
        with engine.connect() as conn:
            conn.execute(text(f'DROP INDEX "{schema}".idx_kbp_emb_x'))
            conn.execute(
                text(
                    f'CREATE INDEX idx_kbp_emb_0123 ON "{schema}".kb_passages USING hnsw (embedding vector_cosine_ops)'
                )
            )
            conn.commit()
            assert [t.table_name for t in _kb_vector_tables_on_other_index(conn, schema, "diskann")] == ["kb_passages"]

        # pg0 has no pgvectorscale to install; the drop is what is under test here.
        monkeypatch.setattr(migrations, "bootstrap_extension", lambda conn, ext: None)
        convert_knowledge_backends(fresh_db_url, _config("pgvectorscale", "native"), schema=schema)

        with engine.connect() as conn:
            assert _kb_vector_tables_on_other_index(conn, schema, "diskann") == []
    finally:
        _reset(engine, schema)
        engine.dispose()


@pytest.mark.xdist_group("vecidx_pg0")
def test_convert_knowledge_backends_skips_a_schema_without_knowledge_tables(fresh_db_url):
    """A tenant schema that never ran migrations: nothing to repair, and no crash for the schemas after it."""
    schema = "kbvec_unmigrated"
    engine = create_engine(fresh_db_url)
    try:
        _reset(engine, schema)
        with engine.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.commit()

        result = convert_knowledge_backends(fresh_db_url, _config("pgvector", "pgroonga"), schema=schema)

        assert result.no_knowledge_tables
        assert result.dropped_vector_indexes == [] and not result.text_search_converted
    finally:
        _reset(engine, schema)
        engine.dispose()


class _Result:
    def __init__(self, value=None, rows=()):
        self.value, self.rows = value, list(rows)

    def scalar(self):
        return self.value

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class _NativeKbConnection:
    """kb_passages as every release before 1.3.1 left it: a native tsvector column and its GIN index."""

    def __init__(self, *, has_index: bool = True):
        self.ddl: list[str] = []
        self.has_index = has_index

    def begin_nested(self):
        return contextlib.nullcontext()

    def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        if "information_schema.tables" in sql:
            return _Result(True)
        if "information_schema.columns" in sql:
            return _Result("tsvector")
        if "pg_am" in sql:
            gin = ("gin", "CREATE INDEX idx_kb_passages_search ON public.kb_passages USING gin")
            return _Result(rows=[gin] if self.has_index else [])
        if "pg_get_indexdef" in sql:
            return _Result(rows=[])  # no knowledge vector index
        if "pg_extension" in sql:
            # pgvector is there, as on any migrated schema; the text backend is not yet, and nothing is
            # stranded outside the search path.
            installed = params is not None and params.get("name") == "vector"
            return _Result(rows=[("public", True)] if installed else [])
        if not sql.startswith("SELECT"):
            self.ddl.append(sql)
        return _Result()

    def commit(self):
        pass


class _Engine:
    def __init__(self, conn):
        self.conn = conn

    def connect(self):
        conn = self.conn

        class _Ctx:
            def __enter__(self):
                return conn

            def __exit__(self, *exc):
                return False

        return _Ctx()

    def dispose(self):
        pass


@pytest.mark.parametrize(
    ("extension", "extension_name", "column_ddl", "fill", "index_ddl"),
    [
        ("pgroonga", "pgroonga", "search_vector TEXT", None, "USING pgroonga (text)"),
        ("pg_textsearch", "pg_textsearch", "search_vector TEXT", None, "USING bm25(text) WITH (text_config='simple')"),
        ("pg_search", "pg_search", "GENERATED ALWAYS AS", None, "WITH (key_field='search_vector')"),
        (
            "vchord",
            "vchord_bm25",
            "search_vector bm25_catalog.bm25vector",
            'UPDATE "public".kb_passages SET search_vector = tokenize(',
            "USING bm25 (search_vector bm25_catalog.bm25_ops)",
        ),
    ],
)
def test_convert_knowledge_backends_rebuilds_text_search_for_each_backend(
    monkeypatch, extension, extension_name, column_ddl, fill, index_ddl
):
    conn = _NativeKbConnection()
    monkeypatch.setattr(migrations, "create_engine", lambda *args, **kwargs: _Engine(conn))

    result = convert_knowledge_backends("postgresql://unused", _config("pgvector", extension), schema="public")

    assert result.text_search_converted
    assert conn.ddl[:3] == [
        f"CREATE EXTENSION IF NOT EXISTS {extension_name} CASCADE",  # a schema born native never had it
        'DROP INDEX IF EXISTS "public".idx_kb_passages_search',
        'ALTER TABLE "public".kb_passages DROP COLUMN IF EXISTS search_vector',
    ]
    assert any(column_ddl in s for s in conn.ddl if s.startswith("ALTER TABLE public.kb_passages ADD COLUMN"))
    updates = [s for s in conn.ddl if s.startswith("UPDATE")]
    if fill:  # tokenize() resolves only with vchord's schemas on the path, as on the server's connections
        assert conn.ddl[conn.ddl.index(updates[0]) - 1].startswith('SET LOCAL search_path TO "$user", "public"')
    assert [u.startswith(fill) for u in updates] == ([True] if fill else [])
    assert index_ddl in conn.ddl[-1]


@pytest.mark.xdist_group("vecidx_pg0")
def test_repair_knowledge_bank_command_converts_and_builds_the_banks_indexes(fresh_db_url, monkeypatch):
    """The command end to end: a dry run changes nothing, the repair leaves every bank indexed, startup passes."""
    schema = "kbvec_cli"
    engine = create_engine(fresh_db_url)
    try:
        _reset(engine, schema)
        run_migrations(fresh_db_url, schema=schema)
        _kb_on_ivfflat(engine, schema, rows=2)
        with engine.connect() as conn:
            conn.execute(text(f"INSERT INTO \"{schema}\".banks (bank_id, kind) VALUES ('b', 'knowledge')"))
            conn.commit()
        monkeypatch.setenv("HINDSIGHT_API_DATABASE_URL", fresh_db_url)
        monkeypatch.setenv("HINDSIGHT_API_VECTOR_EXTENSION", "pgvector")
        clear_config_cache()  # the index build reads the cached config: let it see the env above

        def run(*args: str):
            # Logging off: a record logged inside CliRunner.invoke closes its stream
            # (see test_hnsw_indexes_store_owned).
            logging.disable(logging.CRITICAL)
            try:
                return CliRunner().invoke(
                    cli.app, ["repair-knowledge-bank", "--schema", schema, *args], catch_exceptions=False
                )
            finally:
                logging.disable(logging.NOTSET)

        assert run().exit_code == 2  # --all is required

        preview = run("--all", "--dry-run")
        assert preview.exit_code == 0, preview.output
        assert f"{schema}: 1 vector index(es) would be dropped" in preview.output
        with pytest.raises(RuntimeError, match="repair-knowledge-bank"):
            ensure_vector_extension(fresh_db_url, vector_extension="pgvector", schema=schema)

        repaired = run("--all")
        assert repaired.exit_code == 0, repaired.output
        ensure_vector_extension(fresh_db_url, vector_extension="pgvector", schema=schema)  # no error
        with engine.connect() as conn:
            built = (
                conn.execute(
                    text(
                        "SELECT indexdef FROM pg_indexes WHERE schemaname = :s AND tablename = 'kb_passages' "
                        "AND indexname LIKE 'idx\\_kbp\\_emb\\_%'"
                    ),
                    {"s": schema},
                )
                .scalars()
                .all()
            )
        assert len(built) == 1 and "USING hnsw" in built[0] and "bank_id = 'b'" in built[0]
    finally:
        clear_config_cache()
        _reset(engine, schema)
        engine.dispose()


def test_repair_knowledge_bank_reports_a_failed_schema_and_repairs_the_rest(monkeypatch):
    """One broken tenant must not leave the schemas after it unrepaired: it is reported, and the run exits 1."""
    repaired: list[str] = []

    def convert(database_url, config, schema=None, dry_run=False):
        if schema == "t_broken":
            raise RuntimeError("extension pgroonga is not available")
        repaired.append(schema)
        return migrations.KnowledgeBackendConversion(schema, [], False, no_knowledge_tables=schema == "t_empty")

    async def schemas(_base):
        return ["t_broken", "t_ok", "t_empty"]

    monkeypatch.setattr(migrations, "convert_knowledge_backends", convert)
    monkeypatch.setattr(cli, "_resolve_schemas", schemas)
    monkeypatch.setenv("HINDSIGHT_API_DATABASE_URL", "postgresql://unused/db")
    logging.disable(logging.CRITICAL)
    try:
        result = CliRunner().invoke(cli.app, ["repair-knowledge-bank", "--all", "--dry-run"], catch_exceptions=False)
    finally:
        logging.disable(logging.NOTSET)

    assert result.exit_code == 1, result.output
    assert repaired == ["t_ok", "t_empty"]
    assert "t_empty: no knowledge-bank tables (migrations not run), skipped" in result.output
    assert "t_broken: FAILED: extension pgroonga is not available" in result.output


def test_convert_knowledge_backends_builds_only_a_missing_index_over_a_matching_column(monkeypatch):
    """The column is already native and only its index is gone: the index is built, the rows are not rewritten."""
    conn = _NativeKbConnection(has_index=False)
    monkeypatch.setattr(migrations, "create_engine", lambda *args, **kwargs: _Engine(conn))

    result = convert_knowledge_backends("postgresql://unused", _config("pgvector", "native"), schema="public")

    assert result.text_search_converted
    assert conn.ddl == [
        "CREATE INDEX IF NOT EXISTS idx_kb_passages_search ON public.kb_passages USING gin(search_vector)"
    ]


@pytest.mark.xdist_group("vecidx_pg0")
def test_a_text_backend_postgres_lacks_fails_with_its_own_error(fresh_db_url):
    """A failed CREATE EXTENSION aborts the transaction; the operator must see why, not 'transaction is aborted'."""
    engine = create_engine(fresh_db_url)
    try:
        with engine.connect() as conn:
            with pytest.raises(Exception, match='extension "pgroonga" is not available'):
                migrations._ensure_text_search_backend_installed(conn, "pgroonga")
    finally:
        engine.dispose()
