"""The bulk-invalidate seam's default, which an external memories store inherits (#6177).

A store that does not override ``invalidate_memories`` must still invalidate every id,
one :meth:`invalidate_memory` at a time, and report only the ids that were live.
"""

from types import SimpleNamespace

import pytest

from hindsight_api.engine.memories.base import MemoriesExtension


@pytest.mark.asyncio
async def test_default_falls_back_to_invalidate_memory():
    live = {"a", "c"}
    calls: list[tuple[str, str | None]] = []

    async def invalidate_memory(*, conn, fq_table, bank_id, unit_id, reason):
        calls.append((unit_id, reason))
        return unit_id in live

    store = SimpleNamespace(invalidate_memory=invalidate_memory)
    moved = await MemoriesExtension.invalidate_memories(
        store, conn=None, fq_table=None, bank_id="b", unit_ids=["a", "b", "c"], reason="dup"
    )

    assert moved == ["a", "c"]
    assert calls == [("a", "dup"), ("b", "dup"), ("c", "dup")]
