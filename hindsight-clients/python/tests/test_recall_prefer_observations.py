"""The maintained wrapper threads prefer_observations into the recall request."""

import asyncio
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from hindsight_client import Hindsight


def _capture_recall(monkeypatch, client, captured):
    async def fake_recall(bank_id, request_obj, _request_timeout=None):
        captured["request"] = request_obj
        return MagicMock(results=[])

    monkeypatch.setattr(client._memory_api, "recall_memories", fake_recall)


def test_recall_threads_prefer_observations(monkeypatch):
    client = Hindsight(base_url="http://example.invalid")
    captured: dict[str, object] = {}
    _capture_recall(monkeypatch, client, captured)

    client.recall(
        "test-bank",
        "q",
        types=["world", "experience", "observation"],
        prefer_observations=True,
    )

    assert captured["request"].prefer_observations is True


def test_recall_prefer_observations_defaults_to_bank_config(monkeypatch):
    """Omitted → None, so the server applies the bank's recall_prefer_observations."""
    client = Hindsight(base_url="http://example.invalid")
    captured: dict[str, object] = {}
    _capture_recall(monkeypatch, client, captured)

    client.recall("test-bank", "q")

    assert captured["request"].prefer_observations is None


async def _sent_recall_body(method: str, **kwargs) -> dict:
    """The JSON body that ``recall`` / ``arecall`` actually puts on the wire."""
    bodies: list[dict] = []

    async def recall_route(request: web.Request) -> web.Response:
        bodies.append(await request.json())
        return web.json_response({"results": []})

    app = web.Application()
    app.router.add_post("/{path:.*}", recall_route)
    async with TestServer(app) as server:
        client = Hindsight(base_url=str(server.make_url("")))
        if method == "arecall":
            try:
                await client.arecall("test-bank", "q", **kwargs)
            finally:
                await client.aclose()
        else:
            # The sync wrapper runs its own event loop, so it is called and closed on another thread.
            def recall_and_close() -> None:
                try:
                    client.recall("test-bank", "q", **kwargs)
                finally:
                    client.close()

            await asyncio.to_thread(recall_and_close)
    return bodies[0]


@pytest.mark.parametrize("method", ["recall", "arecall"])
async def test_unset_prefer_observations_is_left_out_of_the_body(method):
    """Servers 0.8.4 to 1.0.0 answer 422 to ``"prefer_observations": null``."""
    assert "prefer_observations" not in await _sent_recall_body(method)


@pytest.mark.parametrize("method", ["recall", "arecall"])
@pytest.mark.parametrize("value", [True, False])
async def test_set_prefer_observations_is_sent(method, value):
    body = await _sent_recall_body(method, prefer_observations=value)

    assert body["prefer_observations"] is value
