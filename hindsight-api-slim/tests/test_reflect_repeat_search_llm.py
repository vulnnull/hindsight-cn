"""A repeat search that matched only observations the model already has is not read as "nothing found" (#7256).

The presenter lists an item once per reflect; a later search that matches it again gets its
alias under ``already_shown``. When every match was already shown, the result used to carry an
empty ``observations`` list too, and models took that as a search that found nothing. The
mechanics are pinned in test_reflect_presentation.py; this checks a real model, given a
search that keeps matching the same observations, answers from them instead of reporting the
topic as missing.
"""

from unittest.mock import AsyncMock

import pytest

from hindsight_api.engine.reflect.agent import run_reflect_agent
from tests.llm_judge import assert_meets_criteria

pytestmark = [pytest.mark.hs_llm_core, pytest.mark.flaky(reruns=3, reruns_delay=2)]

_OBSERVATIONS = [
    {"id": "obs-deploy", "text": "Deploys to production go out every Tuesday and Thursday at 15:00 UTC."},
    {"id": "obs-rollback", "text": "A failed deploy is rolled back with `make rollback`, which restores the last tag."},
]

_QUERY = "When do production deploys happen, and how is a failed deploy rolled back?"


@pytest.mark.asyncio
async def test_a_repeat_search_of_seen_observations_is_not_reported_as_empty(llm_config):
    # Every search matches the same two observations, so any search after the first
    # matched only items the model has already been shown.
    search_observations = AsyncMock(return_value={"observations": _OBSERVATIONS, "count": len(_OBSERVATIONS)})
    result = await run_reflect_agent(
        llm_config=llm_config,
        bank_id="repeat-search",
        query=_QUERY,
        bank_profile={"name": "Ops", "mission": "Answer questions about how the team ships software."},
        search_mental_models_fn=AsyncMock(return_value={"mental_models": []}),
        read_mental_models_fn=AsyncMock(return_value={"mental_models": []}),
        search_observations_fn=search_observations,
        recall_fn=AsyncMock(return_value={"memories": []}),
        expand_fn=AsyncMock(return_value={"memories": []}),
        has_mental_models=False,
        budget="mid",
        max_iterations=10,
    )

    assert search_observations.await_count >= 1
    await assert_meets_criteria(
        response=result.text,
        criteria=(
            "The answer says production deploys go out Tuesdays and Thursdays at 15:00 UTC and that a failed "
            "deploy is rolled back with `make rollback`, restoring the last tag. It does not claim that a search "
            "returned no results or that the bank holds nothing about either topic."
        ),
        context="Every observation search returned exactly these observations: "
        + " ".join(o["text"] for o in _OBSERVATIONS),
    )
