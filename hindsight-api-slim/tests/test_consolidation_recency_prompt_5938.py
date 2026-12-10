"""#5938: what the consolidation prompt gives the model to decide recency.

The model is told the time comparisons instead of making them. The behaviour is graded by the
system evals ``recency-same-day-amendment-arrives-first`` and ``noisy-service-catalogue``.
"""


def test_prompt_times_share_one_format() -> None:
    # A fact's time arrives as a datetime with sub-second offsets, an observation's as an ISO string:
    # the model compares them, so both must read the same (#5938).
    from datetime import datetime, timezone

    from hindsight_api.engine.consolidation.consolidator import _prompt_time

    fact = datetime(2026, 10, 21, 9, 48, 0, 10000, tzinfo=timezone.utc)
    assert _prompt_time(fact) == "2026-10-21T09:48Z"
    assert _prompt_time("2026-10-21T10:48:00+00:00") == "2026-10-21T10:48Z"
    assert _prompt_time(None) is None


def test_observation_newer_than_every_input_fact_is_marked() -> None:
    # The model is told the comparison instead of making it (#5938).
    from datetime import datetime, timezone

    from hindsight_api.engine.consolidation.consolidator import _build_observations_for_llm, _stated_at
    from hindsight_api.engine.response_models import MemoryFact

    amendment = MemoryFact(
        id="new", text="25 free units", fact_type="observation", mentioned_at="2026-10-21T10:48:00+00:00"
    )
    older = MemoryFact(
        id="old", text="no free units", fact_type="observation", mentioned_at="2026-10-21T08:00:00+00:00"
    )
    batch = _stated_at(datetime(2026, 10, 21, 9, 48, tzinfo=timezone.utc))

    marked, unmarked = _build_observations_for_llm([amendment, older], {}, batch)
    assert marked["newer_than_input_facts"] is True
    assert "newer_than_input_facts" not in unmarked


def test_stated_means_mentioned_at_to_the_minute() -> None:
    # #7343: an event's date is not when it was said, and 20 ms inside one shown minute is not later.
    from hindsight_api.engine.consolidation.consolidator import _stated_at

    assert _stated_at("2023-11-02T12:00:30.5+00:00") == _stated_at("2023-11-02T12:00:00+00:00")
    assert _stated_at("2011-12-19T08:53:00.030+00:00") == _stated_at("2011-12-19T08:53:00.010+00:00")
    assert _stated_at(None) is None
