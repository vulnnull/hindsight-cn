"""An event placed only by its order gets no date of its own (#6768).

"Jane left her job in June 2023. After that she moved to Lisbon, I'm not sure when." The move
used to come back dated: the day after the earlier event (gemini-2.5-flash-lite) or a range from
after it up to today (gemma-4-26b-a4b) — while the fact's own text said the date was unknown.
Observations take their dates from their source facts, so the invented date spread.

Real LLM (hs_llm_core): whether the model follows the prompt's "order is not a date" rule cannot be
simulated with MockLLM. The assertions are structural rather than judged, like
``test_coarse_date_spans.py``: the contract is whether a date field is set, and an LLM judge asked
"are these None?" passed the buggy output. Each fact is found by the place it names, which the
model keeps in the fact text. The control case guards the other side: an order WITH an offset
("two weeks after June 8") is still a date and must be resolved.
"""

from datetime import UTC, datetime

import pytest

from hindsight_api import LLMConfig
from hindsight_api.config import _get_raw_config
from hindsight_api.engine.retain.fact_extraction import Fact, extract_facts_from_text

pytestmark = pytest.mark.hs_llm_core

EVENT_DATE = datetime(2026, 10, 20, tzinfo=UTC)


async def _facts_naming(text: str, word: str) -> list[Fact]:
    facts, _, _ = await extract_facts_from_text(text, EVENT_DATE, LLMConfig.from_env(), _get_raw_config())
    naming = [f for f in facts if word in f.fact]
    assert naming, f"no fact names {word!r}: {[f.fact for f in facts]}"
    return naming


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,place",
    [
        (
            "My sister Jane left her job at Acme in June 2023. After that she moved to Lisbon, I'm not sure when.",
            "Lisbon",
        ),
        (
            "Quick update on Marco: he quit the band back in spring 2022, then sometime later relocated to "
            "Berlin, no idea exactly when.",
            "Berlin",
        ),
    ],
)
async def test_event_dated_only_by_order_has_no_occurred_dates(text: str, place: str) -> None:
    for fact in await _facts_naming(text, place):
        assert fact.occurred_start is None and fact.occurred_end is None, (
            f"invented date [{fact.occurred_start} .. {fact.occurred_end}] on {fact.fact!r}"
        )


@pytest.mark.asyncio
async def test_order_with_an_offset_is_still_dated() -> None:
    text = "Emily married Sarah on June 8, 2024. Two weeks after the wedding they flew to Bali."
    for fact in await _facts_naming(text, "Bali"):
        assert (fact.occurred_start or "")[:10] == "2024-06-22", f"{fact.occurred_start!r} on {fact.fact!r}"
