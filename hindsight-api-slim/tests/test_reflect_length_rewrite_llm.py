"""The length rewrite keeps what the question asks for (#7247).

An answer over ``max_tokens`` is shortened by one more LLM call. Without the
question that call kept the story and dropped the detail the caller asked
about. Whether the model keeps it cannot be simulated with MockLLM, so this
drives the real rewrite and judges the result. That the question reaches the
rewrite on every path is asserted in ``test_reflect_agent.py``.
"""

import pytest

from hindsight_api import LLMConfig
from hindsight_api.engine.reflect.agent import _rewrite_to_length_budget
from tests.llm_judge import assert_meets_criteria

pytestmark = pytest.mark.hs_llm_core

# An answer about a release that holds the asked-for fact as one sentence among
# many: the shape in which a rewrite blind to the question drops it.
_RELEASE_ANSWER = (
    "Release 4.2 of the billing service shipped on 3 March after a two-week freeze. It moved invoice "
    "rendering from the legacy PDF engine to the new template service, which cut median render time "
    "from 1.8 s to 0.4 s and removed the last dependency on the old Java runtime. The migration ran in "
    "three waves: internal accounts first, then the EU tenants, then everyone else, and each wave was "
    "gated on the error rate staying under 0.5% for 24 hours. Two regressions surfaced during the EU "
    "wave: currency symbols in right-to-left locales rendered on the wrong side, and invoices with more "
    "than 400 line items timed out. Both were fixed within the freeze, the first by passing the locale "
    "to the template service and the second by streaming line items instead of loading them at once. "
    "The team also retired the nightly reconciliation report, which finance had replaced with a "
    "dashboard in January. The release left the infrastructure as it was: the nightly backup job still "
    "runs at 02:15 UTC and keeps 14 daily snapshots, and the database stayed on the same cluster. The "
    "post-release review credited the staged rollout and the template service's contract tests, and "
    "recommended the same wave structure for the tax-engine migration planned for the second quarter. "
    "Open follow-ups are a load test at three times peak traffic, documentation for the template "
    "service's locale handling, and removing the flag that still routes 1% of invoices through the "
    "legacy engine."
)
_QUESTION = "When does the nightly backup job run, and how many snapshots does it keep?"
_BUDGET = 60


@pytest.mark.asyncio
async def test_length_rewrite_keeps_what_answers_the_question():
    rewrite = await _rewrite_to_length_budget(_RELEASE_ANSWER, None, _BUDGET, LLMConfig.from_env(), question=_QUESTION)

    assert rewrite.applied
    await assert_meets_criteria(
        response=rewrite.markdown,
        criteria="The text states that the nightly backup job runs at 02:15 UTC and that it keeps 14 snapshots.",
        context=f"A longer answer about a software release was shortened to a {_BUDGET}-token budget. "
        f"The question it answers: {_QUESTION}",
    )
