"""Add sessions: a live conversation a client streams in, and the watcher's side of it.

A session is one conversation (a coding agent's run, a support chat) that a client sends piece by
piece while it happens, and that may get thoughts back from Hindsight's memory watcher. Its words: a
*moment* is what the watcher looks at (a user's request, or a batch of the agent's work), and a
*thought* is what it sends the agent. One row per conversation, holding:

- the document the conversation is saved into; the turns themselves are rows of ``session_turns``,
  numbered by ``seq``: ``last_seq`` is the last one stored, ``saved_seq`` the last one saved into the
  document.
- ``seen_ids``: the ids of the latest messages, so an append retried after a lost response stores
  nothing twice.
- ``watch_state``: the watcher's running state (the request, the last steps, what it already said),
  and ``request_file``: the file the request points to ("Read JOB.md and do what it says"), in its own
  column because it is the largest part of that state and rarely changes, so an append need not
  rewrite it.
- ``outcomes``: how many moments ended each way, and ``verdicts``: how many thoughts the agent answered
  each way (used, known, not_needed, wrong). The moments and the thoughts themselves are rows of
  ``session_moments``: they were two arrays in this row that every check and every verdict rewrote
  whole, up to 151 KB per write on a long session (2026-12-09).
- the cursors that make the protocol safe to retry: ``acked_thought`` (the last thought the client
  delivered) and ``save_plan`` (a save in flight: the last turn it covers and its retain operation id,
  written before the retain is submitted so a retried save resubmits the same operation and the
  document never gets a turn twice). ``thought_count`` numbers the session's thoughts; how many
  moments were checked is read from ``outcomes``.

``pending_since`` and ``last_event_at`` are database times, so the watcher can wait for a session to
settle before checking it whichever server took the append and whichever worker runs the check.
``last_thought_number`` is the highest bank-wide thought number this session gave out: a thought is
named "#N" in the bank, and the next number is the bank's highest plus one.

Revision ID: f3a9c2d7e4b1
Revises: d4f8b2e6a1c9
Create Date: 2026-10-19
"""

from collections.abc import Sequence

from alembic import context, op

from hindsight_api.alembic._dialect import run_for_dialect

revision: str = "f3a9c2d7e4b1"
down_revision: str | Sequence[str] | None = "d4f8b2e6a1c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _pg_schema_prefix() -> str:
    """Schema-qualifier for raw SQL on PG (multi-tenant search_path)."""
    schema = context.config.get_main_option("target_schema")
    return f'"{schema}".' if schema else ""


def _pg_upgrade() -> None:
    schema = _pg_schema_prefix()
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {schema}sessions (
            bank_id          TEXT NOT NULL,
            session_id       TEXT NOT NULL,
            document_id      TEXT NOT NULL,
            settings         JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            metadata         JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            watch_state      JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            request_file     TEXT,
            seen_ids         JSONB NOT NULL DEFAULT '[]'::jsonb,
            outcomes         JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            message_count    INTEGER NOT NULL DEFAULT 0,
            last_seq         BIGINT NOT NULL DEFAULT 0,
            saved_seq        BIGINT NOT NULL DEFAULT 0,
            turns_since_save INTEGER NOT NULL DEFAULT 0,
            last_turn_end    TEXT,
            acked_thought       INTEGER NOT NULL DEFAULT 0,
            last_thought_number INTEGER NOT NULL DEFAULT 0,
            thought_count    INTEGER NOT NULL DEFAULT 0,
            verdicts         JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            checking_since   TIMESTAMPTZ,
            pending_since    TIMESTAMPTZ,
            last_event_at    TIMESTAMPTZ,
            save_plan        JSONB,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (bank_id, session_id),
            FOREIGN KEY (bank_id) REFERENCES {schema}banks(bank_id) ON DELETE CASCADE
        )
        """
    )
    # The session list is newest-first per bank.
    op.execute(f"CREATE INDEX IF NOT EXISTS idx_sessions_bank_updated ON {schema}sessions (bank_id, updated_at DESC)")


def _pg_downgrade() -> None:
    schema = _pg_schema_prefix()
    op.execute(f"DROP TABLE IF EXISTS {schema}sessions")


def _oracle_execute_ignoring_955(sql: str) -> None:
    """Run a CREATE statement and swallow ORA-00955 (object already exists)."""
    block = (
        "BEGIN "
        "EXECUTE IMMEDIATE :stmt; "
        "EXCEPTION WHEN OTHERS THEN "
        "IF SQLCODE = -955 THEN NULL; ELSE RAISE; END IF; "
        "END;"
    )
    op.get_bind().exec_driver_sql(block, {"stmt": sql.strip()})


def _oracle_upgrade() -> None:
    # Same shape as PG. JSON columns are CLOB IS JSON, as in the rest of the Oracle schema;
    # VARCHAR2(256) ids mirror bank_id/document_id elsewhere.
    _oracle_execute_ignoring_955(
        """
        CREATE TABLE sessions (
            bank_id          VARCHAR2(256) NOT NULL,
            session_id       VARCHAR2(256) NOT NULL,
            document_id      VARCHAR2(512) NOT NULL,
            settings         CLOB DEFAULT '{}' NOT NULL CONSTRAINT sessions_settings_json CHECK (settings IS JSON),
            metadata         CLOB DEFAULT '{}' NOT NULL CONSTRAINT sessions_metadata_json CHECK (metadata IS JSON),
            watch_state      CLOB DEFAULT '{}' NOT NULL CONSTRAINT sessions_watch_state_json CHECK (watch_state IS JSON),
            request_file     CLOB,
            seen_ids         CLOB DEFAULT '[]' NOT NULL CONSTRAINT sessions_seen_ids_json CHECK (seen_ids IS JSON),
            outcomes         CLOB DEFAULT '{}' NOT NULL CONSTRAINT sessions_outcomes_json CHECK (outcomes IS JSON),
            message_count    NUMBER(10) DEFAULT 0 NOT NULL,
            last_seq         NUMBER(19) DEFAULT 0 NOT NULL,
            saved_seq        NUMBER(19) DEFAULT 0 NOT NULL,
            turns_since_save NUMBER(10) DEFAULT 0 NOT NULL,
            last_turn_end    VARCHAR2(512),
            acked_thought       NUMBER(10) DEFAULT 0 NOT NULL,
            last_thought_number NUMBER(10) DEFAULT 0 NOT NULL,
            thought_count    NUMBER(10) DEFAULT 0 NOT NULL,
            verdicts         CLOB DEFAULT '{}' NOT NULL CONSTRAINT sessions_verdicts_json CHECK (verdicts IS JSON),
            checking_since   TIMESTAMP WITH TIME ZONE,
            pending_since    TIMESTAMP WITH TIME ZONE,
            last_event_at    TIMESTAMP WITH TIME ZONE,
            save_plan        CLOB CONSTRAINT sessions_save_plan_json CHECK (save_plan IS JSON),
            created_at       TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at       TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            CONSTRAINT pk_sessions PRIMARY KEY (bank_id, session_id),
            CONSTRAINT fk_sessions_bank FOREIGN KEY (bank_id) REFERENCES banks(bank_id) ON DELETE CASCADE
        )
        """
    )
    _oracle_execute_ignoring_955("CREATE INDEX idx_sessions_bank_updated ON sessions (bank_id, updated_at DESC)")


def _oracle_downgrade() -> None:
    op.execute("DROP TABLE sessions")


def upgrade() -> None:
    run_for_dialect(pg=_pg_upgrade, oracle=_oracle_upgrade)


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade, oracle=_oracle_downgrade)
