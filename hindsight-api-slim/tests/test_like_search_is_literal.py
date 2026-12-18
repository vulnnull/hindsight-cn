"""Search text and tag patterns are literal: "%" and "_" match themselves, not every row (#7601)."""

from datetime import datetime, timezone

import pytest


@pytest.mark.asyncio
async def test_search_inputs_do_not_act_as_like_wildcards(memory, request_context):
    bank_id = f"test_like_literal_{datetime.now(timezone.utc).timestamp()}"
    try:
        await memory.retain_batch_async(
            bank_id=bank_id,
            contents=[{"content": "Alice moved to Berlin and works at Acme.", "tags": ["team_alpha"]}],
            request_context=request_context,
        )
        units = await memory.list_memory_units(bank_id, request_context=request_context)
        assert units["items"], "the retain should leave memories to search"

        # Each probe matches the fact only if "%" or "_" act as wildcards.
        for q in ("Alice%Acme", "Alice_moved", "%"):
            found = await memory.list_memory_units(bank_id, search_query=q, request_context=request_context)
            assert found["items"] == [], q
            graph = await memory.get_graph_data(bank_id, q=q, request_context=request_context)
            assert graph["total_units"] == 0, q
        all_entities = await memory.list_entities(bank_id, request_context=request_context)
        assert all_entities["items"], "the retain should leave entities to search"
        entities = await memory.list_entities(bank_id, search="%", request_context=request_context)
        assert entities["items"] == []

        tags = await memory.list_tags(bank_id, pattern="team%", request_context=request_context)
        assert tags["items"] == []
        tags = await memory.list_tags(bank_id, pattern="team_alpha", request_context=request_context)
        assert [t["tag"] for t in tags["items"]] == ["team_alpha"]  # "_" still matches itself
        tags = await memory.list_tags(bank_id, pattern="team*", request_context=request_context)
        assert [t["tag"] for t in tags["items"]] == ["team_alpha"]  # "*" is still the wildcard

        banks = await memory.list_banks(search_query=bank_id, request_context=request_context)
        assert [b["bank_id"] for b in banks["banks"]] == [bank_id]
        for q in ("%", bank_id.replace("_", "%", 1)):
            banks = await memory.list_banks(search_query=q, request_context=request_context)
            assert banks["banks"] == [], q
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
async def test_http_memory_search_percent_is_literal(memory, api_client, request_context):
    """The same through the REST surface: GET .../memories/list?q=% finds nothing, not everything."""
    bank_id = f"test_like_literal_http_{datetime.now(timezone.utc).timestamp()}"
    try:
        await memory.retain_batch_async(
            bank_id=bank_id,
            contents=[{"content": "Alice moved to Berlin and works at Acme."}],
            request_context=request_context,
        )
        url = f"/v1/default/banks/{bank_id}/memories/list"
        assert (await api_client.get(url)).json()["items"]
        response = await api_client.get(url, params={"q": "%"})
        assert response.status_code == 200
        assert response.json()["items"] == []
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
