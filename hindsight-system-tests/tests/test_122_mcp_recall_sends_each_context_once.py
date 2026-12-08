"""An agent recalling over MCP gets each document's context once (#5469).

Every fact from a document shares that document's context, and a context can be a
long header with rules for reading the facts. MCP recall used to repeat it on every
fact, so a response ran many times larger than its fact text. Now each distinct
context is sent once, in `contexts`, and each result names its own by `context_ref`.
The text is never changed, so an agent still reads exactly what HTTP recall returns.
HTTP recall keeps `context` on every result: its typed shape is for programs.
"""

from __future__ import annotations

import httpx
import pytest

from hindsight_system_tests import mcp_session
from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

VENDOR_NOTES = "Meeting notes, vendor sync. Speaker labels are not names; proposals are not agreed terms."
HIRING_NOTES = "Meeting notes, hiring sync. Candidate names are pseudonyms."


async def test_an_agent_reads_each_context_once(client, llm, hindsight_server, bank_id, settled):
    llm.on_step("extract_facts", contains="net-60").returns(
        extracted(
            fact("Speaker 1 proposed net-60 payment terms", entities=["Speaker 1"]),
            fact("The vendor renewal awaits legal review", entities=["vendor"]),
        )
    )
    llm.on_step("extract_facts", contains="backend").returns(
        extracted(fact("The team will interview two backend candidates", entities=["team"]))
    )
    llm.on_step("consolidate").returns(consolidation())

    await client.aretain(bank_id=bank_id, content="Speaker 1 proposed net-60 terms.", context=VENDOR_NOTES)
    await client.aretain(bank_id=bank_id, content="We interview two backend candidates.", context=HIRING_NOTES)
    await settled(bank_id)

    query = "What happened in the meetings?"
    over_http = await client.arecall(bank_id=bank_id, query=query)
    async with httpx.AsyncClient(base_url=hindsight_server.url, timeout=60) as http:
        agent = await mcp_session(http, f"/mcp/{bank_id}/")
        over_mcp = await agent.call("recall", {"query": query})

    # Each distinct context once, word for word.
    assert sorted(over_mcp["contexts"].values()) == sorted([HIRING_NOTES, VENDOR_NOTES])
    # Same facts as HTTP, each pointing at the context HTTP sends inline.
    assert [r["id"] for r in over_mcp["results"]] == [r.id for r in over_http.results]
    assert len(over_mcp["results"]) == 3
    for mcp_result, http_result in zip(over_mcp["results"], over_http.results, strict=True):
        assert "context" not in mcp_result
        assert over_mcp["contexts"][mcp_result["context_ref"]] == http_result.context
