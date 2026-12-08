"""A recall query with no words ("?", "...", emoji) finds nothing instead of failing (#7274).

Agent chats routinely send punctuation-only messages, and an auto-recall plugin passes
them straight to recall. REST used to answer them with HTTP 422, which a client cannot
tell apart from a broken request. Running the search would be no better: a semantic
match on "?" returns whatever sits nearest a question mark, and the agent would read
that as relevant memory. So recall says "nothing found", and a real question on the
same bank still finds its answer.
"""

from __future__ import annotations

import pytest

from hindsight_system_tests.payloads import consolidation, extracted, fact

pytestmark = pytest.mark.asyncio


async def test_a_wordless_query_finds_nothing(client, llm, bank_id, settled):
    llm.on_step("extract_facts").returns(
        extracted(fact("Alice moved to Berlin in 2021", who="Alice", entities=["Alice", "Berlin"]))
    )
    llm.on_step("consolidate").returns(consolidation())
    await client.aretain(bank_id=bank_id, content="Alice moved to Berlin in 2021.")
    await settled(bank_id)

    for query in ["?", "...", "👍"]:
        response = await client.arecall(bank_id=bank_id, query=query)
        assert response.results == [], query

    response = await client.arecall(bank_id=bank_id, query="Where does Alice live?")
    assert [r.text for r in response.results] == ["Alice moved to Berlin in 2021 | Involving: Alice"]
