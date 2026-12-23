"""Per-user banks, stable document ids, async retain, session tags and memory tools.

Like test_provider.py these use the real Agent Framework base classes; only the
Hindsight client is mocked.
"""

import inspect
import logging
import re
import types
from pathlib import Path

import pytest
from agent_framework import Agent, AgentSession, BaseChatClient, ChatResponse, Message
from conftest import fake_client, session_context

from hindsight_agent_framework import HindsightProvider

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def _session(session_id="sess-1") -> AgentSession:
    return AgentSession(session_id=session_id)


# ── bank resolution ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_bank_resolver_used_for_recall_and_retain():
    client = fake_client("m")
    provider = HindsightProvider(
        bank_id=lambda session, state: f"user-{state['user_id']}",
        client=client,
    )
    state = {"user_id": "42"}
    ctx = session_context(response_text="ok")

    await provider.before_run(agent=None, session=None, context=ctx, state=state)
    await provider.after_run(agent=None, session=None, context=ctx, state=state)

    assert client.arecall.await_args.kwargs["bank_id"] == "user-42"
    assert client.aretain.await_args.kwargs["bank_id"] == "user-42"
    assert provider.bank_id is None


@pytest.mark.asyncio
async def test_bank_resolver_can_use_the_session():
    client = fake_client("m")
    provider = HindsightProvider(bank_id=lambda session, state: f"chat-{session.session_id}", client=client)
    ctx = session_context()
    await provider.before_run(agent=None, session=_session("abc"), context=ctx, state={})
    assert client.arecall.await_args.kwargs["bank_id"] == "chat-abc"


@pytest.mark.asyncio
async def test_bad_resolver_never_blocks_the_agent():
    client = fake_client("m")

    def boom(session, state):
        raise KeyError("user_id")

    provider = HindsightProvider(bank_id=boom, client=client)
    ctx = session_context(response_text="ok")
    await provider.before_run(agent=None, session=None, context=ctx, state={})
    await provider.after_run(agent=None, session=None, context=ctx, state={})
    client.arecall.assert_not_awaited()
    client.aretain.assert_not_awaited()


@pytest.mark.asyncio
async def test_mission_applied_once_per_bank():
    client = fake_client("m")
    provider = HindsightProvider(bank_id=lambda s, st: st["b"], client=client, mission="Remember prefs")
    for bank in ("a", "a", "b"):
        await provider.before_run(agent=None, session=None, context=session_context(), state={"b": bank})
    assert [c.kwargs["bank_id"] for c in client.acreate_bank.await_args_list] == ["a", "b"]


# ── retain options ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_retain_is_async_by_default_and_can_be_made_sync():
    client = fake_client()
    ctx = session_context(response_text="a")
    await HindsightProvider(bank_id="b", client=client).after_run(agent=None, session=None, context=ctx, state={})
    assert client.aretain.await_args.kwargs["retain_async"] is True

    await HindsightProvider(bank_id="b", client=client, retain_async=False).after_run(
        agent=None, session=None, context=ctx, state={}
    )
    assert client.aretain.await_args.kwargs["retain_async"] is False


@pytest.mark.asyncio
async def test_document_id_is_stable_per_turn_and_differs_between_turns():
    client = fake_client()
    provider = HindsightProvider(bank_id="b", client=client)
    session = _session("s1")

    async def retain(text, sess=session):
        await provider.after_run(
            agent=None, session=sess, context=session_context(input_texts=(text,), response_text="r"), state={}
        )
        return client.aretain.await_args.kwargs["document_id"]

    first = await retain("I like tea")
    again = await retain("I like tea")  # a retry/replay of the same turn
    other = await retain("I like coffee")
    other_session = await retain("I like tea", sess=_session("s2"))

    assert first == again
    assert first != other
    assert first != other_session
    assert first.startswith("agent-framework-")


@pytest.mark.asyncio
async def test_session_tag_is_opt_in_and_merged_with_tags():
    client = fake_client()
    ctx = session_context(response_text="a")

    await HindsightProvider(bank_id="b", client=client, tags=["app"]).after_run(
        agent=None, session=_session("s9"), context=ctx, state={}
    )
    assert client.aretain.await_args.kwargs["tags"] == ["app"]

    await HindsightProvider(bank_id="b", client=client, tags=["app"], session_tag=True).after_run(
        agent=None, session=_session("s9"), context=ctx, state={}
    )
    assert client.aretain.await_args.kwargs["tags"] == ["app", "session:s9"]


# ── memory tools ─────────────────────────────────────────────────────────────


def _text(result) -> str:
    """Tool results come back as a list of Content blocks (or a plain string)."""
    if isinstance(result, str):
        return result
    return "".join(getattr(c, "text", None) or "" for c in result)


def _tools_by_name(ctx):
    return {t.name: t for t in ctx.tools}


@pytest.mark.asyncio
async def test_tools_off_by_default():
    provider = HindsightProvider(bank_id="b", client=fake_client())
    ctx = session_context()
    await provider.before_run(agent=None, session=None, context=ctx, state={})
    assert ctx.tools == []


@pytest.mark.asyncio
async def test_tools_registered_and_bound_to_the_runs_bank():
    client = fake_client("fact one", "fact two")
    provider = HindsightProvider(bank_id=lambda s, st: "user-7", client=client, enable_tools=True, tags=["t"])
    ctx = session_context()
    await provider.before_run(agent=None, session=None, context=ctx, state={})

    tools = _tools_by_name(ctx)
    assert set(tools) == {"hindsight_retain", "hindsight_recall", "hindsight_reflect"}

    assert _text(await tools["hindsight_retain"].invoke(content="my cat is Miso")) == "Saved to memory."
    assert client.aretain.await_args.kwargs["bank_id"] == "user-7"
    assert client.aretain.await_args.kwargs["content"] == "my cat is Miso"

    recalled = _text(await tools["hindsight_recall"].invoke(query="pets"))
    assert "- fact one" in recalled and "- fact two" in recalled
    assert client.arecall.await_args.kwargs["bank_id"] == "user-7"

    reflected = _text(await tools["hindsight_reflect"].invoke(query="what do I like?"))
    assert "reflected answer" in reflected
    assert client.areflect.await_args.kwargs["bank_id"] == "user-7"


@pytest.mark.asyncio
async def test_recall_tool_with_no_results():
    provider = HindsightProvider(bank_id="b", client=fake_client(), enable_tools=True)
    ctx = session_context()
    await provider.before_run(agent=None, session=None, context=ctx, state={})
    out = _text(await _tools_by_name(ctx)["hindsight_recall"].invoke(query="x"))
    assert "No relevant memories" in out


# ── through a real Agent ─────────────────────────────────────────────────────


class _RecordingChatClient(BaseChatClient):
    """Chat client that records what the agent sends it and answers 'noted'."""

    def __init__(self):
        super().__init__()
        self.seen: list[dict] = []

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        self.seen.append({"messages": list(messages), "options": dict(options)})

        async def _respond():
            return ChatResponse(messages=[Message(role="assistant", contents=["noted"])])

        return _respond()


@pytest.mark.asyncio
async def test_agent_run_recalls_then_retains_through_the_real_pipeline():
    hindsight = fake_client("User prefers vegetarian food")
    provider = HindsightProvider(bank_id="user-1", client=hindsight, enable_tools=True)
    chat = _RecordingChatClient()
    agent = Agent(client=chat, instructions="Be brief.", context_providers=[provider])

    session = agent.create_session()
    result = await agent.run("Suggest a recipe", session=session)

    assert "noted" in result.text
    # Recall ran before the model call, and its memory reached the model.
    hindsight.arecall.assert_awaited_once()
    sent = chat.seen[0]
    sent_text = "\n".join(m.text or "" for m in sent["messages"]) + str(sent["options"].get("instructions", ""))
    assert "User prefers vegetarian food" in sent_text
    # The three memory tools were offered to the model.
    offered = {getattr(t, "name", None) for t in (sent["options"].get("tools") or [])}
    assert {"hindsight_retain", "hindsight_recall", "hindsight_reflect"} <= offered
    # Retain ran after the response, with a stable per-turn document id for this session.
    hindsight.aretain.assert_awaited_once()
    kwargs = hindsight.aretain.await_args.kwargs
    assert kwargs["bank_id"] == "user-1"
    assert "Suggest a recipe" in kwargs["content"] and "noted" in kwargs["content"]
    assert kwargs["document_id"].startswith("agent-framework-")
    assert "User prefers vegetarian food" not in kwargs["content"]


# ── client floor ─────────────────────────────────────────────────────────────


def _declared_client_floor() -> tuple[int, ...]:
    match = re.search(r'"hindsight-client>=([0-9.]+)', PYPROJECT.read_text())
    assert match, "pyproject.toml must declare a hindsight-client floor"
    return tuple(int(part) for part in match.group(1).split("."))


def test_declared_client_floor_has_retain_async():
    """``aretain(retain_async=...)`` first shipped in hindsight-client 0.6.0.

    On older clients every retain raised TypeError, which after_run swallowed, so
    nothing was stored and nothing was logged. The floor must stay at or above it.
    """
    assert _declared_client_floor() >= (0, 6, 0)


def test_installed_client_accepts_every_retain_argument_the_provider_sends():
    from hindsight_client import Hindsight

    accepted = set(inspect.signature(Hindsight.aretain).parameters)
    assert {"bank_id", "content", "context", "document_id", "metadata", "tags", "retain_async"} <= accepted


# ── failures are visible ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_retain_failure_is_logged_as_a_warning_and_does_not_raise(caplog):
    client = fake_client()
    client.aretain.side_effect = TypeError("aretain() got an unexpected keyword argument 'retain_async'")
    provider = HindsightProvider(bank_id="b", client=client)
    ctx = session_context(response_text="ok")

    with caplog.at_level(logging.WARNING, logger="hindsight_agent_framework.provider"):
        await provider.after_run(agent=None, session=_session(), context=ctx, state={})

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "retain failed" in warnings[0].getMessage()
    assert "retain_async" in warnings[0].getMessage()


@pytest.mark.asyncio
async def test_retain_tool_honors_session_tag():
    client = fake_client()
    provider = HindsightProvider(bank_id="b", client=client, enable_tools=True, session_tag=True, tags=["app"])
    ctx = session_context()
    await provider.before_run(agent=None, session=_session("s5"), context=ctx, state={})

    await _tools_by_name(ctx)["hindsight_retain"].invoke(content="note")
    assert client.aretain.await_args.kwargs["tags"] == ["app", "session:s5"]

    # Off by default: the tool adds no session tag.
    client2 = fake_client()
    plain = HindsightProvider(bank_id="b", client=client2, enable_tools=True, tags=["app"])
    ctx2 = session_context()
    await plain.before_run(agent=None, session=_session("s5"), context=ctx2, state={})
    await _tools_by_name(ctx2)["hindsight_retain"].invoke(content="note")
    assert client2.aretain.await_args.kwargs["tags"] == ["app"]
