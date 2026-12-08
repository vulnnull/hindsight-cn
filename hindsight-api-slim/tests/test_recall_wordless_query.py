"""A recall query with no words ("?", "...", emoji) finds nothing instead of failing (#7274)."""

import uuid

import httpx
import pytest
import pytest_asyncio

from hindsight_api.api import create_app


@pytest_asyncio.fixture
async def api_client(memory):
    app = create_app(memory, initialize_memory=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def bank(api_client):
    bank_id = f"wordless_{uuid.uuid4().hex[:8]}"
    response = await api_client.post(
        f"/v1/default/banks/{bank_id}/memories",
        json={"items": [{"content": "Alice is a machine learning researcher at Stanford."}]},
    )
    assert response.status_code == 200
    return bank_id


async def _recall(api_client, bank_id: str, query: str) -> httpx.Response:
    return await api_client.post(f"/v1/default/banks/{bank_id}/memories/recall", json={"query": query})


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["?", "...", "👍", "?!  —"])
async def test_wordless_query_finds_nothing(api_client, bank, query):
    response = await _recall(api_client, bank, query)

    assert response.status_code == 200, response.text
    assert response.json()["results"] == []


@pytest.mark.asyncio
async def test_wordless_query_on_a_missing_bank_is_still_404(api_client):
    response = await _recall(api_client, f"missing_{uuid.uuid4().hex[:8]}", "?")

    assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "   ", "\n\t "])
async def test_blank_query_is_still_rejected(api_client, bank, query):
    response = await _recall(api_client, bank, query)

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_query_with_a_word_still_recalls(api_client, bank):
    response = await _recall(api_client, bank, "Alice?")

    assert response.status_code == 200
    assert any("Alice" in r["text"] for r in response.json()["results"])


@pytest.mark.asyncio
async def test_engine_answers_wordless_query_with_nothing(memory, bank, request_context):
    # MCP, reflect and consolidation call the engine directly, past the HTTP validator.
    result = await memory.recall_async(bank, "?", request_context=request_context)

    assert result.results == []
