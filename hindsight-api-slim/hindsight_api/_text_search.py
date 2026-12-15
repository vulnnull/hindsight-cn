"""Text-search SQL shapes shared by index DDL and the queries that must hit it.

A PostgreSQL expression index is only selectable when the query repeats the
indexed expression verbatim, so the DDL (``migrations.py`` and the Alembic
versions) and the read arms (``engine/sql/postgresql.py``) cannot be allowed to
drift. Both sides call the helpers here — same idea as
``_pg_search.pg_search_bm25_columns``.
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)


def mental_models_text_document(alias: str | None = None) -> str:
    """The ``mental_models`` full-text document: model/page name + content.

    Mirrors the generating expression of the native tsvector column created by
    the ``n9i0j1k2l3m4`` (learnings / pinned_reflections) migration, so every
    backend indexes and queries the exact same document. ``content`` is NOT NULL,
    hence the deliberate lack of a ``COALESCE`` around it.

    ``alias`` qualifies the columns for queries that join the table (``mm``);
    leave it unset for DDL, where the expression is already table-scoped.
    """
    prefix = f"{alias}." if alias else ""
    return f"(COALESCE({prefix}name, '') || ' ' || {prefix}content)"


def text_search_index_name(table_name: str) -> str:
    """The text-search index of a table the reconcile covers: ``idx_<table>_text_search``, except
    ``kb_passages``, whose index was named ``idx_kb_passages_search`` by the ``k7b1c2d3e4f5`` migration
    before the reconcile covered it. Kept, so its existing native GIN index is recognised as is rather
    than built a second time under a new name."""
    if table_name == "kb_passages":
        return "idx_kb_passages_search"
    return f"idx_{table_name.replace('.', '_')}_text_search"


def kb_passages_search_key() -> str:
    """A unique key for a ``kb_passages`` row, which ParadeDB's ``key_field`` needs: the table's primary
    key is ``(bank_id, document_id, idx)`` and pg_search takes one column. On pg_search the table's
    ``search_vector`` is generated from this. Length-prefixed, so no two rows share a key whatever their
    ids hold."""
    return (
        "(length(bank_id)::text || ':' || bank_id || length(document_id)::text || ':' || document_id"
        " || ':' || idx::text)"
    )


def session_turns_search_key() -> str:
    """The same for a ``session_turns`` row, whose primary key is ``(bank_id, session_id, seq)``."""
    return (
        "(length(bank_id)::text || ':' || bank_id || length(session_id)::text || ':' || session_id || ':' || seq::text)"
    )


# Tables whose text search covers one plain ``text`` column in no language ('simple' words), keyed on
# pg_search by a generated ``search_vector``: knowledge-bank passages, and session turns, which copied
# the passages' layout. The reconcile (migrations.ensure_text_search_extension) and the BM25 arms
# (engine/sql/postgresql.page_bm25_arm) treat them alike; the value is the table's pg_search key.
SINGLE_TEXT_TABLES = {"kb_passages": kb_passages_search_key, "session_turns": session_turns_search_key}


# A session turn's searchable text is capped: a long one (a tool's output) is indexed by its first and
# last 4 KB. Measured at 1M turns (2026-12): 5.95 GB -> 4.32 GB on disk, and ranking a common word
# p50 449 -> 144 ms, as ts_rank_cd reads every matching row's vector. The insert, the reindex after
# an import and the search snippet all use this one function, so the snippet only ever shows words
# the index holds (cutting it from the whole text also cost +170 ms p50).
SESSION_TURN_TEXT_CAP_BYTES = 8192
SESSION_TURN_TEXT_KEEP_CHARS = 4096


def session_turns_indexed_text(text: str | None) -> str:
    """The part of a turn's ``text`` that is indexed: a long one's first and last 4 KB.

    Cut in Python, by character, never in SQL: on a ``SQL_ASCII`` database ``left()``/``right()``
    count bytes, split a multibyte character and fail the statement, an append included (#5986).
    The callers bind the result instead of the column."""
    text = text or ""
    if len(text.encode()) <= SESSION_TURN_TEXT_CAP_BYTES:
        return text
    return f"{text[:SESSION_TURN_TEXT_KEEP_CHARS]} {text[-SESSION_TURN_TEXT_KEEP_CHARS:]}"


def create_session_turns_native_index(conn: Any, schema_prefix: str) -> None:
    """The native GIN index of ``session_turns`` (``idx_session_turns_text_search``), used by the
    migration that creates the table and by the text-search reconcile, so both build the same one.

    - Over ``(bank_id, search_vector)`` with ``btree_gin``: a search stays inside its bank. Small banks
      next to big ones, p95 23 ms -> 1.6 ms (1M turns). Where ``btree_gin`` cannot be installed it
      falls back to ``search_vector`` alone, as alembic ``7c2e5a9d1f40`` does for entities: slower
      on small banks, same results.
    - ``fastupdate = off``: with the pending list on, an append stalled up to 530 ms whenever it
      flushed; off, p99 18 ms at 7.7k turns/s with 4 writers.
    - A stored tsvector, not an expression index: ranking had to recompute every match's vector and
      was 45x slower.

    ``conn`` is a SQLAlchemy connection; ``schema_prefix`` is ``'"schema".'`` or empty.
    """
    from sqlalchemy import text

    from ._pg_extensions import create_extension

    columns = "search_vector"
    try:
        with conn.begin_nested():
            create_extension(conn, "btree_gin")
        columns = "bank_id, search_vector"
    except Exception as exc:  # managed services without btree_gin keep a bank-agnostic index
        logger.warning(f"btree_gin is not available ({exc}); session turn search scans every bank's index entries")
    conn.execute(
        text(
            f"CREATE INDEX IF NOT EXISTS {text_search_index_name('session_turns')} "
            f"ON {schema_prefix}session_turns USING GIN ({columns}) WITH (fastupdate = off)"
        )
    )
