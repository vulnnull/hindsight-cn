"""Concise extraction keeps a verdict with what it judged.

Split across facts, "tried X" and "it was wrong, the answer is Y" are each useless on their own: recall finds one
half, and nothing says which attempt the verdict judged. The concise guidelines now say to keep such a thread in one
fact, to put the correct result next to the attempt, and to leave "why" empty unless the text gives it.

Regression check only: it would not have failed before the change. What a five-turn exchange can show is the
verdict fact carrying the attempt's result, the reason the user gave and the correct value, and gemma-4-26b-a4b
already did that. The thread rule pays off on long sessions (whole tasks spread over dozens of turns), measured by
the retain system evals and the CL-Bench run in #7587. The "why" rule is not judged here: the model still adds a
purpose of its own now and then. The speaker-name line is guarded by test_fact_extraction_speaker_source.py.
"""

import json
from datetime import datetime

import pytest

from hindsight_api import LLMConfig
from hindsight_api.config import _get_raw_config
from hindsight_api.engine.retain.fact_extraction import extract_facts_from_text
from tests.llm_judge import assert_meets_criteria

pytestmark = pytest.mark.hs_llm_core

TURNS = [
    {"role": "user", "content": "Compute the median shipping delay in orders.csv, in days."},
    {"role": "assistant", "content": "I loaded orders.csv with pandas and took the median of (shipped - ordered)."},
    {"role": "assistant", "content": "Result: the median shipping delay is 4.5 days."},
    {
        "role": "user",
        "content": "Wrong. You included the 212 cancelled orders, which have no ship date. "
        "Excluding them the median is 3 days.",
    },
    {"role": "assistant", "content": "Understood, I'll exclude cancelled orders next time."},
]


@pytest.mark.asyncio
async def test_a_verdict_stays_with_the_result_it_judged():
    facts, _, _ = await extract_facts_from_text(
        text=json.dumps(TURNS),
        event_date=datetime(2026, 11, 17, 10, 0),
        llm_config=LLMConfig.from_env(),
        agent_name=None,
        config=_get_raw_config(),
    )
    summary = "\n".join(f"- [{f.fact_type}] {f.fact}" for f in facts)
    await assert_meets_criteria(
        response=summary,
        criteria=(
            "At least one fact mentions, in that same fact, the 4.5-day result, that the user said it was wrong "
            "because cancelled orders were included, and the correct median of 3 days. Other facts may exist."
        ),
        context="A coding-agent turn: a task, the agent's attempt and result, then the user's verdict and the fix.",
    )
