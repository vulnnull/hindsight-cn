from hindsight_api.config import LLMStrategyConfig
from hindsight_api.engine.multi_llm import MultiLLMProvider
from hindsight_api.engine.reflect.agent import _closing_done_usable
from hindsight_api.engine.reflect.delta_ops import request_delta_operations
from hindsight_api.engine.reflect.structured_doc import Block, Section, StructuredDocument
from hindsight_api.engine.response_models import LLMCallResult, LLMToolCall, LLMToolCallResult

DOC = StructuredDocument(sections=[Section(id="prefs", heading="Preferences", blocks=[Block(id="b1", text="x")])])
BAD = '{"operations": [{"op": "append_block", "section_id": "gone", "text": "ok"}]}'  # unknown section
GOOD = '{"operations": [{"op": "append_block", "section_id": "prefs", "text": "ok"}]}'


class Member:
    provider, model, _provider_impl = "scripted", "scripted-model", object()

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def call(self, *, messages, scope, **kwargs):
        self.calls.append(messages)
        return LLMCallResult(content=self.replies[len(self.calls) - 1])

    async def call_with_tools(self, *, messages, tools, **kwargs):
        self.calls.append(messages)
        return self.replies[len(self.calls) - 1]


async def test_unusable_delta_reply_goes_to_next_chain_member():
    first, second = Member(BAD, BAD), Member(GOOD)
    chain = MultiLLMProvider([first, second], LLMStrategyConfig(mode="failover"))

    ops = await request_delta_operations(chain, system_prompt="sys", user_prompt="usr", scope="test", document=DOC)

    assert ops.operations[0].section_id == "prefs"
    assert len(first.calls) == 1
    assert len(second.calls) == 1


async def test_every_member_refusing_still_gets_the_correction_reask():
    first, second = Member(BAD, GOOD), Member(BAD, BAD)
    chain = MultiLLMProvider([first, second], LLMStrategyConfig(mode="failover"))

    ops = await request_delta_operations(chain, system_prompt="sys", user_prompt="usr", scope="test", document=DOC)

    assert ops.operations[0].section_id == "prefs"
    assert len(first.calls) == 2  # first ask, then the correction re-ask


def _done(arguments: dict) -> LLMToolCallResult:
    return LLMToolCallResult(tool_calls=[LLMToolCall(id="c1", name="done", arguments=arguments)], finish_reason="stop")


async def test_undecodable_closing_done_goes_to_next_chain_member():
    bad, good = _done({"_raw": "not json"}), _done({"markdown": "# Page\n\ntext"})
    first, second = Member(bad), Member(good)
    chain = MultiLLMProvider([first, second], LLMStrategyConfig(mode="failover"))

    reply = await chain.call_with_tools(
        messages=[], tools=[], accept_reply=lambda r: _closing_done_usable(r, as_document=True)
    )

    assert reply is good
    assert len(second.calls) == 1


def test_closing_done_usable():
    assert _closing_done_usable(_done({"markdown": "# P\n\nx"}), as_document=True)
    assert not _closing_done_usable(_done({"_raw": "not json"}), as_document=True)
    assert not _closing_done_usable(_done({"answer_found": True}), as_document=True)
    assert not _closing_done_usable(LLMToolCallResult(content="prose"), as_document=True)
