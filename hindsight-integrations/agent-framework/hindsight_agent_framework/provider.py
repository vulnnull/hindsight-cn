"""Hindsight memory for Microsoft Agent Framework via a ContextProvider.

A ``HindsightProvider`` plugs into a Microsoft Agent Framework agent through the
context-provider hooks. Before each run it recalls relevant memories from
Hindsight and injects them into the agent's instructions; after each run it
retains the conversation so future runs build on it. No MCP, no tools the model
must remember to call — memory happens automatically each turn. Optional memory
tools (``enable_tools=True``), a per-run bank (``bank_id`` as a callable) and
stable per-turn document ids are covered in the README.

    from agent_framework.openai import OpenAIChatClient
    from hindsight_agent_framework import HindsightProvider

    agent = OpenAIChatClient().as_agent(
        name="assistant",
        instructions="You are a helpful assistant.",
        context_providers=[HindsightProvider(bank_id="user-123")],
    )

API note: Agent Framework's ``ContextProvider`` API has changed across releases
(``invoking``/``invoked`` → ``before_run``/``after_run``). This targets the
1.x ``before_run``/``after_run`` + ``SessionContext`` contract; the tests
subclass the real base class so any drift fails loudly.
"""

import hashlib
import logging
from typing import Annotated, Any, Callable, Optional, Union

from agent_framework import AgentSession, ContextProvider, Message, SessionContext, tool
from hindsight_client import Hindsight

from ._client import resolve_client
from .config import get_config

logger = logging.getLogger(__name__)

# Heading for the recalled-memory block injected into the agent's instructions.
MEMORY_PROMPT = "## Memories\nConsider the following memories when responding. Ignore any that are not relevant:"

# A bank can be fixed (a string) or chosen per run from the session and its state,
# e.g. ``lambda session, state: f"user-{state['user_id']}"``.
BankResolver = Callable[[Optional[AgentSession], dict[str, Any]], str]


def _role_of(message: Message) -> str:
    """Return a message's role as a plain lowercase string (enum or str)."""
    role = getattr(message, "role", "")
    role = getattr(role, "value", role)  # tolerate an enum or a plain string
    return str(role).lower()


class HindsightProvider(ContextProvider):
    """Automatic long-term memory for Agent Framework agents via Hindsight."""

    def __init__(
        self,
        bank_id: Union[str, BankResolver],
        *,
        client: Optional[Hindsight] = None,
        hindsight_api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        budget: Optional[str] = None,
        max_tokens: Optional[int] = None,
        context: Optional[str] = None,
        tags: Optional[list[str]] = None,
        recall_tags: Optional[list[str]] = None,
        recall_tags_match: Optional[str] = None,
        mission: Optional[str] = None,
        auto_recall: bool = True,
        auto_retain: bool = True,
        retain_async: bool = True,
        session_tag: bool = False,
        enable_tools: bool = False,
        source_id: str = "hindsight",
    ) -> None:
        """Create a Hindsight context provider.

        Args:
            bank_id: Hindsight memory bank for this agent/user/session. Pass a
                string for one fixed bank, or a callable ``(session, state) -> str``
                to pick the bank per run (one bank per user, say).
            client: Pre-built Hindsight client (else resolved from url/key/env).
            hindsight_api_url: Hindsight API URL (default: cloud).
            api_key: API key (falls back to the HINDSIGHT_API_KEY env var).
            budget: Recall budget (low/mid/high).
            max_tokens: Max tokens of recalled memories to inject.
            context: Source label for retained memories.
            tags: Tags applied to retained memories.
            recall_tags: Tags to filter recall.
            recall_tags_match: Tag match mode (any/all/any_strict/all_strict).
            mission: Bank mission; creates the bank on first use if set.
            auto_recall: Inject recalled memories before each run.
            auto_retain: Retain the conversation after each run.
            retain_async: Queue retains on the server and return at once instead
                of waiting for fact extraction (default on, so a run never waits
                on retain).
            session_tag: Also tag retained memories ``session:<session_id>``.
            enable_tools: Also give the agent ``hindsight_retain``,
                ``hindsight_recall`` and ``hindsight_reflect`` tools.
            source_id: Provider source id used to tag injected context.
        """
        super().__init__(source_id)
        cfg = get_config()
        if callable(bank_id):
            self._bank_resolver: Optional[BankResolver] = bank_id
            self.bank_id: Optional[str] = None
        else:
            self._bank_resolver = None
            self.bank_id = bank_id
        self._client = resolve_client(client, hindsight_api_url, api_key)
        self._budget = budget or (cfg.budget if cfg else "mid")
        self._max_tokens = max_tokens or (cfg.max_tokens if cfg else 4096)
        self._context = context or (cfg.context if cfg else "agent-framework")
        self._tags = tags if tags is not None else (cfg.tags if cfg else None)
        self._recall_tags = recall_tags if recall_tags is not None else (cfg.recall_tags if cfg else None)
        self._recall_tags_match = recall_tags_match or (cfg.recall_tags_match if cfg else "any")
        self._mission = mission or (cfg.mission if cfg else None)
        self._auto_recall = auto_recall
        self._auto_retain = auto_retain
        self._retain_async = retain_async
        self._session_tag = session_tag
        self._enable_tools = enable_tools
        # Banks whose mission has been applied (about the bank, not a session).
        self._initialized_banks: set[str] = set()

    # ── Agent Framework ContextProvider hooks ────────────────────────────────

    async def before_run(
        self,
        *,
        agent: Any,
        session: AgentSession,
        context: SessionContext,
        state: dict[str, Any],
    ) -> None:
        """Recall relevant memories and inject them into the agent's context."""
        try:
            bank_id = self._resolve_bank(session, state)
        except Exception as e:
            logger.debug("Hindsight bank resolution failed: %s", e)
            return
        if self._enable_tools:
            context.extend_tools(self.source_id, self._build_tools(bank_id, getattr(session, "session_id", None)))
        if not self._auto_recall:
            return
        query = self._build_query(context)
        if not query:
            return
        try:
            await self._ensure_bank(bank_id)
            response = await self._client.arecall(
                bank_id=bank_id,
                query=query,
                budget=self._budget,
                max_tokens=self._max_tokens,
                tags=self._recall_tags,
                tags_match=self._recall_tags_match,
            )
        except Exception as e:
            # Never block the agent on a recall failure.
            logger.debug("Hindsight recall failed for bank %s: %s", bank_id, e)
            return

        memories = [r.text for r in (response.results or []) if getattr(r, "text", None)]
        if not memories:
            return
        block = MEMORY_PROMPT + "\n" + "\n".join(f"- {m}" for m in memories)
        context.extend_instructions(self.source_id, block)

    async def after_run(
        self,
        *,
        agent: Any,
        session: AgentSession,
        context: SessionContext,
        state: dict[str, Any],
    ) -> None:
        """Retain the run's user input and agent response into Hindsight."""
        if not self._auto_retain:
            return
        # Recalled memories are injected as *instructions*, not messages, so they
        # don't appear here; we also exclude our own source defensively to avoid
        # any retain feedback loop.
        messages = context.get_messages(
            include_input=True,
            include_response=True,
            exclude_sources={self.source_id},
        )
        content = self._format_transcript(messages)
        if not content.strip():
            return
        try:
            bank_id = self._resolve_bank(session, state)
            await self._ensure_bank(bank_id)
            session_id = getattr(session, "session_id", None)
            tags = self._retain_tags(session_id)
            await self._client.aretain(
                bank_id=bank_id,
                content=content,
                context=self._context,
                # Stable per turn: retrying or replaying the same turn replaces the
                # document instead of duplicating its memories.
                document_id=self._turn_document_id(session_id, content),
                metadata={"source": "agent-framework"},
                tags=tags,
                retain_async=self._retain_async,
            )
        except Exception as e:
            # Never fail the run, but don't hide that memory is not being saved.
            logger.warning("Hindsight retain failed (nothing was saved this turn): %s", e)

    # ── Helpers ──────────────────────────────────────────────────────────────

    def _build_query(self, context: SessionContext) -> str:
        """Compose a recall query from the run's user input messages."""
        messages = context.get_messages(include_input=True)
        texts = [m.text for m in messages if _role_of(m) == "user" and m.text]
        if not texts:
            texts = [m.text for m in messages if m.text]
        return "\n".join(texts).strip()

    def _format_transcript(self, messages: list[Message]) -> str:
        """Render messages as a ``[role]\\ntext`` transcript for retain."""
        blocks = []
        for m in messages:
            text = (m.text or "").strip()
            if text:
                blocks.append(f"[{_role_of(m)}]\n{text}")
        return "\n\n".join(blocks)

    def _resolve_bank(self, session: Optional[AgentSession], state: dict[str, Any]) -> str:
        """Return the bank for this run (fixed, or chosen by the resolver)."""
        if self._bank_resolver is None:
            return self.bank_id  # type: ignore[return-value]
        bank_id = self._bank_resolver(session, state)
        if not bank_id or not isinstance(bank_id, str):
            raise ValueError("bank_id resolver must return a non-empty string")
        return bank_id

    def _retain_tags(self, session_id: Optional[str]) -> Optional[list[str]]:
        """Tags for a retain: the configured tags, plus ``session:<id>`` if enabled."""
        tags = list(self._tags or [])
        if self._session_tag and session_id:
            tags.append(f"session:{session_id}")
        return tags or None

    @staticmethod
    def _turn_document_id(session_id: Optional[str], content: str) -> str:
        """A document id that is the same every time the same turn is retained."""
        digest = hashlib.sha256(f"{session_id or ''}\n{content}".encode()).hexdigest()[:24]
        return f"agent-framework-{digest}"

    async def _ensure_bank(self, bank_id: str) -> None:
        """Create the bank with its mission on first use (best effort)."""
        if bank_id in self._initialized_banks or not self._mission:
            return
        try:
            await self._client.acreate_bank(
                bank_id=bank_id,
                name=bank_id,
                mission=self._mission,
            )
        except Exception as e:
            logger.debug("Bank creation for %s: %s", bank_id, e)
        self._initialized_banks.add(bank_id)

    def _build_tools(self, bank_id: str, session_id: Optional[str] = None) -> list[Any]:
        """Memory tools bound to this run's bank."""

        @tool(name="hindsight_retain", description="Save something worth remembering to long-term memory.")
        async def hindsight_retain(content: Annotated[str, "The fact or note to remember."]) -> str:
            await self._ensure_bank(bank_id)
            await self._client.aretain(
                bank_id=bank_id,
                content=content,
                context=self._context,
                tags=self._retain_tags(session_id),
                retain_async=self._retain_async,
            )
            return "Saved to memory."

        @tool(name="hindsight_recall", description="Search long-term memory for facts relevant to a query.")
        async def hindsight_recall(query: Annotated[str, "What to look for."]) -> str:
            response = await self._client.arecall(
                bank_id=bank_id,
                query=query,
                budget=self._budget,
                max_tokens=self._max_tokens,
                tags=self._recall_tags,
                tags_match=self._recall_tags_match,
            )
            memories = [r.text for r in (response.results or []) if getattr(r, "text", None)]
            return "\n".join(f"- {m}" for m in memories) if memories else "No relevant memories found."

        @tool(
            name="hindsight_reflect",
            description="Reason over long-term memory to answer a question with a synthesized answer.",
        )
        async def hindsight_reflect(query: Annotated[str, "The question to reason about."]) -> str:
            response = await self._client.areflect(
                bank_id=bank_id,
                query=query,
                budget=self._budget,
                tags=self._recall_tags,
                tags_match=self._recall_tags_match,
            )
            return getattr(response, "text", None) or "No answer could be derived from memory."

        return [hindsight_retain, hindsight_recall, hindsight_reflect]
