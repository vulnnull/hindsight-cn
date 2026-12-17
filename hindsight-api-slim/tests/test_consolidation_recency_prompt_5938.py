"""#5938: what the consolidation prompt gives the model to decide recency.

Between a fact and an observation the code compares the times (#7302). The behaviour is graded by the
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


def test_stated_means_mentioned_at_to_the_minute() -> None:
    # #7343: an event's date is not when it was said, and 20 ms inside one shown minute is not later.
    from hindsight_api.engine.consolidation.consolidator import _stated_at

    assert _stated_at("2023-11-02T12:00:30.5+00:00") == _stated_at("2023-11-02T12:00:00+00:00")
    assert _stated_at("2011-12-19T08:53:00.030+00:00") == _stated_at("2011-12-19T08:53:00.010+00:00")
    assert _stated_at(None) is None
