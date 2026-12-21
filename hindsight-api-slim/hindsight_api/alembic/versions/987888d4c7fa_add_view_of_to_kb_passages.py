"""Add view_of to kb_passages and kb_staged_passages

An ingest extension can return several pictures or clips of one thing in one file, such as a 3D
model drawn from several corners, and mark them with the same ``view_of``. Search then returns
them as one result. NULL (every existing passage) is a passage of its own. A nullable column
with no default is a catalog-only change in PostgreSQL, so it does not rewrite either table.
Knowledge-bank tables are PostgreSQL-only (see k7b1c2d3e4f5), so Oracle is a no-op.

Revision ID: 987888d4c7fa
Revises: d8f3b1a6c2e9
Create Date: 2026-12-14
"""

from collections.abc import Sequence

from alembic import context, op

from hindsight_api.alembic._dialect import run_for_dialect

revision: str = "987888d4c7fa"
down_revision: str | Sequence[str] | None = "d8f3b1a6c2e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _pg_schema_prefix() -> str:
    """Schema-qualifier for raw SQL on PG (multi-tenant search_path)."""
    schema = context.config.get_main_option("target_schema")
    return f'"{schema}".' if schema else ""


def _ensure_staged_tables(schema: str) -> None:
    """Create the staged-passage tables where k7b1c2d3e4f5 ran before it made them.

    They were added to k7b1c2d3e4f5 (#6525) after that revision had already shipped, so a schema
    upgraded past it in between has the other knowledge-bank tables but not these two, and the
    ALTER below would fail on it. Same DDL as k7b1c2d3e4f5; a no-op where they exist.
    """
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS {schema}kb_staged_passages (
            bank_id TEXT NOT NULL,
            document_id TEXT NOT NULL,
            idx INT NOT NULL,
            modality TEXT NOT NULL,
            text TEXT,
            page INT,
            start_ms INT,
            end_ms INT,
            media_key TEXT,
            embedding vector NOT NULL,
            PRIMARY KEY (bank_id, document_id, idx),
            FOREIGN KEY (bank_id, document_id) REFERENCES {schema}kb_documents(bank_id, document_id) ON DELETE CASCADE
        )
    """)
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS {schema}kb_staged_passage_vectors (
            bank_id TEXT NOT NULL,
            document_id TEXT NOT NULL,
            idx INT NOT NULL,
            role TEXT NOT NULL,
            n INT NOT NULL,
            embedding vector NOT NULL,
            PRIMARY KEY (bank_id, document_id, idx, role, n),
            FOREIGN KEY (bank_id, document_id, idx)
                REFERENCES {schema}kb_staged_passages(bank_id, document_id, idx) ON DELETE CASCADE
        )
    """)


def _pg_upgrade() -> None:
    schema = _pg_schema_prefix()
    _ensure_staged_tables(schema)
    for table in ("kb_passages", "kb_staged_passages"):
        op.execute(f"ALTER TABLE {schema}{table} ADD COLUMN IF NOT EXISTS view_of TEXT")


def _pg_downgrade() -> None:
    schema = _pg_schema_prefix()
    for table in ("kb_passages", "kb_staged_passages"):
        op.execute(f"ALTER TABLE {schema}{table} DROP COLUMN IF EXISTS view_of")


def upgrade() -> None:
    run_for_dialect(pg=_pg_upgrade)  # oracle slot intentionally absent: kb_* is PostgreSQL-only


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade)
