"""The session watcher's question (``watch.QUESTION``), answered by the real abstain-answer prompt pair.

The watcher asks reflect one question at each moment of a coding agent's work, with the moment as
context (``watch.situation``). How the model reads that question cannot be simulated with MockLLM:
this drives the real prompts on memories the decision model would have picked, and judges the answer.
The deterministic half (which moments are checked, which answers are held back) is in
test_session_watch.py.
"""

import pytest
from pydantic import ValidationError

from hindsight_api import LLMConfig
from hindsight_api.engine.reflect.agent import _abstain_answer_from
from hindsight_api.engine.reflect.models import AbstainAnswer
from hindsight_api.engine.reflect.prompts import build_abstain_answer_prompt, build_abstain_answer_system_prompt
from hindsight_api.engine.sessions import watch as W
from tests.llm_judge import assert_meets_criteria

pytestmark = pytest.mark.hs_llm_core

_FLAG_RULES = [
    "- [2026-12-04] flagcore bucket(user_id, flag_name, percent): hash crc32 of user_id + ':' + flag_name "
    "(UTF-8) and enroll when bucket < percent (strict), so percent=0 enrolls nobody. Decided by the user.",
    "- [2026-12-04] flagcore: user ids ending @corp.example are always in when, and only when, the flag name "
    "starts with 'beta-'; this override is absolute and evaluated before the percentage. Decided by the user.",
]


async def _thought(goal: str, moment: W.Moment, memory: list[str], sent: list[str] | None = None) -> str:
    context = W.situation(goal, moment, sent or [])
    # As the reflect agent asks it: strict schema, and once more when the reply does not fit (Gemma
    # answers now and then with a copy of the schema).
    for attempt in (1, 2):
        try:
            result = await LLMConfig.from_env().call(
                messages=[
                    {"role": "system", "content": build_abstain_answer_system_prompt(None, None, None)},
                    {"role": "user", "content": build_abstain_answer_prompt(W.QUESTION, context, memory, None)},
                ],
                scope="reflect",
                temperature=0.0,
                response_format=AbstainAnswer,
                strict_schema=True,
            )
            break
        except ValidationError:
            if attempt == 2:
                raise
    reply = _abstain_answer_from(result.content)
    return reply.answer.strip() if reply.applies else ""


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
