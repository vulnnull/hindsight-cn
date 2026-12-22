"""Any label key the config accepts also works at retain (#7779).

Retain turns the bank's label groups into the schema the model fills in. Some
keys, such as `_mood`, `model_config` or `model_dump`, are names the schema
builder refused, but the config update accepted them, so every later retain of
the bank failed. Two steps meet here: saving the config, then retaining under
it. A key that saves must come back as the label the model filled in.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

KEYS = ["_mood", "model_config", "model_dump"]


async def test_a_label_key_the_schema_builder_refused_still_tags_its_facts(client, llm, bank_id, settled):
    groups = [{"key": key, "type": "value", "tag": True, "values": [{"value": "good"}]} for key in KEYS]
    await client.banks.update_bank_config(bank_id, {"updates": {"entity_labels": groups}})
    llm.on_step("extract_facts").returns(extracted(fact("Bob is happy", labels=dict.fromkeys(KEYS, "good"))))
    llm.on_step("consolidate").returns(consolidation())

    await client.aretain_batch(bank_id=bank_id, items=[{"content": "Bob is happy.", "document_id": "bob"}])
    await settled(bank_id)

    memories = await client.memory.list_memories(bank_id, document_id="bob", limit=100)
    facts = [m for m in memories.items if m.fact_type != "observation"]
    assert [sorted(m.tags) for m in facts] == [sorted(f"{key}:good" for key in KEYS)]
