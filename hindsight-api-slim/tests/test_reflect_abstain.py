"""Reflect that may answer nothing (``abstain``).

A memory watcher beside a coding agent asks reflect, at every step the agent takes, whether
memory has something the agent must hear. ``abstain`` is only that permission: reflect retrieves
and reasons as it always does, and its answer is empty when the closing ``done`` says nothing was
found. These tests pin the mechanics with a scripted provider; whether the decisions hold up is
the evals' job.
"""

from unittest.mock import AsyncMock

import pytest

from hindsight_api.engine.reflect.agent import ReflectNoAnswerError, run_reflect_agent
from hindsight_api.engine.response_models import LLMCallResult, LLMToolCall, LLMToolCallResult, TokenUsage
from tests.reflect_script import closing_echo


class _ScriptedProvider:
    """Answers ``call_with_tools`` from a script; records every call and what the closing call read."""

    def __init__(self, scripted: list[LLMToolCallResult]):
        self._reply = closing_echo(scripted)
        self.tool_choices: list[str] = []
        self.first_user_prompt = ""

    async def call_with_tools(self, *, tool_choice, messages, **_):
        self.tool_choices.append(tool_choice.function_name or tool_choice.mode.value)
        self.first_user_prompt = self.first_user_prompt or messages[1]["content"]
        return self._reply(tool_choice=tool_choice)

    async def call(self, *, messages, **_):
        """The round's query rewrite and any other plain call: echo the prompt."""
        return LLMCallResult(content=messages[-1]["content"], usage=TokenUsage(input_tokens=1, output_tokens=1))


def _done(answer: str, found: bool = True) -> LLMToolCallResult:
    return LLMToolCallResult(
        tool_calls=[
            LLMToolCall(id="d", name="done", arguments={"answer": answer, "answer_found": found, "observation_ids": []})
        ],
        finish_reason="tool_calls",
    )


def _observations() -> AsyncMock:
    return AsyncMock(
        return_value={
            "observations": [
                {"id": "obs-rule", "text": "memory suffixes are binary: K=1024"},
                {"id": "obs-ci", "text": "CI runs on GitHub Actions"},
            ]
        }
    )


async def _reflect(provider, *, sufficient=None, **kwargs):
    return await run_reflect_agent(
        llm_config=provider,
        bank_id="b",
        query="Does my change go against a recorded decision?",
        bank_profile={"name": "T", "mission": ""},
        search_mental_models_fn=AsyncMock(return_value={"mental_models": []}),
        read_mental_models_fn=AsyncMock(return_value={"mental_models": []}),
        search_observations_fn=_observations(),
        recall_fn=AsyncMock(return_value={"memories": []}),
        expand_fn=AsyncMock(return_value={"memories": []}),
        has_mental_models=False,
        include_observations=True,
        include_recall=False,
        budget="low",
        max_iterations=4,
        evidence_is_sufficient_fn=sufficient or AsyncMock(return_value=True),
        prune_evidence_fn=AsyncMock(side_effect=lambda q, texts: [1.0 - i / 10 for i in range(len(texts))]),
        abstain=True,
        **kwargs,
    )


@pytest.mark.asyncio
async def test_a_done_reporting_nothing_found_returns_empty_instead_of_text():
    """Abstention is judged at the end: a closing ``done`` that found nothing is silence, not prose."""
    provider = _ScriptedProvider([_done("Nothing conflicts: your change follows the decision.", found=False)])

    result = await _reflect(provider, sufficient=AsyncMock(return_value=True))

    assert result.abstained and result.text == ""


@pytest.mark.asyncio
async def test_not_enough_searches_on_instead_of_abstaining():
    """A first round judged not enough is followed up, as in any reflect: abstaining there missed
    decisions a second search would have found (the session watcher's one-round thoughts)."""
    provider = _ScriptedProvider([_done("Suffixes are binary: K=1024 (decided in #12).")])

    result = await _reflect(provider, sufficient=AsyncMock(return_value=False))

    assert provider.tool_choices, "the loop went on to an LLM turn"
    assert not result.abstained and "K=1024" in result.text


@pytest.mark.asyncio
async def test_an_answer_is_returned_as_any_reflect_answer():
    provider = _ScriptedProvider([_done("Suffixes are binary: K=1024 (decided in #12).")])

    result = await _reflect(provider, sufficient=AsyncMock(return_value=True))

    assert not result.abstained and "K=1024" in result.text


@pytest.mark.asyncio
async def test_an_empty_done_with_abstain_is_silence():
    provider = _ScriptedProvider([_done("")])

    result = await _reflect(provider, sufficient=AsyncMock(return_value=True))

    assert result.abstained and result.text == ""


@pytest.mark.asyncio
async def test_abstain_tells_the_model_it_may_answer_nothing():
    provider = _ScriptedProvider([_done("x")])

    await _reflect(provider, sufficient=AsyncMock(return_value=False))

    assert "answer nothing" in provider.first_user_prompt


@pytest.mark.asyncio
async def test_an_empty_done_without_abstain_still_fails():
    """The pre-existing contract (#2959): an answer that is not there is an error unless asked for."""
    provider = _ScriptedProvider([_done("")])
    with pytest.raises(ReflectNoAnswerError):
        await run_reflect_agent(
            llm_config=provider,
            bank_id="b",
            query="q",
            bank_profile={"name": "T", "mission": ""},
            search_mental_models_fn=AsyncMock(return_value={"mental_models": []}),
            read_mental_models_fn=AsyncMock(return_value={"mental_models": []}),
            search_observations_fn=_observations(),
            recall_fn=AsyncMock(return_value={"memories": []}),
            expand_fn=AsyncMock(return_value={"memories": []}),
            has_mental_models=False,
            include_recall=False,
            budget="low",
            max_iterations=3,
            evidence_is_sufficient_fn=AsyncMock(return_value=True),
        )
