"""An agent on MCP alone retains with its own scoping, reads local dates, and fixes tags.

Three MCP gaps closed together, because an MCP-only agent meets them in one session:

- `sync_retain` takes `observation_scopes`, so the agent groups observations by project
  while each write keeps its session tag (#7450).
- `recall` shows dates in the bank's `default_timezone` with the offset explicit, so a
  Seoul bank reads the local day; HTTP recall still answers in UTC (#7431).
- `update_document` edits the document's tags; a partial edit keeps the rest, and the
  scoping chosen at retain survives it (#6760).
"""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from hindsight_system_tests import mcp_session
from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio

PROJECT = "project:orchid"


async def test_an_agent_manages_a_document_over_mcp(client, llm, hindsight_server, bank_id, settled):
    await client.banks.update_bank_config(bank_id, {"updates": {"default_timezone": "Asia/Seoul"}})
    llm.on_step("extract_facts").returns(
        extracted(
            fact(
                "The night shift handed over the pump incident",
                entities=["night shift"],
                fact_kind="event",
                # No offset: read in the bank's zone, so 00:00 on the 31st in Seoul.
                occurred_start="2026-07-31T00:00:00",
                occurred_end="2026-07-31T00:00:00",
            )
        )
    )
    llm.on_step("consolidate").returns(consolidation())

    async with httpx.AsyncClient(base_url=hindsight_server.url, timeout=60) as http:
        agent = await mcp_session(http, f"/mcp/{bank_id}/")
        retained = await agent.call(
            "sync_retain",
            {
                "content": "At midnight the night shift handed over the pump incident.",
                "document_id": "handoff",
                "timestamp": "2026-07-31T00:00:00+09:00",
                "tags": [PROJECT, "session:1"],
                "observation_scopes": [[PROJECT]],
            },
        )
        assert retained["status"] == "completed", retained
        await settled(bank_id)

        document = await client.documents.get_document(bank_id, "handoff")
        assert sorted(document.tags) == [PROJECT, "session:1"]
        assert document.observation_scopes.actual_instance == [[PROJECT]]

        query = "What did the night shift hand over?"
        over_mcp = (await agent.call("recall", {"query": query, "types": ["world", "experience"]}))["results"]
        over_http = (await client.arecall(bank_id=bank_id, query=query, types=["world", "experience"])).results
        assert len(over_mcp) == len(over_http) == 1
        shown, stored = over_mcp[0], over_http[0]
        assert shown["occurred_start"] == "2026-07-31T00:00:00+09:00"
        assert shown["mentioned_at"] == "2026-07-31T00:00:00+09:00"
        # The same instant HTTP returns, in UTC.
        assert stored.occurred_start.endswith("+00:00")
        assert datetime.fromisoformat(shown["occurred_start"]) == datetime.fromisoformat(stored.occurred_start)

        updated = await agent.call(
            "update_document", {"document_id": "handoff", "remove_tags": ["session:1"], "add_tags": ["session:2"]}
        )
        assert updated == {"status": "updated", "document_id": "handoff"}
        await settled(bank_id)

    document = await client.documents.get_document(bank_id, "handoff")
    assert sorted(document.tags) == [PROJECT, "session:2"]
    assert document.observation_scopes.actual_instance == [[PROJECT]]
