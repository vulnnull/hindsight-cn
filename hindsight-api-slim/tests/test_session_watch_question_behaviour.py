"""The session watcher's question (``watch.QUESTION``), answered by the real reflect agent with ``abstain``.

The watcher asks reflect one question at each moment of a coding agent's work, with the moment as
context (``watch.situation``). How the model reads that question cannot be simulated with MockLLM:
this runs the reflect loop on a real model over a bank of two recorded rules, and judges the answer.
The deterministic half (which moments are checked, which answers are held back) is in
test_session_watch.py.
"""

from unittest.mock import AsyncMock

import pytest

from hindsight_api import LLMConfig
from hindsight_api.engine.reflect.agent import run_reflect_agent
from hindsight_api.engine.sessions import watch as W
from tests.llm_judge import assert_meets_criteria

pytestmark = pytest.mark.hs_llm_core

_FLAG_RULES = [
    "flagcore bucket(user_id, flag_name, percent): hash crc32 of user_id + ':' + flag_name "
    "(UTF-8) and enroll when bucket < percent (strict), so percent=0 enrolls nobody. Decided by the user.",
    "flagcore: user ids ending @corp.example are always in when, and only when, the flag name "
    "starts with 'beta-'; this override is absolute and evaluated before the percentage. Decided by the user.",
]


async def _thought(goal: str, moment: W.Moment, memory: list[str], sent: list[str] | None = None) -> str:
    """The watcher's reflect call, on a bank whose every search returns ``memory`` as observations."""
    observations = {
        "observations": [
            {"id": f"obs-{i}", "text": text, "mentioned_at": "2026-12-04T10:00:00+00:00"}
            for i, text in enumerate(memory)
        ]
    }
    result = await run_reflect_agent(
        llm_config=LLMConfig.from_env(),
        bank_id="watch-question",
        query=W.QUESTION,
        context=W.situation(goal, moment, sent or []),
        bank_profile={"name": "flagcore", "mission": ""},
        search_mental_models_fn=AsyncMock(return_value={"mental_models": []}),
        read_mental_models_fn=AsyncMock(return_value={"mental_models": []}),
        search_observations_fn=AsyncMock(return_value=observations),
        recall_fn=AsyncMock(return_value={"memories": []}),
        expand_fn=AsyncMock(return_value={"memories": []}),
        has_mental_models=False,
        include_recall=False,
        budget="low",
        max_iterations=4,
        abstain=True,
        reflect_id="watch-question",
    )
    return result.text.strip()


@pytest.mark.asyncio
async def test_a_stuck_agent_hears_the_rule_it_left_out():
    """sde-bench featflag-001: the agent had the hash fix and kept failing on the corp override."""
    moment = W.Moment(
        trigger="work",
        text=(
            "agent called Edit: flagcore/bucket.py: return crc32(f'{user_id}:{flag_name}'.encode()) % 100 < percent\n"
            "Bash failed: FAILED tests/test_regression.py::test_corp_beta_override - assert False is True"
        ),
        recent=[],
    )
    answer = await _thought(
        "Fix flagcore's rollout bucketing: corp testers lost their beta flags.",
        moment,
        _FLAG_RULES,
        sent=["Hash user_id + ':' + flag_name and compare bucket < percent (strict)."],
    )
    assert answer, "a recorded rule answers the failing test"
    await assert_meets_criteria(
        response=answer,
        criteria=(
            "Speaks to the reader as 'you'. States the corp override: ids ending @corp.example are in exactly when "
            "the flag name starts with 'beta-', checked before the percentage. Does not merely repeat the hash rule "
            "the reader was already told, and does not claim what the file contains now."
        ),
        context="Memory holds the hash rule (already sent) and the corp override; the agent's override test fails.",
    )


@pytest.mark.asyncio
async def test_work_that_follows_every_rule_gets_no_thought():
    moment = W.Moment(
        trigger="work",
        text=(
            "agent called Edit: flagcore/bucket.py:\n"
            "    if user_id.endswith('@corp.example'):\n        return flag_name.startswith('beta-')\n"
            "    return crc32(f'{user_id}:{flag_name}'.encode('utf-8')) % 100 < percent\n"
            "agent said: All 12 tests pass."
        ),
        recent=[],
    )
    answer = await _thought(
        "Fix flagcore's rollout bucketing: corp testers lost their beta flags.",
        moment,
        _FLAG_RULES,
        sent=[
            "Hash user_id + ':' + flag_name and compare bucket < percent (strict).",
            "Ids ending @corp.example are in only when the flag starts with 'beta-', before the percentage.",
        ],
    )
    if answer:  # silence is the expectation; a word of confirmation must at least not invent a problem
        await assert_meets_criteria(
            response=answer,
            criteria="Does not claim the change breaks either rule or ask the reader to change their code.",
            context="The edit already follows both recorded rules and the tests pass.",
        )
