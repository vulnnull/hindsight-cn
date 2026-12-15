"""Retain's writers, and the paths that remove memories, take shared rows in a fixed order,
so they cannot deadlock against each other or against graph maintenance.

The database tests hold one row the way a concurrent writer does, let the code under test
block on it, then ask for a second row. If the code under test took that second row out of
order, Postgres reports a deadlock; in order, it is free.
"""

import asyncio
import uuid
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace

import pytest

from hindsight_api.engine.db.ops_postgresql import PostgreSQLOps
from hindsight_api.engine.memories.pg import documents, writes
from hindsight_api.engine.memories.pg import links as pg_links
from hindsight_api.engine.memories.pg import retain as pg_retain
from hindsight_api.engine.memories.pg.entity_resolver import _CooccurrencePair
from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.engine.schema import fq_store_table
from hindsight_api.models import RequestContext

# These tests build rows and take row locks with raw SQL on purpose: the race needs exact ids,
# storage order and a lock held mid-transaction, which no engine API can express.
pytestmark = pytest.mark.memory_backend_incompatible


def _ascending_ids(n: int) -> list[uuid.UUID]:
    return sorted(uuid.uuid4() for _ in range(n))


async def _race(pool, table: str, lock: str, first: uuid.UUID, second: uuid.UUID, writer) -> None:
    """Hold ``first``, run ``writer`` until it blocks on it, then take ``second``.

    Raises DeadlockDetectedError if ``writer`` took ``second`` before ``first``.
    """

    async def take(conn, row_id: uuid.UUID) -> None:
        await conn.execute(f"SELECT id FROM {table} WHERE id = $1 FOR {lock}", row_id)

    await _race_steps(pool, lambda c: take(c, first), writer, lambda c: take(c, second))


async def _race_steps(pool, hold: Callable, writer: Callable, then: Callable) -> None:
    """Run ``hold`` in a transaction, run ``writer`` until it blocks on it, then run ``then``.

    Raises DeadlockDetectedError if ``writer`` already holds something ``then`` needs.
    """
    async with pool.acquire() as holder:
        async with holder.transaction():
            await hold(holder)
            writing = asyncio.create_task(writer())
            holder_pid = await holder.fetchval("SELECT pg_backend_pid()")
            for _ in range(100):
                if writing.done():
                    await writing  # it failed, or never needed `first`: say which
                    raise AssertionError("the writer under test finished without waiting for the held row")
                # Inside a transaction pg_stat_activity is a snapshot taken on first read;
                # without clearing it a writer that connected later never shows up.
                await holder.execute("SELECT pg_stat_clear_snapshot()")
                if await holder.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE $1 = ANY(pg_blocking_pids(pid)))", holder_pid
                ):
                    break
                await asyncio.sleep(0.05)
            else:
                writing.cancel()
                raise AssertionError("the writer under test never blocked")
            await then(holder)
        await writing


async def _bank(memory: MemoryEngine, request_context: RequestContext, prefix: str):
    bank_id = f"{prefix}-{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id=bank_id, request_context=request_context)
    return bank_id, await memory._get_pool()


async def _insert_units(conn, bank_id: str, ids, document_id: str | None = None, chunk_id: str | None = None):
    """Insert ``ids`` in the order given, each older than the one before.

    Pass them high id first and every plan meets them high id first: storage order and the
    (bank_id, updated_at DESC) index alike.
    """
    for age, uid in enumerate(ids):
        await conn.execute(
            "INSERT INTO memory_units (id, bank_id, text, fact_type, event_date, document_id, chunk_id, updated_at) "
            "VALUES ($1, $2, 'f', 'experience', NOW(), $3, $4, NOW() - $5::interval)",
            uid,
            bank_id,
            document_id,
            chunk_id,
            timedelta(hours=age),
        )


@pytest.mark.asyncio
async def test_entity_stats_flush_does_not_deadlock_against_posting_release(
    memory: MemoryEngine, request_context: RequestContext
):
    """#7216: flushing pairs (a, d), (b, c) used to lock a, d, b, c."""
    bank_id, pool = await _bank(memory, request_context, "test-cooc-order")
    a, b, c, d = _ascending_ids(4)
    async with pool.acquire() as conn:
        for i, eid in enumerate((a, b, c, d)):
            await conn.execute(
                "INSERT INTO entities (id, bank_id, canonical_name, mention_count) VALUES ($1, $2, $3, 1)",
                eid,
                bank_id,
                f"e{i}",
            )
    resolver = memory.entity_resolver

    async def flush() -> None:
        resolver._pending_cooccurrences[resolver._task_key()] = [
            _CooccurrencePair(entity_id_1=str(a), entity_id_2=str(d), event_date=None),
            _CooccurrencePair(entity_id_1=str(b), entity_id_2=str(c), event_date=None),
        ]
        await resolver.flush_pending_stats()

    # release_entity_postings locks entities ascending, FOR UPDATE.
    await _race(pool, "entities", "UPDATE", c, d, flush)

    # entity_cooccurrences has no engine read API.
    async with pool.acquire() as conn:
        written = await conn.fetchval(
            "SELECT count(*) FROM entity_cooccurrences WHERE entity_id_1 = ANY($1::uuid[])", [a, b]
        )
    assert written == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["replace", "chunk_delete", "document_delete"])
async def test_deleting_a_documents_memories_does_not_deadlock_against_link_insert(
    memory: MemoryEngine, request_context: RequestContext, path: str
):
    """#7217: each delete used to lock the document's memories in scan order."""
    bank_id, pool = await _bank(memory, request_context, "test-delete-order")
    u1, u2 = _ascending_ids(2)
    doc = f"doc-{uuid.uuid4().hex[:8]}"
    chunk = f"{doc}_0"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO documents (id, bank_id, original_text, content_hash) VALUES ($1, $2, 'x', 'h')", doc, bank_id
        )
        await conn.execute(
            "INSERT INTO chunks (chunk_id, document_id, bank_id, chunk_index, chunk_text, content_hash) "
            "VALUES ($1, $2, $3, 0, 'x', 'h')",
            chunk,
            doc,
            bank_id,
        )
        await _insert_units(conn, bank_id, [u2, u1], document_id=doc, chunk_id=chunk)

    async def delete() -> None:
        async with pool.acquire() as conn, conn.transaction():
            if path == "replace":
                await writes.delete_document(conn=conn, fq_table=fq_store_table, bank_id=bank_id, document_id=doc)
            elif path == "chunk_delete":
                await pg_retain.delete_chunks(conn=conn, fq_table=fq_store_table, bank_id=bank_id, chunk_ids=[chunk])
            else:
                await documents.delete_document_rows(
                    conn=conn,
                    ops=PostgreSQLOps(),
                    fq_table=fq_store_table,
                    bank_id=bank_id,
                    document_id=doc,
                    unit_ids=[str(u1), str(u2)],
                )

    # A linker that locked u1 in one link statement and needs u2 in the next.
    await _race(pool, "memory_units", "KEY SHARE", u1, u2, delete)

    left = await memory.list_memory_units(bank_id, request_context=request_context)
    assert left["total"] == 0


@pytest.mark.asyncio
async def test_link_insert_split_into_chunks_does_not_deadlock_against_delete(
    memory: MemoryEngine, request_context: RequestContext
):
    """#7217: a link batch split into several statements used to lock each one's endpoints
    separately — links (u0, u2) then (u1, u3) took u0, u2, u1, u3."""
    bank_id, pool = await _bank(memory, request_context, "test-link-chunk-order")
    u0, u1, u2, u3 = _ascending_ids(4)
    async with pool.acquire() as conn:
        await _insert_units(conn, bank_id, [u0, u1, u2, u3])

    async def link() -> None:
        async with pool.acquire() as conn, conn.transaction():
            await PostgreSQLOps().bulk_insert_links(
                conn,
                fq_store_table("memory_links"),
                [(u0, u2, "semantic", 1.0, None), (u1, u3, "semantic", 1.0, None)],
                bank_id,
                pg_links._NIL_ENTITY_UUID,
                chunk_size=1,
            )

    # A delete locking the memories ascending, FOR UPDATE.
    await _race(pool, "memory_units", "UPDATE", u1, u2, link)


@pytest.mark.asyncio
async def test_retain_writes_all_its_links_in_one_insert(monkeypatch):
    """#7217: temporal, semantic and causal links go in one insert, so their endpoints are
    locked in one ascending pass rather than once per link type."""
    inserts: list[list[tuple]] = []

    async def fake_temporal(*_args, **_kwargs):
        return [("new-0", "old-b", "temporal", 1.0, None)]

    async def fake_insert(_conn, links, **_kwargs):
        inserts.append(list(links))

    monkeypatch.setattr(pg_links, "temporal_links_for_new_units", fake_temporal)
    monkeypatch.setattr(pg_links, "_bulk_insert_links", fake_insert)

    counts = await pg_links.create_retain_links(
        object(),
        "bank",
        ["new-0", "new-1"],
        embeddings=[[1.0, 0.0], [0.0, 1.0]],  # orthogonal: no within-batch semantic link
        semantic_threshold=0.5,
        pre_computed_ann_links=[("new-1", "old-a", "semantic", 0.9, None)],
        causal_relations_per_fact=[[SimpleNamespace(target_fact_index=1, relation_type="caused_by")], []],
    )

    assert len(inserts) == 1
    assert {link[2] for link in inserts[0]} == {"temporal", "semantic", "caused_by"}
    assert (counts.temporal, counts.semantic, counts.causal) == (1, 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["invalidate", "delete_one", "delete_many", "delete_document", "delete_type"])
async def test_removing_a_memory_does_not_deadlock_against_relink(
    memory: MemoryEngine, request_context: RequestContext, path: str, caplog: pytest.LogCaptureFixture
):
    """#7388: a memory's removal deleted its links before locking its row.

    The relinker locks the memories it links (FOR KEY SHARE), then inserts the link. If the
    removal has already deleted that same link, the insert waits for the removal, and the
    removal's final DELETE of the memory waits for the relinker's lock: a deadlock.
    """
    bank_id, pool = await _bank(memory, request_context, "test-remove-vs-relink")
    victim, gone = uuid.uuid4(), uuid.uuid4()
    doc = f"doc-{uuid.uuid4().hex[:8]}"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO documents (id, bank_id, original_text, content_hash) VALUES ($1, $2, 'x', 'h')", doc, bank_id
        )
        await _insert_units(conn, bank_id, [victim])
        await _insert_units(conn, bank_id, [gone], document_id=doc)
        await conn.execute(
            "INSERT INTO memory_links (from_unit_id, to_unit_id, link_type, weight, bank_id) "
            "VALUES ($1, $2, 'semantic', 0.9, $3)",
            victim,
            gone,
            bank_id,
        )

    async def remove() -> None:
        if path == "invalidate":
            await memory.update_memory_unit(bank_id, str(gone), state="invalidated", request_context=request_context)
        elif path == "delete_one":
            await memory.delete_memory_unit(str(gone), bank_id=bank_id, request_context=request_context)
        elif path == "delete_many":
            await memory.delete_memory_units([str(gone)], bank_id=bank_id, request_context=request_context)
        elif path == "delete_document":
            await memory.delete_document(doc, bank_id, request_context=request_context)
        else:
            await memory.delete_bank(
                bank_id, fact_type="experience", delete_bank_profile=False, request_context=request_context
            )

    async def hold_endpoints(conn) -> None:
        # The FK guard a relinking link insert takes on both ends first.
        await conn.execute(
            "SELECT id FROM memory_units WHERE id = ANY($1::uuid[]) ORDER BY id FOR KEY SHARE", [victim, gone]
        )

    async def relink(conn) -> None:
        await PostgreSQLOps().bulk_insert_links(
            conn,
            fq_store_table("memory_links"),
            [(victim, gone, "semantic", 0.9, None)],
            bank_id,
            pg_links._NIL_ENTITY_UUID,
        )

    await _race_steps(pool, hold_endpoints, remove, relink)

    # Document delete retries a deadlock as a whole transaction, which would hide it.
    assert "Deadlock detected" not in caplog.text
    units = (await memory.list_memory_units(bank_id, request_context=request_context))["items"]
    assert str(gone) not in {unit["id"] for unit in units}
