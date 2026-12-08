"""An agent reaches a knowledge bank over MCP: it finds what was ingested over HTTP, and what it
ingests is found over HTTP.

A knowledge bank has its own MCP endpoint, /mcp/kb/{bank_id}/, beside the memory banks'
/mcp/{bank_id}/. The story is the seam: that endpoint must hand an agent the knowledge-bank tools
and nothing else, and the two transports must read and write the same documents.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest

from hindsight_system_tests import KnowledgeBanks, mcp_session

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def knowledge_bank(client) -> AsyncIterator[str]:
    kb = KnowledgeBanks(client)
    bank_id = f"systest-kb-mcp-{uuid.uuid4().hex[:12]}"
    r = await kb.create(bank_id)
    assert r.status == 200, r.body
    yield bank_id
    await kb.delete(bank_id)


async def test_an_agent_on_the_banks_endpoint_gets_only_knowledge_tools(hindsight_server, knowledge_bank):
    async with httpx.AsyncClient(base_url=hindsight_server.url, timeout=60) as http:
        tools = await (await mcp_session(http, f"/mcp/kb/{knowledge_bank}/")).tools()

    assert "search_knowledge_bank" in tools and "ingest_knowledge_text" in tools
    assert "recall" not in tools and "retain" not in tools


async def test_a_memory_banks_endpoint_has_no_knowledge_tools(hindsight_server, bank_id):
    async with httpx.AsyncClient(base_url=hindsight_server.url, timeout=60) as http:
        tools = await (await mcp_session(http, f"/mcp/{bank_id}/")).tools()

    assert "recall" in tools
    assert not {t for t in tools if "knowledge" in t}


async def test_http_and_mcp_read_and_write_the_same_documents(client, hindsight_server, knowledge_bank):
    kb = KnowledgeBanks(client)
    r = await kb.ingest(
        knowledge_bank,
        [{"document_id": "outage", "text": "During an outage the status page shows code ZX-4417."}],
    )
    assert r.status == 200, r.body

    async with httpx.AsyncClient(base_url=hindsight_server.url, timeout=60) as http:
        agent = await mcp_session(http, f"/mcp/kb/{knowledge_bank}/")

        # Written over HTTP, found by the agent.
        question = "what code does the status page show"
        found = await agent.call("search_knowledge_bank", {"query": question})
        assert found["results"][0]["document_id"] == "outage", found
        # The same search over both transports is the same answer, passage for passage.
        r = await kb.search(knowledge_bank, query=question)
        assert r.status == 200, r.body
        assert found["results"] == r.body["results"]

        # Written by the agent, found over HTTP.
        await agent.call(
            "ingest_knowledge_text",
            {"document_id": "keys", "text": "Rotate every api key each month from the security settings page."},
        )
    r = await kb.search(knowledge_bank, query="how do I rotate an api key")
    assert r.status == 200, r.body
    assert r.body["results"][0]["document_id"] == "keys", r.body
