"""Regression for ``987888d4c7fa`` on a schema that ran ``k7b1c2d3e4f5`` before it made the staged tables.

``kb_staged_passages`` and ``kb_staged_passage_vectors`` were added to ``k7b1c2d3e4f5`` after it had
shipped, so a database upgraded past it in between has the other knowledge-bank tables but not these.
``987888d4c7fa`` adds ``view_of`` to ``kb_staged_passages`` and must not fail there: it creates them.

Uses a database of its own (the ``fresh_db_url`` fixture) so it controls exactly which migrations have
run and never stamps the shared test database.
"""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, create_engine, text

pytestmark = pytest.mark.xdist_group("migration-kb-view-of-staged-pg0")

_SCRIPT_LOCATION = str(Path(__file__).parent.parent / "hindsight_api" / "alembic")
_REVISION = "987888d4c7fa"
_PRE_REVISION = "d8f3b1a6c2e9"


def _config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", _SCRIPT_LOCATION)
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.set_main_option("prepend_sys_path", ".")
    cfg.set_main_option("path_separator", "os")
    return cfg


def _view_of_columns(conn: Connection) -> set[str]:
    return set(
        conn.execute(
            text(
                "SELECT table_name FROM information_schema.columns "
                "WHERE column_name = 'view_of' AND table_schema = current_schema()"
            )
        ).scalars()
    )


def test_view_of_migration_creates_staged_tables_missing_from_an_early_schema(fresh_db_url):
    cfg = _config(fresh_db_url)
    command.upgrade(cfg, _PRE_REVISION)
    engine = create_engine(fresh_db_url)
    try:
        # The shape of a schema that ran k7b1c2d3e4f5 before the staged tables were part of it.
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE kb_staged_passage_vectors"))
            conn.execute(text("DROP TABLE kb_staged_passages"))
        command.upgrade(cfg, _REVISION)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT to_regclass('kb_staged_passage_vectors')")).scalar() is not None
            assert _view_of_columns(conn) == {"kb_passages", "kb_staged_passages"}
    finally:
        engine.dispose()


def test_view_of_migration_adds_view_of_on_a_normal_upgrade(fresh_db_url):
    cfg = _config(fresh_db_url)
    command.upgrade(cfg, _PRE_REVISION)
    engine = create_engine(fresh_db_url)
    try:
        command.upgrade(cfg, _REVISION)
        with engine.connect() as conn:
            assert _view_of_columns(conn) == {"kb_passages", "kb_staged_passages"}
    finally:
        engine.dispose()
