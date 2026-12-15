"""MCP retain / update_document against the real engine (#6760, #7450).

The unit tests in test_mcp_tools.py check what the tools hand the engine; these run the
registered tools end to end and read the document back over HTTP, so a wrong MCP argument
default (an omitted ``tags`` turning into ``[]``) shows up as a lost tag.
"""

import json
import uuid
from typing import Any

import pytest
from fastmcp import FastMCP

from hindsight_api import RequestContext
from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.mcp_tools import MCPToolsConfig, register_mcp_tools


def _tools(memory: MemoryEngine, bank_id: str, include_bank_id: bool) -> dict[str, Any]:
    mcp = FastMCP("test")
    config = MCPToolsConfig(
        bank_id_resolver=lambda: bank_id,
        include_bank_id_param=include_bank_id,
        tools={"sync_retain", "update_document"},
    )
    register_mcp_tools(mcp, memory, config)
    tools = {
        k.split(":")[1].split("@")[0]: v for k, v in mcp._local_provider._components.items() if k.startswith("tool:")
    }

    async def call_tool(name: str, **kwargs: Any) -> dict[str, Any]:
        if include_bank_id:
            kwargs["bank_id"] = bank_id
        out = await tools[name].fn(**kwargs)
        return json.loads(out) if isinstance(out, str) else out

    return {"call_tool": call_tool}


async def _fact_tags(memory: MemoryEngine, bank_id: str, ctx: RequestContext) -> list[set[str]]:
    units = await memory.list_memory_units(
        bank_id, fact_type=["world", "experience"], document_id="doc", request_context=ctx
    )
    return [set(u["tags"] or []) for u in units["items"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("include_bank_id", [True, False])
async def test_update_document_sequence(api_client, memory: MemoryEngine, request_context, include_bank_id):
    """The four steps from #6760: a scope-only edit keeps the tags, partial tag edits keep the
    scope, a conflicting call changes nothing, and only an explicit ``tags: []`` clears them."""
    bank_id = f"test_mcp_update_doc_{uuid.uuid4().hex[:8]}"
    call_tool = _tools(memory, bank_id, include_bank_id)["call_tool"]
    url = f"/v1/default/banks/{bank_id}/documents/doc"

    async def doc() -> dict[str, Any]:
        response = await api_client.get(url)
        assert response.status_code == 200, response.text
        return response.json()

    try:
        retained = await call_tool(
            "sync_retain",
            content="Alice said she prefers dark roast coffee and drinks it every morning.",
            document_id="doc",
            tags=["project:orchid", "session:1"],
        )
        assert retained["status"] == "completed", retained

        # 1. Scopes only: both tags survive.
        assert (await call_tool("update_document", document_id="doc", observation_scopes="shared"))[
            "status"
        ] == "updated"
        state = await doc()
        assert set(state["tags"]) == {"project:orchid", "session:1"}
        assert state["observation_scopes"] == "shared"

        # 2. Partial tag change: project tag and step 1's scope are kept, on the facts too.
        result = await call_tool(
            "update_document", document_id="doc", remove_tags=["session:1"], add_tags=["session:2"]
        )
        assert result["status"] == "updated", result
        state = await doc()
        assert set(state["tags"]) == {"project:orchid", "session:2"}
        assert state["observation_scopes"] == "shared"
        facts = await _fact_tags(memory, bank_id, request_context)
        assert facts and all(t == {"project:orchid", "session:2"} for t in facts), facts

        # 3. tags with add_tags is refused and leaves step 2's state intact.
        result = await call_tool("update_document", document_id="doc", tags=["x"], add_tags=["y"])
        assert "error" in result, result
        state = await doc()
        assert set(state["tags"]) == {"project:orchid", "session:2"}

        # 4. An explicit empty list clears every tag.
        assert (await call_tool("update_document", document_id="doc", tags=[]))["status"] == "updated"
        assert (await doc())["tags"] == []
        assert all(t == set() for t in await _fact_tags(memory, bank_id, request_context))

        missing = await call_tool("update_document", document_id="nope", add_tags=["x"])
        assert "not found" in missing["error"]
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
@pytest.mark.parametrize("include_bank_id", [True, False])
async def test_sync_retain_stores_observation_scopes(
    api_client, memory: MemoryEngine, request_context, include_bank_id
):
    """#7450: a given scope is stored with the document; an omitted one leaves the bank default."""
    bank_id = f"test_mcp_retain_scopes_{uuid.uuid4().hex[:8]}"
    call_tool = _tools(memory, bank_id, include_bank_id)["call_tool"]
    content = "Alice said she prefers dark roast coffee and drinks it every morning."
    try:
        for document_id, scopes in (("scoped", [["project:orchid"]]), ("default", None)):
            kwargs: dict[str, Any] = {"observation_scopes": scopes} if scopes is not None else {}
            result = await call_tool(
                "sync_retain",
                content=content,
                document_id=document_id,
                tags=["project:orchid", "session:1"],
                **kwargs,
            )
            assert result["status"] == "completed", result

        scoped = (await api_client.get(f"/v1/default/banks/{bank_id}/documents/scoped")).json()
        assert scoped["observation_scopes"] == [["project:orchid"]]
        assert set(scoped["tags"]) == {"project:orchid", "session:1"}
        default = (await api_client.get(f"/v1/default/banks/{bank_id}/documents/default")).json()
        assert default["observation_scopes"] is None
    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
