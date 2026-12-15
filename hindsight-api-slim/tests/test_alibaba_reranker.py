"""Alibaba Cloud DashScope reranker: the wire format follows the configured URL (#5491).

The stub server stands in for DashScope; no live key is used, so these check the request
and response shapes from Alibaba's docs, not the real service.
"""

import pytest
from aiohttp import web

from hindsight_api.config import DEFAULT_RERANKER_ALIBABA_BASE_URL, HindsightConfig
from hindsight_api.engine.cross_encoder import AlibabaCloudCrossEncoder, create_cross_encoder
from tests.aiohttp_stub import stub_server

NATIVE_PATH = "/api/v1/services/rerank/text-rerank/text-rerank"
COMPATIBLE_PATH = "/compatible-api/v1/reranks"


@pytest.mark.asyncio
async def test_native_url_sends_nested_body_and_reads_output_results():
    requests: list[tuple[str, dict]] = []

    async def handler(request: web.Request) -> web.StreamResponse:
        assert request.headers["Authorization"] == "Bearer sk-test"
        body = await request.json()
        requests.append((request.path, body))
        # Ranked best-first, as DashScope does, so the index mapping is exercised.
        return web.json_response(
            {
                "output": {"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.2}]},
                "usage": {"prompt_tokens": 10, "total_tokens": 10},
                "request_id": "r1",
            }
        )

    async with stub_server(handler) as base_url:
        encoder = AlibabaCloudCrossEncoder(
            api_key="sk-test",
            model="qwen3.7-text-rerank",
            rerank_url=base_url + NATIVE_PATH,
            instruct="Retrieve memories that answer the question.",
        )
        await encoder.initialize()
        scores = await encoder.predict([("q", "a"), ("q", "b")])

    assert scores == [0.2, 0.9]
    assert requests == [
        (
            NATIVE_PATH,
            {
                "model": "qwen3.7-text-rerank",
                "input": {"query": "q", "documents": ["a", "b"]},
                "parameters": {"top_n": 2, "instruct": "Retrieve memories that answer the question."},
            },
        )
    ]


@pytest.mark.asyncio
async def test_compatible_url_keeps_flat_body_and_top_level_results():
    bodies: list[dict] = []

    async def handler(request: web.Request) -> web.StreamResponse:
        assert request.path == COMPATIBLE_PATH
        bodies.append(await request.json())
        return web.json_response({"results": [{"index": 0, "relevance_score": 0.7}]})

    async with stub_server(handler) as base_url:
        encoder = AlibabaCloudCrossEncoder(api_key="sk-test", rerank_url=base_url + COMPATIBLE_PATH)
        await encoder.initialize()
        scores = await encoder.predict([("q", "a"), ("q", "b")])

    # A document the endpoint leaves out scores 0.0; no instruct is sent unless configured.
    assert scores == [0.7, 0.0]
    assert bodies == [
        {"model": "qwen3-rerank", "query": "q", "documents": ["a", "b"], "top_n": 2, "return_documents": False}
    ]


def test_alibaba_url_and_instruct_come_from_config(monkeypatch: pytest.MonkeyPatch):
    """Primary and indexed fallback members both read the URL and instruct settings."""
    monkeypatch.setenv("HINDSIGHT_API_RERANKER_PROVIDER", "alibaba")
    monkeypatch.setenv("HINDSIGHT_API_RERANKER_ALIBABA_API_KEY", "sk-test")
    monkeypatch.setenv("HINDSIGHT_API_RERANKER_1_PROVIDER", "alibaba")
    monkeypatch.setenv("HINDSIGHT_API_RERANKER_1_ALIBABA_API_KEY", "sk-test")
    monkeypatch.setenv(
        "HINDSIGHT_API_RERANKER_1_ALIBABA_BASE_URL", "https://ws.cn-beijing.maas.aliyuncs.com" + NATIVE_PATH
    )
    monkeypatch.setenv("HINDSIGHT_API_RERANKER_1_ALIBABA_INSTRUCT", "be precise")

    primary, fallback = (create_cross_encoder(m) for m in HindsightConfig.from_env().reranker_chain())

    assert isinstance(primary, AlibabaCloudCrossEncoder) and isinstance(fallback, AlibabaCloudCrossEncoder)
    assert primary._client.rerank_url == DEFAULT_RERANKER_ALIBABA_BASE_URL
    assert not primary._client.native and primary._client.instruct is None
    assert fallback._client.native and fallback._client.instruct == "be precise"
