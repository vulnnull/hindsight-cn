"""A minimal MCP client: the JSON-RPC calls any MCP client makes, over streamable HTTP."""

from __future__ import annotations

import json
from typing import Any

import httpx


class McpSession:
    """The JSON-RPC calls any MCP client makes, over streamable HTTP."""

    def __init__(self, http: httpx.AsyncClient, path: str) -> None:
        self._http = http
        self._path = path
        self._headers = {"Accept": "application/json, text/event-stream"}
        self._id = 0

    async def _post(self, method: str, params: dict[str, Any] | None = None, *, notify: bool = False) -> Any:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self._id += 1
            body["id"] = self._id
        response = await self._http.post(self._path, json=body, headers=self._headers)
        response.raise_for_status()
        if "mcp-session-id" in response.headers:
            self._headers["Mcp-Session-Id"] = response.headers["mcp-session-id"]
        if notify:
            return None
        if response.headers.get("content-type", "").startswith("text/event-stream"):
            data = [line[len("data:") :].strip() for line in response.text.splitlines() if line.startswith("data:")]
            message = json.loads(data[-1])
        else:
            message = response.json()
        assert "result" in message, message
        return message["result"]

    async def open(self) -> None:
        await self._post(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "system-test", "version": "1"},
            },
        )
        await self._post("notifications/initialized", notify=True)

    async def tools(self) -> set[str]:
        return {t["name"] for t in (await self._post("tools/list"))["tools"]}

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self._post("tools/call", {"name": name, "arguments": arguments})
        assert not result.get("isError"), result
        return json.loads(result["content"][0]["text"])


async def mcp_session(http: httpx.AsyncClient, path: str) -> McpSession:
    session = McpSession(http, path)
    await session.open()
    return session
