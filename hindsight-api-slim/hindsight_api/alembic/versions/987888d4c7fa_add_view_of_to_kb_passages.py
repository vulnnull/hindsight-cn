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


def _pg_upgrade() -> None:
    schema = _pg_schema_prefix()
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
