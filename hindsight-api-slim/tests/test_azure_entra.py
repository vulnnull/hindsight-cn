"""An ``azure-entra`` key signs in with a Microsoft Entra token per request instead of sending a key (#7609).

The token source is patched to hand out a new token per call, so each test also shows the token is
fetched per request (a refreshed token reaches the next call), never fixed at startup.
"""

from itertools import count
from unittest.mock import patch

import pytest
from aiohttp import web

from hindsight_api.engine.azure_entra import sync_openai_api_key
from hindsight_api.engine.cross_encoder import CohereCrossEncoder
from hindsight_api.engine.embeddings import OpenAIEmbeddings
from tests.aiohttp_stub import stub_server


def _rotating_tokens():
    n = count(1)

    async def token() -> str:
        return f"entra-token-{next(n)}"

    return token


@pytest.mark.asyncio
async def test_cohere_reranker_sends_a_fresh_entra_token_per_request():
    seen: list[str] = []

    async def handler(request: web.Request) -> web.StreamResponse:
        seen.append(request.headers.get("Authorization", ""))
        return web.json_response({"results": [{"index": 0, "relevance_score": 0.5}]})

    with patch("hindsight_api.engine.cross_encoder.azure_entra_token", _rotating_tokens()):
        async with stub_server(handler) as base_url:
            encoder = CohereCrossEncoder(api_key="azure-entra", model="rerank", base_url=f"{base_url}/v2/rerank")
            await encoder.initialize()
            await encoder.predict([("q", "doc")])
            await encoder.predict([("q", "doc")])

    assert seen == ["Bearer entra-token-1", "Bearer entra-token-2"]


@pytest.mark.asyncio
async def test_openai_embeddings_send_a_fresh_entra_token_per_request():
    seen: list[str] = []

    async def handler(request: web.Request) -> web.StreamResponse:
        seen.append(request.headers.get("Authorization", ""))
        return web.json_response(
            {
                "object": "list",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
                "model": "emb",
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            }
        )

    with patch("hindsight_api.engine.azure_entra.azure_entra_token", _rotating_tokens()):
        async with stub_server(handler) as base_url:
            emb = OpenAIEmbeddings(api_key="azure-entra", model="emb", base_url=f"{base_url}/v1", dimensions=2)
            await emb.initialize()
            await emb.encode(["a"])
            await emb.encode(["b"])

    assert seen == ["Bearer entra-token-1", "Bearer entra-token-2"]


def test_sync_openai_client_key_is_a_token_fetcher_only_for_azure_entra():
    """markitdown's OCR uses the sync OpenAI client: ``azure-entra`` becomes the sync token fetcher."""
    with patch("azure.identity.get_bearer_token_provider", return_value=lambda: "entra-token") as provider:
        assert sync_openai_api_key("sk-real") == "sk-real"
        provider.assert_not_called()
        key = sync_openai_api_key("azure-entra")

    assert callable(key) and key() == "entra-token"
    assert provider.call_args.args[1] == "https://cognitiveservices.azure.com/.default"
