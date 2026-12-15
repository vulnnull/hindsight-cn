"""A session's resent messages are found by id in session_turns, not in a list on the sessions row

Every append rewrote ``sessions.seen_ids`` (the ids of the latest 2000 messages, ~80 KB) to store
about 1 KB of message. ``session_turns.message_id`` (filled from the turn's ``data->>'id'``) with a
unique index replaces it.

Revision ID: c7e2a9d4f1b3
Revises: b5d1e8a3c7f2
Create Date: 2026-12-14
"""

from collections.abc import Sequence

from alembic import context, op

from hindsight_api.alembic._dialect import run_for_dialect

revision: str = "c7e2a9d4f1b3"
down_revision: str | Sequence[str] | None = "b5d1e8a3c7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _pg_schema_prefix() -> str:
    """Schema-qualifier for raw SQL on PG (multi-tenant search_path)."""
    schema = context.config.get_main_option("target_schema")
    return f'"{schema}".' if schema else ""


def _pg_upgrade() -> None:
    schema = _pg_schema_prefix()
    op.execute(f"ALTER TABLE {schema}session_turns ADD COLUMN IF NOT EXISTS message_id TEXT")
    op.execute(
        f"UPDATE {schema}session_turns SET message_id = COALESCE(data->>'id', 'seq:' || seq) WHERE message_id IS NULL"
    )
    # A message stored twice (the id list kept only the latest 2000) keeps its id on its first turn.
    op.execute(
        f"""
        UPDATE {schema}session_turns t SET message_id = t.message_id || ':' || t.seq
        FROM (SELECT bank_id, session_id, message_id, min(seq) AS first FROM {schema}session_turns
              GROUP BY bank_id, session_id, message_id HAVING count(*) > 1) d
        WHERE t.bank_id = d.bank_id AND t.session_id = d.session_id AND t.message_id = d.message_id
          AND t.seq > d.first
        """
    )
    op.execute(f"ALTER TABLE {schema}session_turns ALTER COLUMN message_id SET NOT NULL")
    op.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS idx_session_turns_message "
        f"ON {schema}session_turns (bank_id, session_id, message_id)"
    )
    op.execute(f"ALTER TABLE {schema}sessions DROP COLUMN IF EXISTS seen_ids")


def _pg_downgrade() -> None:
    schema = _pg_schema_prefix()
    op.execute(f"ALTER TABLE {schema}sessions ADD COLUMN IF NOT EXISTS seen_ids JSONB NOT NULL DEFAULT '[]'::jsonb")
    op.execute(f"DROP INDEX IF EXISTS {schema}idx_session_turns_message")
    op.execute(f"ALTER TABLE {schema}session_turns DROP COLUMN IF EXISTS message_id")


def _oracle_execute_ignoring(sql: str, *codes: int) -> None:
    """Run a DDL statement and swallow the given ORA- codes (already exists / already gone)."""
    checks = " OR ".join(f"SQLCODE = {c}" for c in codes)
    block = f"BEGIN EXECUTE IMMEDIATE :stmt; EXCEPTION WHEN OTHERS THEN IF {checks} THEN NULL; ELSE RAISE; END IF; END;"
    op.get_bind().exec_driver_sql(block, {"stmt": sql.strip()})


def _oracle_upgrade() -> None:
    # CHAR semantics: an id within the API's 256 characters fits whatever its bytes.
    _oracle_execute_ignoring("ALTER TABLE session_turns ADD (message_id VARCHAR2(256 CHAR))", -1430)
    op.execute(
        "UPDATE session_turns SET message_id = COALESCE(JSON_VALUE(data, '$.id'), 'seq:' || seq) "
        "WHERE message_id IS NULL"
    )
    op.execute(
        """
        UPDATE session_turns t SET message_id = SUBSTR(t.message_id || ':' || t.seq, 1, 256)
        WHERE EXISTS (SELECT 1 FROM session_turns e WHERE e.bank_id = t.bank_id AND e.session_id = t.session_id
                      AND e.message_id = t.message_id AND e.seq < t.seq)
        """
    )
    _oracle_execute_ignoring("ALTER TABLE session_turns MODIFY (message_id NOT NULL)", -1442)
    _oracle_execute_ignoring(
        "CREATE UNIQUE INDEX idx_session_turns_message ON session_turns (bank_id, session_id, message_id)", -955
    )
    _oracle_execute_ignoring("ALTER TABLE sessions DROP COLUMN seen_ids", -904)


def _oracle_downgrade() -> None:
    _oracle_execute_ignoring(
        "ALTER TABLE sessions ADD (seen_ids CLOB DEFAULT '[]' NOT NULL CONSTRAINT sessions_seen_ids_json "
        "CHECK (seen_ids IS JSON))",
        -1430,
    )
    _oracle_execute_ignoring("DROP INDEX idx_session_turns_message", -1418)
    _oracle_execute_ignoring("ALTER TABLE session_turns DROP COLUMN message_id", -904)


def upgrade() -> None:
    run_for_dialect(pg=_pg_upgrade, oracle=_oracle_upgrade)


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade, oracle=_oracle_downgrade)
