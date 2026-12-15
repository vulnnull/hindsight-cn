"""Sessions: rename the stored verdicts and a thought's delivery time

The verdicts ``not_needed`` and ``wrong`` became ``all_clear`` and ``outdated`` (the words the agent
already writes), and a thought's ``handed_at`` became ``delivered_at``. Rewrites what is stored:
the counts in ``sessions.verdicts`` (summed when both names are there) and, in
``session_moments.thought``, the ``handed_at`` key and ``feedback.verdict``. ``watch_state`` and
``session_moments.record`` hold neither.

Revision ID: d8f3b1a6c2e9
Revises: c7e2a9d4f1b3
Create Date: 2026-12-14
"""

from collections.abc import Sequence

from alembic import context, op

from hindsight_api.alembic._dialect import run_for_dialect

revision: str = "d8f3b1a6c2e9"
down_revision: str | Sequence[str] | None = "c7e2a9d4f1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (old, new) for upgrade; downgrade swaps them.
_VERDICTS = (("not_needed", "all_clear"), ("wrong", "outdated"))
_TIME = ("handed_at", "delivered_at")


def _pg_schema_prefix() -> str:
    """Schema-qualifier for raw SQL on PG (multi-tenant search_path)."""
    schema = context.config.get_main_option("target_schema")
    return f'"{schema}".' if schema else ""


def _pg_rename(pairs: Sequence[tuple[str, str]], time: tuple[str, str]) -> None:
    schema = _pg_schema_prefix()
    for old, new in pairs:
        op.execute(
            f"""
            UPDATE {schema}sessions
            SET verdicts = (verdicts - '{old}')
                || jsonb_build_object('{new}', COALESCE((verdicts->>'{new}')::int, 0) + (verdicts->>'{old}')::int)
            WHERE verdicts ? '{old}'
            """
        )
        op.execute(
            f"""
            UPDATE {schema}session_moments
            SET thought = jsonb_set(thought, '{{feedback,verdict}}', '"{new}"'::jsonb)
            WHERE thought #>> '{{feedback,verdict}}' = '{old}'
            """
        )
    old, new = time
    op.execute(
        f"""
        UPDATE {schema}session_moments
        SET thought = (thought - '{old}') || jsonb_build_object('{new}', thought->'{old}')
        WHERE thought ? '{old}'
        """
    )


def _oracle_rename(pairs: Sequence[tuple[str, str]], time: tuple[str, str]) -> None:
    for old, new in pairs:
        op.execute(
            f"""
            UPDATE sessions
            SET verdicts = JSON_TRANSFORM(
                verdicts,
                SET '$.{new}' = NVL(JSON_VALUE(verdicts, '$.{new}' RETURNING NUMBER), 0)
                    + JSON_VALUE(verdicts, '$.{old}' RETURNING NUMBER),
                REMOVE '$.{old}'
                RETURNING CLOB
            )
            WHERE JSON_EXISTS(verdicts, '$.{old}')
            """
        )
        op.execute(
            f"""
            UPDATE session_moments
            SET thought = JSON_TRANSFORM(thought, SET '$.feedback.verdict' = '{new}' RETURNING CLOB)
            WHERE JSON_VALUE(thought, '$.feedback.verdict') = '{old}'
            """
        )
    old, new = time
    op.execute(
        f"""
        UPDATE session_moments
        SET thought = JSON_TRANSFORM(thought, RENAME '$.{old}' = '{new}' RETURNING CLOB)
        WHERE JSON_EXISTS(thought, '$.{old}')
        """
    )


def _swapped() -> list[tuple[str, str]]:
    return [(new, old) for old, new in _VERDICTS]


def _pg_upgrade() -> None:
    _pg_rename(_VERDICTS, _TIME)


def _pg_downgrade() -> None:
    _pg_rename(_swapped(), (_TIME[1], _TIME[0]))


def _oracle_upgrade() -> None:
    _oracle_rename(_VERDICTS, _TIME)


def _oracle_downgrade() -> None:
    _oracle_rename(_swapped(), (_TIME[1], _TIME[0]))


def upgrade() -> None:
    run_for_dialect(pg=_pg_upgrade, oracle=_oracle_upgrade)


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade, oracle=_oracle_downgrade)
