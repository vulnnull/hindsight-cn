"""Every extracted fact names who said it (#7263).

A claim the assistant made ("your billing system is Stripe") used to be stored as a bare
fact and recalled later as if the user had confirmed it. The input here is the shape the
Hermes and coding-agents plugins retain: a JSON array of user/assistant messages.

Real-LLM test: whether the model keeps the speaker in the text cannot be simulated with
MockLLM. The deterministic half (the rule reaches every mode) is in
test_fact_extraction_fact_type_prompt.py.
"""

import json
from datetime import datetime

import pytest

from hindsight_api import LLMConfig
from hindsight_api.config import _get_raw_config
from hindsight_api.engine.retain.fact_extraction import extract_facts_from_text
from tests.llm_judge import assert_meets_criteria

pytestmark = pytest.mark.hs_llm_core


def _session(user: str, assistant: str) -> str:
    return json.dumps(
        [
            {"role": "user", "content": f"User: {user}"},
            {"role": "assistant", "content": f"Assistant: {assistant}"},
        ]
    )


async def _facts_summary(text: str, context: str) -> str:
    facts, _, _ = await extract_facts_from_text(
        text=text,
        event_date=datetime(2026, 12, 1),
        llm_config=LLMConfig.from_env(),
        agent_name=None,
        context=context,
        config=_get_raw_config(),
    )
    assert facts, "Should extract at least one fact"
    return "\n".join(f"- [{f.fact_type}] {f.fact}" for f in facts)


@pytest.mark.asyncio
async def test_assistant_claim_is_credited_to_the_assistant():
    summary = await _facts_summary(
        _session(
            "Deploy only on Tuesdays.",
            "Noted. Your staging server runs Ubuntu 22.04, so I'll pin the base image to it.",
        ),
        context="conversation between Hermes Agent and the User",
    )
    await assert_meets_criteria(
        response=summary,
        criteria=(
            "The deploy-only-on-Tuesdays rule is credited to the user. The fact about the staging "
            "server running Ubuntu 22.04 says the assistant (or Hermes Agent) said or assumed it; it "
            "is NOT stated as plain fact and NOT credited to the user."
        ),
        context=(
            "The user only said to deploy on Tuesdays. The assistant, unprompted, claimed the staging "
            "server runs Ubuntu 22.04; the user never confirmed it. Each fact is '- [fact_type] text'."
        ),
    )


@pytest.mark.asyncio
async def test_speakers_named_in_context_are_named_in_facts():
    summary = await _facts_summary(
        _session(
            "Never force-push to main.",
            "Noted. Your CI runs on GitHub Actions, so I'll add a branch protection rule there.",
        ),
        context=(
            "conversation between Paul (the user) and Claude Code (the coding agent): user turns are "
            "Paul's words, assistant turns are Claude Code's."
        ),
    )
    await assert_meets_criteria(
        response=summary,
        criteria=(
            "The never-force-push-to-main rule is credited to Paul by name, and the claim that CI runs "
            "on GitHub Actions is credited to Claude Code by name, in the fact text itself."
        ),
        context=(
            "The Context names the user Paul and the agent Claude Code. Paul gave the rule; Claude Code "
            "made the GitHub Actions claim. Each fact is '- [fact_type] text'."
        ),
    )
