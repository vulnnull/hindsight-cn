"""Mental models are searchable the way pages are (#7299).

A page is a mental model with a place in the tree, so page search only sees the
models that back a page. A standalone mental model, made through the mental
models API, is indexed just the same but was findable only by listing every
model and searching locally. Mental-model search runs the same hybrid search
over all of them: the standalone ones and the ones behind pages, keyed by the
mental model's own id. An agent gets the same search as an MCP tool.
"""

from __future__ import annotations

import httpx
import pytest

from hindsight_system_tests import mcp_session, reflect_loop

pytestmark = pytest.mark.asyncio


async def test_a_standalone_mental_model_is_found_by_search(client, llm, bank_id, settled):
    reflect_loop(llm, answer="Alice lives in Berlin.")
    page = await client.pages.create_page(
        bank_id, {"name": "Where Alice lives", "source_query": "Where does Alice live?"}
    )
    await settled(bank_id)
    llm.reset()
    reflect_loop(llm, answer="Refunds go out within 14 days.")
    created = await client.mental_models.create_mental_model(
        bank_id, {"name": "Refund policy", "source_query": "How are refunds handled?"}
    )
    await settled(bank_id)
    model_id = created.mental_model_id

    found = await client.mental_models.search_mental_models(bank_id, q="refund policy")
    assert found.results[0].id == model_id
    assert found.results[0].name == "Refund policy"
    assert found.results[0].source_query == "How are refunds handled?"

    # Pages are mental models too, so they come back here under their model's id.
    found = await client.mental_models.search_mental_models(bank_id, q="Where Alice lives")
    assert found.results[0].id == page.mental_model_id

    # Page search is unchanged: the standalone model is not a page.
    pages = await client.pages.search_pages(bank_id, q="refund policy")
    assert model_id not in {result.mental_model_id for result in pages.results}


async def test_an_agent_searches_mental_models_over_mcp(client, llm, hindsight_server, bank_id, settled):
    """The MCP tool is the HTTP search: same hits, same order, same scores."""
    reflect_loop(llm, answer="Refunds go out within 14 days.")
    created = await client.mental_models.create_mental_model(
        bank_id, {"name": "Refund policy", "source_query": "How are refunds handled?"}
    )
    await settled(bank_id)

    async with httpx.AsyncClient(base_url=hindsight_server.url, timeout=60) as http:
        agent = await mcp_session(http, f"/mcp/{bank_id}/")
        assert "search_mental_models" in await agent.tools()
        found = await agent.call("search_mental_models", {"query": "refund policy"})

    assert found["results"][0]["id"] == created.mental_model_id
    over_http = await client.mental_models.search_mental_models(bank_id, q="refund policy")
    assert [(r["id"], r["scores"]["final"]) for r in found["results"]] == [
        (r.id, r.scores.final) for r in over_http.results
    ]
