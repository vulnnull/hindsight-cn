"""End-to-end: drive the provider against a live Hindsight server.

Exercises the real Agent Framework hooks + the real Hindsight client (no LLM
agent needed). Gated behind HINDSIGHT_API_URL and marked requires_real_llm, so
it is excluded from the deterministic PR-CI bucket.
"""

import asyncio
import os
import uuid

import pytest
from agent_framework import AgentSession
from conftest import session_context

from hindsight_agent_framework import HindsightProvider

pytestmark = pytest.mark.requires_real_llm

API_URL = os.environ.get("HINDSIGHT_API_URL")


@pytest.mark.asyncio
async def test_retain_then_recall_roundtrip():
    if not API_URL:
        pytest.skip("HINDSIGHT_API_URL not set")

    bank_id = f"af-e2e-{uuid.uuid4().hex[:8]}"
    provider = HindsightProvider(
        bank_id=bank_id,
        hindsight_api_url=API_URL,
        api_key=os.environ.get("HINDSIGHT_API_KEY"),
    )

    # Turn 1 — retain a clear, recallable fact.
    ctx1 = session_context(
        input_texts=("Remember that my favorite programming language is Haskell.",),
        response_text="Got it — I'll remember you prefer Haskell.",
    )
    await provider.after_run(agent=None, session=None, context=ctx1, state={})

    # Turn 2 — recall should surface it (allow time for server-side extraction).
    found = False
    for _ in range(20):
        ctx2 = session_context(input_texts=("What programming language do I like?",))
        await provider.before_run(agent=None, session=None, context=ctx2, state={})
        if any("haskell" in instr.lower() for instr in ctx2.instructions):
            found = True
            break
        await asyncio.sleep(3)

    assert found, "retained memory was not recalled within the timeout"


def _provider(bank, **kwargs) -> HindsightProvider:
    return HindsightProvider(
        bank_id=bank,
        hindsight_api_url=API_URL,
        api_key=os.environ.get("HINDSIGHT_API_KEY"),
        **kwargs,
    )


async def _recall_instructions(provider, query, *, session=None, state=None, attempts=20, expect=None):
    """Run before_run until the recalled block mentions ``expect`` (or give up)."""
    ctx = None
    for _ in range(attempts):
        ctx = session_context(input_texts=(query,))
        await provider.before_run(agent=None, session=session, context=ctx, state=state or {})
        if expect and any(expect in i.lower() for i in ctx.instructions):
            return ctx
        await asyncio.sleep(3)
    return ctx


def _documents(bank_id):
    """List a bank's documents straight from the REST API (the SDK has no list call)."""
    import json
    import urllib.request

    req = urllib.request.Request(f"{API_URL}/v1/default/banks/{bank_id}/documents")
    key = os.environ.get("HINDSIGHT_API_KEY")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - test-only, URL from env
        return json.load(resp).get("items", [])


@pytest.mark.asyncio
async def test_per_user_banks_are_isolated():
    if not API_URL:
        pytest.skip("HINDSIGHT_API_URL not set")

    suffix = uuid.uuid4().hex[:8]
    provider = HindsightProvider(
        bank_id=lambda session, state: f"af-e2e-{state['user']}-{suffix}",
        hindsight_api_url=API_URL,
        api_key=os.environ.get("HINDSIGHT_API_KEY"),
    )
    alice, bob = {"user": "alice"}, {"user": "bob"}

    ctx = session_context(
        input_texts=("My secret codename is Zanzibar.",), response_text="Noted, your codename is Zanzibar."
    )
    await provider.after_run(agent=None, session=None, context=ctx, state=alice)

    found = await _recall_instructions(provider, "What is my codename?", state=alice, expect="zanzibar")
    assert any("zanzibar" in i.lower() for i in found.instructions)

    other = session_context(input_texts=("What is my codename?",))
    await provider.before_run(agent=None, session=None, context=other, state=bob)
    assert not any("zanzibar" in i.lower() for i in other.instructions)


@pytest.mark.asyncio
async def test_replaying_a_turn_does_not_duplicate_the_document():
    if not API_URL:
        pytest.skip("HINDSIGHT_API_URL not set")

    bank_id = f"af-e2e-doc-{uuid.uuid4().hex[:8]}"
    provider = _provider(bank_id, retain_async=False)
    session = AgentSession(session_id="e2e-session")
    for _ in range(2):  # the same turn delivered twice (a retry)
        ctx = session_context(input_texts=("I deploy on Fridays.",), response_text="Got it, Fridays.")
        await provider.after_run(agent=None, session=session, context=ctx, state={})

    docs = _documents(bank_id)
    assert len(docs) == 1, docs
    assert docs[0]["id"].startswith("agent-framework-")


@pytest.mark.asyncio
async def test_memory_tools_round_trip():
    if not API_URL:
        pytest.skip("HINDSIGHT_API_URL not set")

    bank_id = f"af-e2e-tools-{uuid.uuid4().hex[:8]}"
    provider = _provider(bank_id, enable_tools=True, retain_async=False)
    ctx = session_context()
    await provider.before_run(agent=None, session=None, context=ctx, state={})
    tools = {t.name: t for t in ctx.tools}

    saved = await tools["hindsight_retain"].invoke(content="The staging database is called Marigold.")
    assert "Saved" in "".join(c.text or "" for c in saved)

    found = ""
    for _ in range(20):
        out = await tools["hindsight_recall"].invoke(query="What is the staging database called?")
        found = "".join(c.text or "" for c in out)
        if "marigold" in found.lower():
            break
        await asyncio.sleep(3)
    assert "marigold" in found.lower()
