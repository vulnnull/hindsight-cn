"""``max_llm_calls``: a hard cap on a reflect's LLM calls (a session check passes 3).

With 3, the search query, one follow-up search and the answer. With 2, the search query and the
answer: no follow-up round, so no sufficiency verdict. No path past the cap (a re-ask, a retry, the
standalone synthesis, the length rewrite) makes one more call.
"""

from unittest.mock import AsyncMock

import pytest

from hindsight_api.engine.reflect.agent import ReflectLLMCallLimitError, run_reflect_agent
from hindsight_api.engine.response_models import LLMCallResult, LLMToolCall, LLMToolCallResult, TokenUsage


def _done(answer: str) -> LLMToolCallResult:
    return LLMToolCallResult(
        tool_calls=[LLMToolCall(id="d", name="done", arguments={"answer": answer, "memory_ids": ["mem-1"]})],
        finish_reason="tool_calls",
    )


class _CountingLLM:
    """Every LLM call reflect makes lands here: ``call`` (tool-less) or ``call_with_tools``."""

    provider = "mock"
    model = "mock"

    def __init__(self, tool_replies: list[object], text: str = "Alice home address") -> None:
        self.tool_replies = tool_replies
        self.text = text
        self.calls: list[str] = []

    async def call(self, *, messages, **_):
        self.calls.append("call")
        return LLMCallResult(content=self.text, usage=TokenUsage(input_tokens=3, output_tokens=2))

    async def call_with_tools(self, **_):
        self.calls.append("call_with_tools")
        reply = self.tool_replies.pop(0) if self.tool_replies else _done("A")
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _functions() -> dict[str, AsyncMock]:
    return {
        "search_mental_models_fn": AsyncMock(return_value={"mental_models": []}),
        "read_mental_models_fn": AsyncMock(return_value={"mental_models": []}),
        "search_observations_fn": AsyncMock(return_value={"observations": [{"id": "obs-1", "text": "o"}]}),
        "recall_fn": AsyncMock(return_value={"memories": [{"id": "mem-1", "text": "m"}]}),
        "expand_fn": AsyncMock(return_value={"memories": []}),
    }


async def _reflect(
    llm: _CountingLLM, sufficient: AsyncMock, prune: AsyncMock | None = None, max_llm_calls: int = 2, **kwargs
):
    return await run_reflect_agent(
        llm_config=llm,
        bank_id="b",
        query="where does Alice live?",
        bank_profile={"name": "T", "mission": "M"},
        budget="low",
        max_iterations=5,
        evidence_is_sufficient_fn=sufficient,
        prune_evidence_fn=prune,
        max_llm_calls=max_llm_calls,
        **_functions(),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_two_calls_write_the_query_and_the_answer_and_nothing_else():
    """A "not enough" verdict would buy a follow-up round: under the cap it is never asked."""
    llm = _CountingLLM([_done("A")])
    sufficient = AsyncMock(return_value=False)
    prune = AsyncMock(side_effect=lambda q, texts: [1.0] * len(texts))

    result = await _reflect(llm, sufficient, prune)

    assert result.text == "A"
    assert llm.calls == ["call", "call_with_tools"]
    assert sufficient.await_count == 0, "no follow-up can happen, so the verdict is not spent"
    assert prune.await_count == 1, "the found evidence is still pruned"
    assert [c.scope for c in result.llm_trace] == ["round_query", "decision_prune", "closing_done"]
    assert [(c.input_tokens, c.output_tokens) for c in result.llm_trace if c.scope == "round_query"] == [(3, 2)]


@pytest.mark.asyncio
async def test_two_calls_with_an_empty_answer_abstain_instead_of_asking_again():
    llm = _CountingLLM([_done("")])

    result = await _reflect(llm, AsyncMock(return_value=True), abstain=True)

    assert result.abstained and result.text == ""
    assert llm.calls == ["call", "call_with_tools"]


@pytest.mark.asyncio
async def test_a_failed_closing_call_fails_the_run_instead_of_a_third_call():
    """Uncapped, a failed closing call falls back to the standalone synthesis prompt."""
    llm = _CountingLLM([RuntimeError("provider down")])

    with pytest.raises(ReflectLLMCallLimitError):
        await _reflect(llm, AsyncMock(return_value=True))

    assert llm.calls == ["call", "call_with_tools"]


@pytest.mark.asyncio
async def test_an_answer_over_the_length_budget_is_kept_not_rewritten_when_out_of_calls():
    llm = _CountingLLM([_done("word " * 400)])

    result = await _reflect(llm, AsyncMock(return_value=True), max_tokens=50)

    assert result.text.startswith("word word")
    assert llm.calls == ["call", "call_with_tools"]


@pytest.mark.asyncio
async def test_agent_turns_are_capped_too_a_retry_spends_the_answers_call():
    """Without a decision model the first turn names a search. Uncapped, a failed turn is retried and
    the closing call answers (3 calls); capped, the retry is the second call and there is no third."""
    search = LLMToolCallResult(
        tool_calls=[LLMToolCall(id="s", name="search_observations", arguments={"query": "Alice"})],
        finish_reason="tool_calls",
    )
    llm = _CountingLLM([RuntimeError("rate limited"), search])

    with pytest.raises(ReflectLLMCallLimitError):
        await run_reflect_agent(
            llm_config=llm,
            bank_id="b",
            query="where does Alice live?",
            bank_profile={"name": "T", "mission": "M"},
            max_iterations=5,
            max_llm_calls=2,
            **_functions(),
        )

    assert llm.calls == ["call_with_tools", "call_with_tools"]


@pytest.mark.asyncio
async def test_a_session_checks_three_calls_buy_one_follow_up_search():
    """The cap a session check ships with: "not enough" after the first round buys one follow-up
    search, asked once; the last iteration answers without asking again."""
    llm = _CountingLLM(
        [
            LLMToolCallResult(
                tool_calls=[LLMToolCall(id="r", name="recall", arguments={"query": "Alice address"})],
                finish_reason="tool_calls",
            ),
            _done("A"),
        ]
    )
    sufficient = AsyncMock(return_value=False)
    prune = AsyncMock(side_effect=lambda q, texts: [1.0] * len(texts))

    result = await _reflect(llm, sufficient, prune, max_llm_calls=3)

    assert result.text == "A"
    assert llm.calls == ["call", "call_with_tools", "call_with_tools"]
    assert sufficient.await_count == 1
