"""The audit log says who did what, not what was said (#5822).

An audit row used to store everything that was submitted and everything that came back. The
list returned those bodies for every row, so a few pages of big retains could take the API
process down; and the text was a second copy of the bank that Memory Defense never screened
and deleting the document did not remove.

The story saves and recalls one secret over HTTP and MCP, then reads the whole audit log. The
list carries no bodies. An entry fetched by id still says which document was saved, what was
asked and which memories answered, and none of them, nor the worker's own row, has the text.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from hindsight_system_tests import mcp_session
from hindsight_system_tests.payloads import extracted, fact, observes

pytestmark = pytest.mark.asyncio

SAID = "Alice moved to Berlin"


async def test_the_audit_log_says_who_did_what_but_not_what_was_said(client, llm, hindsight_server, bank_id, settled):
    llm.on_step("extract_facts").returns(extracted(fact(SAID, who="Alice", entities=["Alice"])))
    llm.on_step("consolidate").answers_with(observes("Alice lives in Berlin"))
    await client.banks.update_bank_config(bank_id, {"updates": {"audit_log_enabled": True}})

    await client.aretain(bank_id=bank_id, content=SAID, document_id="move", tags=["user:alice"])
    await client.aretain_batch(bank_id=bank_id, items=[{"content": SAID, "document_id": "later"}], retain_async=True)
    await settled(bank_id)
    recalled = await client.arecall(bank_id=bank_id, query="Where does she live?")
    assert recalled.results, "the story needs a recall that returns something"
    async with httpx.AsyncClient(base_url=hindsight_server.url, timeout=60) as http:
        agent = await mcp_session(http, f"/mcp/{bank_id}/")
        await agent.call("sync_retain", {"content": SAID, "document_id": "over-mcp"})
        await agent.call("recall", {"query": "Where does she live?"})
    await settled(bank_id)

    # Rows are written after the response is sent, so give them a moment.
    expected = {
        ("retain", "http"),
        ("batch_retain", "system"),
        ("recall", "http"),
        ("sync_retain", "mcp"),
        ("recall", "mcp"),
    }
    for _ in range(50):
        listed = await client.audit.list_audit_logs(bank_id, limit=100)
        if expected <= {(row.action, row.transport) for row in listed.items}:
            break
        await asyncio.sleep(0.1)
    assert expected <= {(row.action, row.transport) for row in listed.items}
    for row in listed.items:
        assert row.bank_id == bank_id and row.duration_ms is not None
        assert "request" not in row.to_dict() and "response" not in row.to_dict()

    entries = [await client.audit.get_audit_log(bank_id, row.id) for row in listed.items]
    for entry in entries:
        body = json.dumps([entry.request, entry.response])
        for text in [SAID, *(result.text for result in recalled.results)]:
            assert text not in body, f"{entry.action} over {entry.transport}"

    saved = [e.request["items"][0] for e in entries if (e.action, e.transport) == ("retain", "http")]
    assert {item["document_id"] for item in saved} == {"move", "later"}
    assert all(item["content"] == f"[not logged: {len(SAID)} characters]" for item in saved)
    for transport in ("http", "mcp"):
        [recall] = [e for e in entries if (e.action, e.transport) == ("recall", transport)]
        assert recall.request["query"] == "Where does she live?"
        assert {r["id"] for r in recall.response["results"]} & {r.id for r in recalled.results}
