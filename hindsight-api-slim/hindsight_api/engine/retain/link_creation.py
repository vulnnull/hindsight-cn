"""
Link creation for retain pipeline.

Handles creation of temporal, semantic, and causal links between facts.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .types import ProcessedFact

if TYPE_CHECKING:
    from ..memories.base import RetainLinkCounts

logger = logging.getLogger(__name__)


async def create_links_batch(
    conn,
    bank_id: str,
    unit_ids: list[str],
    facts: list[ProcessedFact],
    *,
    semantic_threshold: float | None,
    pre_computed_ann_links: list[tuple] | None = None,
    ops=None,
) -> RetainLinkCounts:
    """
    Link the new facts: temporal (close in time), semantic (similar embeddings; skipped when
    deferred to the final ANN pass) and causal (the ``caused_by`` relations they name).

    Written together, in one insert, by the store. When pre_computed_ann_links are provided
    (from Phase 1), they are used instead of running ANN queries inside the transaction.

    Args:
        conn: Database connection
        bank_id: Bank identifier
        unit_ids: Unit IDs, same length as facts
        facts: The facts the units were stored from (their embeddings and causal relations)
        semantic_threshold: Minimum cosine similarity for semantic links; None leaves them
            to the final ANN pass
        pre_computed_ann_links: Pre-computed ANN results from Phase 1
    """
    # Imported here: the memories package imports the extensions, which import the engine.
    from ..memories import get_memories
    from ..memories.base import RetainLinkCounts

    if not unit_ids:
        return RetainLinkCounts()

    if len(unit_ids) != len(facts):
        raise ValueError(f"Mismatch between unit_ids ({len(unit_ids)}) and facts ({len(facts)})")

    return await get_memories().create_retain_links(
        conn=conn,
        ops=ops,
        bank_id=bank_id,
        unit_ids=unit_ids,
        embeddings=[fact.embedding for fact in facts],
        semantic_threshold=semantic_threshold,
        pre_computed_ann_links=pre_computed_ann_links,
        causal_relations_per_fact=[fact.causal_relations or [] for fact in facts],
    )
