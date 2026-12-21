"""Where a session's turns live: one row per message, read by ``seq`` and searched by text.

``TurnStore`` is the seam another engine plugs into (an S3-native one is planned), like
``engine/memories/base.py`` for memories. ``PostgresTurnStore`` is the default: the
``session_turns`` table, laid out like the knowledge-bank passages (``kb_passages``): a few fixed
columns, the message body in ``data``, the searchable words in ``text`` and ``search_vector``
written for them on the configured text-search backend. The whole layout is in ``_row`` /
``_turn`` and ``_search_vector_sql`` below, so changing it stays one file.

Nothing is stored twice. A turn's content is in ``text`` when it is searchable, else in ``data``
(a tool output with ``index_tool_output`` off): a NULL ``text`` is in no index on any backend.
"""

from __future__ import annotations

import itertools
import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import TypeAdapter

from ..._text_search import session_turns_indexed_text, text_search_index_name
from ...config import get_config
from ...knowledge.store import idf_term_ctes
from ..db.ops_postgresql import pg_search_vector_expr
from ..db_utils import acquire_with_retry, as_connection
from ..schema import fq_table
from ..search.retrieval import tokenize_query
from ..sql import create_sql_dialect
from ..sql.postgresql import page_bm25_arm
from .models import SessionSearchHit, SessionSettings, SessionTurn, TurnCount

_TURN = TypeAdapter(SessionTurn)
# The role of a turn whose content was dropped once saved; only its message_id is left (see drop_up_to).
DROPPED_ROLE = "dropped"

# Words around a hit, as Hatchery's search_sessions shows them (~32 tokens).
_SNIPPET_WORDS = 32
_SNIPPET_CHARS = 240
# The most matches native search ranks, newest first (see PostgresTurnStore.search).
RANK_POOL = 2000

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def epoch_bucket_sql(conn: Any, column: str, seconds: int) -> str:
    """SQL for which bucket of ``seconds`` seconds since 1970 (UTC) a timestamp column falls in, as a
    number, on Postgres and Oracle 23ai alike (the Oracle rewriter knows no ``extract(epoch ...)``).
    A bucket's start is ``_EPOCH + bucket * seconds``.

    The size is written into the SQL, not bound: the same text then appears in SELECT, GROUP BY and
    ORDER BY, and Oracle takes two bind occurrences as two expressions (ORA-00979). ``int()`` keeps it
    a number. Oracle's seconds go through a fraction of a day, so they are rounded back to whole
    seconds first: a turn on a bucket's first second would otherwise fall one bucket early."""
    size = int(seconds)
    if getattr(conn, "backend_type", "postgresql") == "oracle":
        return f"FLOOR(ROUND((CAST(SYS_EXTRACT_UTC({column}) AS DATE) - DATE '1970-01-01') * 86400) / {size})"
    return f"floor(extract(epoch from {column}) / {size})"


@dataclass
class TurnSearch:
    query: str
    limit: int
    session_ids: list[str] | None = None
    start: datetime | None = None
    end: datetime | None = None
    role: Literal["user", "assistant"] | None = None


@dataclass
class TurnSearchResult:
    hits: list[SessionSearchHit]
    more: bool


class TurnStore(ABC):
    """A session's turns. Bank-scoped: every call names the bank."""

    @abstractmethod
    async def append(
        self, conn: Any, bank_id: str, session_id: str, turns: list[SessionTurn], *, index_tool_output: bool
    ) -> None:
        """Store new turns; their ``seq`` values are new in the session. ``conn`` is the caller's open
        transaction (the session row's lock), which a store in the same database joins so the turns and
        the session's ``last_seq`` commit together; a store elsewhere ignores it."""

    @abstractmethod
    async def stored_ids(self, conn: Any, bank_id: str, session_id: str, message_ids: list[str]) -> set[str]:
        """Which of these message ids the session already holds a turn for: a retried append resends
        its messages, and each is stored once. ``conn`` as in ``append``."""

    @abstractmethod
    async def message_id_at(self, conn: Any, bank_id: str, session_id: str, seq: int) -> str | None:
        """The message id of the turn at ``seq``, or None when it is gone (dropped once saved)."""

    @abstractmethod
    async def read(
        self, bank_id: str, session_id: str, *, from_seq: int, to_seq: int | None, limit: int
    ) -> list[SessionTurn]:
        """Turns with ``from_seq <= seq <= to_seq``, in ``seq`` order, at most ``limit``."""

    @abstractmethod
    async def search(self, bank_id: str, search: TurnSearch) -> TurnSearchResult:
        """Turns whose text matches, best (BM25) first."""

    async def turn_counts(
        self,
        bank_id: str,
        session_id: str | None,
        *,
        all_sessions: Callable[[], Awaitable[list[str]]],
        role: str | None,
        start: datetime | None,
        end: datetime | None,
        bucket_minutes: int,
    ) -> list[TurnCount]:
        """Turns of one session, or of the whole bank when ``session_id`` is None (only ``role``'s, when
        set) in ``[start, end)``, counted per ``bucket_minutes`` bucket, oldest first. ``all_sessions``
        lists the bank's sessions, for a store that can only read session by session.

        ponytail: the default reads every turn of every session, one session after another; a store that
        can count by role and time in one query (Postgres below) should override it."""
        size = timedelta(minutes=bucket_minutes)
        counts: dict[datetime, int] = {}
        for sid in [session_id] if session_id is not None else await all_sessions():
            from_seq = 1
            while page := await self.read(bank_id, sid, from_seq=from_seq, to_seq=None, limit=1000):
                for t in page:
                    if (
                        (role is None or t.role == role)
                        and (start is None or t.at >= start)
                        and (end is None or t.at < end)
                    ):
                        key = _EPOCH + size * ((t.at - _EPOCH) // size)
                        counts[key] = counts.get(key, 0) + 1
                from_seq = page[-1].seq + 1
        return [TurnCount(at=k, count=n) for k, n in sorted(counts.items())]

    @abstractmethod
    async def drop_up_to(self, bank_id: str, session_id: str, seq: int, *, ids_kept: int) -> None:
        """Remove the turns up to ``seq``. The last ``ids_kept`` of them stay as bare rows holding only
        their ``message_id`` (role ``DROPPED_ROLE``, no content, never read or found), so a resent
        message is still known by its id: a client resends its last unacknowledged batch."""

    async def expire(self, bank_id: str, before: datetime, sessions: dict[str, int]) -> None:
        """Retention: in each session, remove the turns with ``seq`` up to its value and ``at`` before
        ``before`` that are stored by now, the ones kept by id only included: what the maintenance
        sweep deletes from ``session_turns`` for a bank whose turns are in Postgres.

        The sweep asks it only of a memories store's own turn store (``store_turn_store``): Postgres's
        turns are deleted by the sweep's SQL, which finds them by ``created_at`` across every schema
        without a list of sessions. So the default does nothing."""
        return None

    @abstractmethod
    async def delete_session(self, conn: Any, bank_id: str, session_id: str) -> None:
        """Delete the session's turns inside the caller's transaction (``conn``), as ``append`` joins it."""

    @abstractmethod
    async def bank_deleted(self, bank_id: str) -> None:
        """The bank is gone: drop all its turns."""


def _search_vector_sql(text_sql: str) -> str | None:
    """What a turn's ``search_vector`` is written as on the configured backend, or None where nothing is
    written (pg_textsearch and pgroonga index ``text`` itself; pg_search's column is generated). The
    same 'simple' words as the knowledge passages (knowledge/store.py), over the capped text
    (``session_turns_indexed_text``: a long turn's first and last 4 KB), which ``text_sql`` binds:
    it is cut in Python, never in SQL.

    Stored, not an expression index: ranking then reads the vector instead of recomputing it for every
    match, which measured 45x slower at 1M turns."""
    config = get_config()
    if config.text_search_extension == "native":
        return f"to_tsvector('simple', {text_sql})"
    return pg_search_vector_expr(
        config, text_col=f"({text_sql})", context_col=None, signals_col=None, native_inline=False
    )


@dataclass
class StoredTurn:
    """A turn as every turn store keeps it: the searchable content in ``text`` (``None`` when it is not
    to be searched), the rest of the turn as JSON in ``data``. Shared so that a store outside this
    database lays a turn out the same way and reads it back through :func:`turn_from_stored`."""

    text: str | None
    data: str


def stored_turn(turn: SessionTurn, index_tool_output: bool) -> StoredTurn:
    """A turn as stored: its content in ``text`` when searchable, else in ``data``."""
    data = turn.model_dump(mode="json", exclude={"seq", "at", "role", "content"}, exclude_defaults=True)
    data["id"] = turn.id
    if turn.role == "tool" and not index_tool_output:
        data["content"] = turn.content
        return StoredTurn(text=None, data=json.dumps(data))
    return StoredTurn(text=turn.content, data=json.dumps(data))


def turn_from_stored(seq: int, role: str, at: datetime, text: str | None, data: dict[str, Any] | None) -> SessionTurn:
    """The turn :func:`stored_turn` stored, from its parts (``data`` decoded)."""
    data = dict(data or {})
    content = text if text is not None else data.pop("content", "")
    data.pop("content", None)
    return _TURN.validate_python({**data, "seq": int(seq), "role": role, "at": at, "content": content})


def _from_row(conn: Any, r: Any) -> SessionTurn:
    return turn_from_stored(r["seq"], r["role"], r["created_at"], r["text"], conn.parse_json(r["data"]))


def turn_snippet(text: str, query: str) -> str:
    """The words around the query's first match in ``text``, about as many as the native search's
    ``ts_headline`` shows, for a store whose search returns the turn rather than a headline."""
    words = text.split()
    tokens = [t.lower() for t in tokenize_query(query)]
    at = next((i for i, w in enumerate(words) if any(t in w.lower() for t in tokens)), 0)
    start = max(0, at - _SNIPPET_WORDS // 2)
    return " ".join(words[start : start + _SNIPPET_WORDS])


class PostgresTurnStore(TurnStore):
    def __init__(self, backend_getter: Any) -> None:
        self._backend = backend_getter

    async def append(
        self, conn: Any, bank_id: str, session_id: str, turns: list[SessionTurn], *, index_tool_output: bool
    ) -> None:
        if not turns:
            return
        columns = "bank_id, session_id, seq, role, created_at, text, data, message_id"
        values = "$1, $2, $3, $4, $5, $6, $7::jsonb, $8"
        # Oracle has no search_vector: its Oracle Text index reads ``text`` itself.
        vector = None if conn.backend_type == "oracle" else _search_vector_sql("$9::text")
        if vector:
            columns += ", search_vector"
            values += f", {vector}"
        rows = []
        for t in turns:
            row = stored_turn(t, index_tool_output)
            args = (bank_id, session_id, t.seq, t.role, t.at, row.text, row.data, t.id)
            rows.append((*args, session_turns_indexed_text(row.text)) if vector else args)
        await conn.executemany(f"INSERT INTO {fq_table('session_turns')} ({columns}) VALUES ({values})", rows)

    async def message_id_at(self, conn: Any, bank_id: str, session_id: str, seq: int) -> str | None:
        return await conn.fetchval(
            f"SELECT message_id FROM {fq_table('session_turns')} WHERE bank_id = $1 AND session_id = $2 AND seq = $3",
            bank_id,
            session_id,
            seq,
        )

    async def stored_ids(self, conn: Any, bank_id: str, session_id: str, message_ids: list[str]) -> set[str]:
        if not message_ids:
            return set()
        rows = await conn.fetch(
            f"SELECT message_id FROM {fq_table('session_turns')} "
            "WHERE bank_id = $1 AND session_id = $2 AND message_id = ANY($3::text[])",
            bank_id,
            session_id,
            message_ids,
        )
        return {r["message_id"] for r in rows}

    async def read(
        self, bank_id: str, session_id: str, *, from_seq: int, to_seq: int | None, limit: int
    ) -> list[SessionTurn]:
        backend = await self._backend()
        args: list[Any] = [bank_id, session_id, from_seq]
        upper = ""
        if to_seq is not None:
            args.append(to_seq)
            upper = f" AND seq <= ${len(args)}"
        args.append(limit)
        async with acquire_with_retry(backend) as conn:
            rows = await conn.fetch(
                f"""
                SELECT seq, role, created_at, text, data FROM {fq_table("session_turns")}
                WHERE bank_id = $1 AND session_id = $2 AND seq >= $3{upper} AND role <> '{DROPPED_ROLE}'
                ORDER BY seq LIMIT ${len(args)}
                """,
                *args,
            )
            return [_from_row(conn, r) for r in rows]

    async def turn_counts(
        self,
        bank_id: str,
        session_id: str | None,
        *,
        all_sessions: Callable[[], Awaitable[list[str]]],
        role: str | None,
        start: datetime | None,
        end: datetime | None,
        bucket_minutes: int,
    ) -> list[TurnCount]:
        # Counted in SQL: the work and the rows returned follow the buckets, not the bank's turns.
        args: list[Any] = [bank_id]
        where = f" AND role <> '{DROPPED_ROLE}'"
        for column, op, value in (("session_id", "=", session_id), ("role", "=", role)):
            if value is not None:
                args.append(value)
                where += f" AND {column} {op} ${len(args)}"
        for op, value in ((">=", start), ("<", end)):
            if value is not None:
                args.append(value)
                where += f" AND created_at {op} ${len(args)}"
        backend = await self._backend()
        async with acquire_with_retry(backend) as conn:
            bucket = epoch_bucket_sql(conn, "created_at", bucket_minutes * 60)
            rows = await conn.fetch(
                f"""
                SELECT {bucket} AS bucket, COUNT(*) AS n FROM {fq_table("session_turns")}
                WHERE bank_id = $1{where} GROUP BY {bucket} ORDER BY {bucket}
                """,
                *args,
            )
        size = timedelta(minutes=bucket_minutes)
        return [TurnCount(at=_EPOCH + size * int(r["bucket"]), count=int(r["n"])) for r in rows]

    async def search(self, bank_id: str, search: TurnSearch) -> TurnSearchResult:
        tokens = tokenize_query(search.query)
        if not tokens:
            return TurnSearchResult(hits=[], more=False)
        config = get_config()
        backend = await self._backend()
        async with acquire_with_retry(backend) as conn:
            backend_type = conn.backend_type
            dialect = create_sql_dialect(backend_type)
            args: list[Any] = [bank_id]
            ctes: list[str] = []
            if backend_type != "oracle" and config.text_search_extension == "native":
                # Native ranks by BM25's IDF, as the knowledge passages do (knowledge/store.py,
                # idf_term_ctes): each matching word counts by its rarity in the bank, and a word much
                # commoner than the query's rarest is left out. ts_rank_cd alone has no IDF: on a live
                # bank (312k turns) "sankey labels" ranked turns holding only "labels" first, and the
                # ones about sankey never surfaced. ts_rank_cd only breaks ties. N is the bank's turns
                # by the sessions' last seq: a count of the turns themselves grows with the bank.
                args.append(search.query)
                ctes = idf_term_ctes(
                    table=fq_table("session_turns"),
                    bank_param="$1",
                    query_param=f"${len(args)}",
                    n_sql=f"SELECT coalesce(sum(last_seq), 0)::float8 FROM {fq_table('sessions')} WHERE bank_id = $1",
                )
                order_by = (
                    "(SELECT coalesce(sum(w.idf), 0) FROM terms w "
                    "WHERE t.search_vector @@ to_tsquery('simple', quote_literal(w.w))) DESC, "
                    "ts_rank_cd(t.search_vector, (SELECT q FROM tq)) DESC, t.created_at DESC, t.session_id, t.seq DESC"
                )
                # No word rare enough leaves tq.q NULL, and `@@ NULL` matches nothing.
                match_filter = "AND t.search_vector @@ (SELECT q FROM tq)"
            else:
                args.append(
                    dialect.prepare_bm25_text(
                        tokens,
                        search.query,
                        text_search_extension=config.text_search_extension,
                        max_query_terms=config.bm25_max_query_terms,
                    )
                )
                bm25 = page_bm25_arm(
                    config.text_search_extension,
                    table_alias="t",
                    text_param=f"${len(args)}",
                    pg_search_function_schema=config.text_search_extension_pg_search_function_schema,
                    pg_search_tokenizer=config.text_search_extension_pg_search_tokenizer,
                    max_query_terms=config.bm25_max_query_terms,
                    pgroonga_max_query_matches=config.text_search_extension_pgroonga_max_query_matches,
                    backend_type=backend_type,
                    table="session_turns",
                    index_name=fq_table(text_search_index_name("session_turns")),
                )
                order_by, match_filter = bm25.order_by, bm25.match_filter
            where = ""
            if search.session_ids:
                args.append(search.session_ids)
                where += f" AND t.session_id = ANY(${len(args)}::text[])"
            if search.start is not None:
                args.append(search.start)
                where += f" AND t.created_at >= ${len(args)}"
            if search.end is not None:
                args.append(search.end)
                where += f" AND t.created_at < ${len(args)}"
            if search.role is not None:
                args.append(search.role)
                where += f" AND t.role = ${len(args)}"
            # Oracle cuts its snippet here (CLOB, by character); Postgres reads the page's text whole and
            # cuts it below, in Python, around the query's words.
            snippet = f"DBMS_LOB.SUBSTR(t.text, {_SNIPPET_CHARS}, 1)" if backend_type == "oracle" else "t.text"
            args.append(search.limit + 1)
            # Two steps: the page's keys, best first, then the snippet for those rows only. ts_headline
            # in the ranking query ran on every match before the LIMIT. The score is the rank, not the
            # raw one: each backend's BM25 has its own scale (an IDF sum, a negated distance,
            # paradedb.score), as in the page search.
            source = f"{fq_table('session_turns')} t WHERE t.bank_id = $1{where} {match_filter}"
            if ctes:
                # Native: rank only the newest RANK_POOL matches. Ranking reads each match's stored
                # tsvector from TOAST: a common word matched ~190k of a bank's 850k turns, and ranking
                # them all took 15-19 s; ranking a pool of 2,000 took 29 ms warm, 280 ms cold. The pool
                # reads only heap columns (no search_vector), newest first: GIN hands matches back in
                # storage order, oldest first, and a cut there would miss the recent turns. Filters
                # stay fast as they drop rows before ranking. The other backends rank in their own
                # BM25 index, with the LIMIT, and need no pool.
                ctes.append(
                    f"""pool AS (
                        SELECT t.session_id, t.seq FROM {source}
                        ORDER BY t.created_at DESC LIMIT {RANK_POOL})"""
                )
                source = (
                    f"pool p JOIN {fq_table('session_turns')} t "
                    "ON t.bank_id = $1 AND t.session_id = p.session_id AND t.seq = p.seq"
                )
            ctes.append(
                f"""page AS (
                    SELECT t.session_id, t.seq, ROW_NUMBER() OVER (ORDER BY {order_by}) AS rnk
                    FROM {source}
                    ORDER BY {order_by}
                    LIMIT ${len(args)})"""
            )
            rows = await conn.fetch(
                f"""
                WITH {", ".join(ctes)}
                SELECT t.session_id, t.seq, t.role, t.created_at, {snippet} AS snippet, 1.0 / (60 + p.rnk) AS score
                FROM page p
                JOIN {fq_table("session_turns")} t ON t.bank_id = $1 AND t.session_id = p.session_id AND t.seq = p.seq
                ORDER BY p.rnk
                """,
                *args,
            )
            snippets = [r["snippet"] or "" for r in rows]
            if backend_type != "oracle" and snippets:
                # Whatever the backend matched with, the snippet is cut around the query's plain words, from
                # the indexed (capped) text: the words a hit can come from, and cutting from the whole
                # text cost +170 ms p50 on long tool outputs. The text is capped in Python and bound: cut
                # in SQL, a SQL_ASCII database split a multibyte character and failed the search (#5986).
                heads = await conn.fetch(
                    "SELECT ts_headline('simple', u.x, to_tsquery('simple', $1), "
                    f'\'MaxWords={_SNIPPET_WORDS}, MinWords={_SNIPPET_WORDS // 2}, StartSel="", StopSel=""\') AS h '
                    "FROM unnest($2::text[]) WITH ORDINALITY AS u(x, i) ORDER BY u.i",
                    " | ".join(tokens),
                    [session_turns_indexed_text(s) for s in snippets],
                )
                snippets = [h["h"] or "" for h in heads]
        hits = [
            SessionSearchHit(
                session_id=r["session_id"],
                seq=int(r["seq"]),
                role=r["role"],
                at=r["created_at"],
                snippet=snippet.strip(),
                score=round(float(r["score"]), 6),
            )
            for r, snippet in zip(rows, snippets)
        ]
        return TurnSearchResult(hits=hits[: search.limit], more=len(hits) > search.limit)

    async def drop_up_to(self, bank_id: str, session_id: str, seq: int, *, ids_kept: int) -> None:
        backend = await self._backend()
        async with acquire_with_retry(backend) as conn, conn.transaction():
            await conn.execute(
                f"DELETE FROM {fq_table('session_turns')} WHERE bank_id = $1 AND session_id = $2 AND seq <= $3",
                bank_id,
                session_id,
                seq - ids_kept,
            )
            # A pg_search column is generated from ``text``; Oracle has none (see append).
            vector = conn.backend_type != "oracle" and _search_vector_sql("text") is not None
            await conn.execute(
                f"UPDATE {fq_table('session_turns')} SET role = '{DROPPED_ROLE}', text = NULL, data = '{{}}'"
                + (", search_vector = NULL" if vector else "")
                + f" WHERE bank_id = $1 AND session_id = $2 AND seq <= $3 AND role <> '{DROPPED_ROLE}'",
                bank_id,
                session_id,
                seq,
            )

    async def delete_session(self, conn: Any, bank_id: str, session_id: str) -> None:
        await conn.execute(
            f"DELETE FROM {fq_table('session_turns')} WHERE bank_id = $1 AND session_id = $2", bank_id, session_id
        )

    async def bank_deleted(self, bank_id: str) -> None:
        # Nothing to do: session_turns references banks ON DELETE CASCADE.
        return None


async def index_restored_turns(conn_or_backend: Any, bank_id: str) -> None:
    """Write ``search_vector`` for turns a bank import inserted straight into ``session_turns``: an
    archive carries none (it is the source backend's), and the target writes its own."""
    vector = _search_vector_sql("$4::text")
    if not vector:
        return
    async with as_connection(conn_or_backend) as conn:
        if conn.backend_type == "oracle":
            return
        # The indexed part is cut in Python (session_turns_indexed_text), so each row is written with
        # its own bind. ponytail: one pass over the import's turns, held in memory; batch by seq if
        # imports grow past a few hundred thousand turns.
        rows = await conn.fetch(
            f"SELECT session_id, seq, text FROM {fq_table('session_turns')} "
            "WHERE bank_id = $1 AND text IS NOT NULL AND search_vector IS NULL",
            bank_id,
        )
        await conn.executemany(
            f"UPDATE {fq_table('session_turns')} SET search_vector = {vector} "
            "WHERE bank_id = $1 AND session_id = $2 AND seq = $3",
            [(bank_id, r["session_id"], r["seq"], session_turns_indexed_text(r["text"])) for r in rows],
        )


def store_turn_store(bank_id: str) -> TurnStore | None:
    """The bank's memories store's own turn store, or None when its turns stay in Postgres.

    Read off the store rather than called through the interface: a duck-typed memories store that
    does not subclass ``MemoriesExtension`` has no ``session_turn_store``, and keeps its turns in
    Postgres as before."""
    from ..memories import get_memories

    method = getattr(get_memories(), "session_turn_store", None)
    return method(bank_id) if method is not None else None


class RoutedTurnStore(TurnStore):
    """Each bank's turns where its memories store keeps them: the store's own turn store when it
    has one (``MemoriesExtension.session_turn_store``), else Postgres. Asked per call, as every
    bank-scoped store question is, so a router whose banks live in different backends answers per
    bank."""

    def __init__(self, postgres: TurnStore) -> None:
        self._pg = postgres

    def _for(self, bank_id: str) -> TurnStore:
        return store_turn_store(bank_id) or self._pg

    async def append(
        self, conn: Any, bank_id: str, session_id: str, turns: list[SessionTurn], *, index_tool_output: bool
    ) -> None:
        await self._for(bank_id).append(conn, bank_id, session_id, turns, index_tool_output=index_tool_output)

    async def read(
        self, bank_id: str, session_id: str, *, from_seq: int, to_seq: int | None, limit: int
    ) -> list[SessionTurn]:
        return await self._for(bank_id).read(bank_id, session_id, from_seq=from_seq, to_seq=to_seq, limit=limit)

    async def search(self, bank_id: str, search: TurnSearch) -> TurnSearchResult:
        return await self._for(bank_id).search(bank_id, search)

    async def turn_counts(
        self,
        bank_id: str,
        session_id: str | None,
        *,
        all_sessions: Callable[[], Awaitable[list[str]]],
        role: str | None,
        start: datetime | None,
        end: datetime | None,
        bucket_minutes: int,
    ) -> list[TurnCount]:
        return await self._for(bank_id).turn_counts(
            bank_id,
            session_id,
            all_sessions=all_sessions,
            role=role,
            start=start,
            end=end,
            bucket_minutes=bucket_minutes,
        )

    async def stored_ids(self, conn: Any, bank_id: str, session_id: str, message_ids: list[str]) -> set[str]:
        return await self._for(bank_id).stored_ids(conn, bank_id, session_id, message_ids)

    async def message_id_at(self, conn: Any, bank_id: str, session_id: str, seq: int) -> str | None:
        return await self._for(bank_id).message_id_at(conn, bank_id, session_id, seq)

    async def drop_up_to(self, bank_id: str, session_id: str, seq: int, *, ids_kept: int) -> None:
        await self._for(bank_id).drop_up_to(bank_id, session_id, seq, ids_kept=ids_kept)

    async def delete_session(self, conn: Any, bank_id: str, session_id: str) -> None:
        await self._for(bank_id).delete_session(conn, bank_id, session_id)

    async def bank_deleted(self, bank_id: str) -> None:
        await self._for(bank_id).bank_deleted(bank_id)


#: Turns per read when a bank's turns are exported through its turn store.
_EXPORT_PAGE = 1000
#: Turns per append when an import writes them back through it.
_RESTORE_BATCH = 500


def _json(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


async def iter_store_turn_rows(store: TurnStore, conn_or_backend: Any, bank_id: str) -> AsyncIterator[list[dict]]:
    """A bank's turns as the export writes them (the ``session_turns`` table's rows), for a bank whose
    turns live in ``store`` rather than in that table: every session's turns read through the store,
    in (session, seq) order. Whether a tool output was searchable comes from its session's settings,
    which is where the store was told. The turns a save kept by id only are not read back, so an
    import does not recognise a resend of one of them."""
    async with as_connection(conn_or_backend) as conn:
        sessions = await conn.fetch(
            f"SELECT session_id, settings FROM {fq_table('sessions')} WHERE bank_id = $1 ORDER BY session_id",
            bank_id,
        )
    for s in sessions:
        index_tool_output = SessionSettings.model_validate(_json(s["settings"]) or {}).index_tool_output
        from_seq = 1
        while True:
            turns = await store.read(bank_id, s["session_id"], from_seq=from_seq, to_seq=None, limit=_EXPORT_PAGE)
            if turns:
                rows = []
                for t in turns:
                    stored = stored_turn(t, index_tool_output)
                    rows.append(
                        {
                            "bank_id": bank_id,
                            "session_id": s["session_id"],
                            "seq": t.seq,
                            "role": t.role,
                            "created_at": t.at,
                            "text": stored.text,
                            "data": stored.data,
                            "message_id": t.id,
                        }
                    )
                yield rows
            if len(turns) < _EXPORT_PAGE:
                break
            from_seq = turns[-1].seq + 1


async def restore_store_turns(store: TurnStore, bank_id: str, rows: Iterable[dict]) -> None:
    """Write exported ``session_turns`` rows back through ``store``: what an import does for a bank
    whose turns live there. A row with no ``text`` was a tool output kept unsearchable, and is
    appended that way again; a row a save kept by id only has nothing left to restore."""
    rows = (r for r in rows if r["role"] != DROPPED_ROLE)
    for session_id, of_session in itertools.groupby(rows, key=lambda r: r["session_id"]):
        for searchable, group in itertools.groupby(of_session, key=lambda r: r["text"] is not None):
            batch = [turn_from_stored(r["seq"], r["role"], r["created_at"], r["text"], _json(r["data"])) for r in group]
            for start in range(0, len(batch), _RESTORE_BATCH):
                await store.append(
                    None, bank_id, session_id, batch[start : start + _RESTORE_BATCH], index_tool_output=searchable
                )
