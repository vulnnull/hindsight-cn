"""Page search can say "nothing relevant" (#6253).

Page search ranks, so its best hit scores near 1.0 whatever the query: an agent
asking about something no page covers got every page back and could not tell. A
`min_scores` floor on the semantic or keyword search — recall's parameter, with
recall's meaning — drops the weak matches, so an unrelated query comes back empty
while a related one still finds its page. Page search runs no reranker, so the
reranker and final floors are refused rather than silently ignored.

The stub embedder scores by word overlap, so "unrelated" here means a query that
shares no word with any page; its similarity to every page is about zero.
"""

from __future__ import annotations

import json

import pytest
from hindsight_client_api.exceptions import ApiException

from hindsight_system_tests import reflect_loop

pytestmark = pytest.mark.asyncio

RELATED = "refund policy"
UNRELATED = "volcanic eruptions on distant moons"
FLOOR = json.dumps({"semantic": 0.3})


async def test_an_unrelated_query_finds_no_page_once_a_floor_is_set(client, llm, bank_id, settled):
    reflect_loop(llm, answer="Refunds go out within 14 days of the request.")
    page = await client.pages.create_page(
        bank_id, {"name": "Refund policy", "source_query": "How are refunds handled?"}
    )
    await settled(bank_id)

    # Without a floor nothing changes: the unrelated query still gets the page, ranked first.
    plain = await client.pages.search_pages(bank_id, q=UNRELATED)
    assert [hit.id for hit in plain.results] == [page.page_id]
    scores = plain.results[0].scores
    assert scores.final >= 0.5  # first place in the one arm that found it
    assert scores.semantic is not None and scores.semantic < 0.3
    assert scores.keyword is None

    floored = await client.pages.search_pages(bank_id, q=UNRELATED, min_scores=FLOOR)
    assert floored.results == [] and floored.total == 0

    related = await client.pages.search_pages(bank_id, q=RELATED, min_scores=FLOOR)
    assert [hit.id for hit in related.results] == [page.page_id]
    assert related.results[0].scores.semantic >= 0.3

    # Mental-model search is the same search over every model, and takes the same floor.
    models = await client.mental_models.search_mental_models(bank_id, q=UNRELATED, min_scores=FLOOR)
    assert models.results == []


async def test_a_reranker_floor_is_refused(client, bank_id):
    with pytest.raises(ApiException) as refused:
        await client.pages.search_pages(bank_id, q=RELATED, min_scores=json.dumps({"reranker": 0.5}))
    assert refused.value.status == 400
    assert "only min_scores.semantic and min_scores.keyword" in refused.value.body
