"""`scan` retain chunking (experimental): cut a conversation into whole pieces before fact extraction.

`fixed` chunking cuts a document every retain_chunk_size characters, wherever that lands, so a problem, what was
tried, its result and how it was judged often end up in different chunks and the extractor never sees the whole
thread. `scan` chunking first scans a compact outline of the whole conversation (one line per turn), asks the
retain LLM where each piece of work starts, and hands each piece whole to the ordinary fact extraction (any
extraction mode).

What the code decides rather than the model: pieces cannot overlap or leave gaps (the split returns only start
turns), a piece under 3 turns joins a neighbour (a verdict cut off from its task), and no piece exceeds
PIECE_CHAR_CAP.

Input: a conversation, one {"content", "role"?, "timestamp"?} object per turn, as JSON lines (the coding-agent
integration, the sessions API) or one JSON array. Any other text is chunked as usual (retain_chunk_size).
ponytail: prose is not cut by topic; add paragraph units when that is measured.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, Field

PIECE_CHAR_CAP = 40_000  # one extract call never reads more than this; a longer piece is cut
OUTLINE_HEAD_CHARS = 160  # how much of each turn the split call sees
REPEATED_LINE_TURNS = 5  # a line in this many turns is boilerplate (rules, schemas re-sent every turn)
MIN_PIECE_TURNS = 3
# One split call reads at most this many outline lines (~200 chars each, ~50k tokens): a session with tens of
# thousands of turns would otherwise build a multi-MB prompt that overflows the model and fails the retain forever.
OUTLINE_WINDOW_TURNS = 1000

M = TypeVar("M", bound=BaseModel)


class AskFn(Protocol):
    """One LLM call whose reply is parsed into ``model``."""

    def __call__(self, prompt: str, model: type[M], scope: str) -> Awaitable[M]: ...


class _TurnLine(BaseModel):
    """One turn as the transcript carries it. Content may be any JSON (a list of parts); it is read as text."""

    content: Any
    role: Any = "unknown"
    timestamp: Any = None


@dataclass
class Turn:
    role: str
    text: str
    at: str = ""  # the turn's timestamp when the transcript carries one


def turn_lines(content: str) -> list[str] | None:
    """One JSON object per turn, each with a "content" ("role" and "timestamp" optional): JSON lines, or one JSON
    array of such objects (re-serialised one per line). None when the text is not a conversation."""
    if content.lstrip().startswith("["):
        try:
            items = json.loads(content)
        except json.JSONDecodeError:
            return None
        if not isinstance(items, list) or not all(isinstance(o, dict) and "content" in o for o in items):
            return None
        return [json.dumps(o, ensure_ascii=False) for o in items] or None
    lines = [ln for ln in content.splitlines() if ln.strip()]
    for line in lines:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(obj, dict) or "content" not in obj:
            return None
    return lines or None


def is_conversation(content: str) -> bool:
    return turn_lines(content) is not None


def parse_turns(lines: list[str]) -> list[Turn]:
    """Turns from turn_lines(), minus lines repeated across many turns after their first appearance, runs of
    spaces collapsed (padded result tables)."""
    raw = [Turn(str(t.role), str(t.content), str(t.timestamp or "")) for t in map(_TurnLine.model_validate_json, lines)]
    seen_in = Counter(ln for t in raw for ln in set(t.text.splitlines()) if ln.strip())
    shown: set[str] = set()
    turns = []
    for t in raw:
        keep = []
        for ln in t.text.splitlines():
            if seen_in[ln] >= REPEATED_LINE_TURNS:
                if ln in shown:
                    continue
                shown.add(ln)
            if ln.strip():
                keep.append(re.sub(r" {2,}", " ", ln).rstrip())
        turns.append(Turn(t.role, "\n".join(keep), t.at))
    return turns


def outline(turns: list[Turn], first_id: int = 0) -> str:
    return "\n".join(
        f"#{i} {t.role[:1].upper()}{f' {t.at[:16]}' if t.at else ''} {len(t.text)}c | "
        f"{' '.join(t.text.split())[:OUTLINE_HEAD_CHARS]}"
        for i, t in enumerate(turns, first_id)
    )


def pieces_from_starts(turns: list[Turn], starts: list[int]) -> list[list[int]]:
    """Consecutive pieces from the split's start turns: no gaps, no overlap, tiny tails joined to the piece
    before them, and any piece over PIECE_CHAR_CAP cut so one call never reads too much."""
    n = len(turns)
    bounds = sorted({0, *(i for i in starts if 0 < i < n)}) + [n]
    # A piece under MIN_PIECE_TURNS joins the piece before it: it is almost always a verdict/reflection tail cut off
    # its task. The first piece has none before it, so it joins the next: a session's header line (the REF-ID turn
    # the sessions API writes) split off alone left a piece with nothing to extract.
    while len(bounds) > 2:
        short = next((k for k in range(len(bounds) - 1) if bounds[k + 1] - bounds[k] < MIN_PIECE_TURNS), None)
        if short is None:
            break
        del bounds[1 if short == 0 else short]
    pieces: list[list[int]] = []
    for a, b in zip(bounds, bounds[1:]):
        cur: list[int] = []
        size = 0
        for i in range(a, b):
            if cur and size + len(turns[i].text) > PIECE_CHAR_CAP:
                pieces.append(cur)
                cur, size = [], 0
            cur.append(i)
            size += len(turns[i].text)
        if cur:
            pieces.append(cur)
    return pieces


class Split(BaseModel):
    starts: list[int] = Field(description="the turn id where each piece of work begins, in order")


SPLIT_PROMPT = """Below is the outline of an AI agent's work session: one line per turn (id, role, size, opening). \
Split it into consecutive pieces of work. A piece of work is one task the agent took on, from the request through \
every attempt to its verdict or feedback and the agent's reflection on it: a piece never ends before the turn that \
judges its outcome. Return the turn id where each piece starts. Do not merge separate tasks; do not split one task.

OUTLINE ({n} turns):
{outline}"""


def scan_applies(config: Any) -> bool:
    """Whether this config extracts through scan chunking. The one predicate the orchestrator (what it stores as one
    chunk), the sub-batch check and the extractor all share: when they disagreed, a scan bank in ``chunks`` mode or
    with batch extraction stored a conversation as one chunk and then extracted it in retain_chunk_size slices, whose
    chunk indexes collided with the single stored chunk. Neither mode runs the per-piece extraction scan needs (chunks
    makes no LLM call; the batch API submits whole requests up front), so both keep fixed chunking.
    Plain attribute access, like the chunk sizes it overrides: it moves chunk boundaries, so it must come from the
    resolved bank config, and a getattr default would silently fall back to fixed chunking on the wrong one."""
    return (
        config.retain_chunking == "scan"
        and config.retain_extraction_mode != "chunks"
        and not config.retain_batch_enabled
    )


def reads_whole_document(config: Any, content: str) -> bool:
    """Whether retain must hand extraction this whole document rather than retain_chunk_size chunks: scan chunking
    cuts a conversation itself. Any other text is chunked as usual (cutting prose by topic is not done yet)."""
    return scan_applies(config) and is_conversation(content)


async def split_pieces(turns: list[Turn], ask: AskFn) -> list[list[int]]:
    """One call reads the outline and says where each piece of work starts; the code turns that
    into consecutive pieces."""
    if len(turns) < 2 * MIN_PIECE_TURNS:
        return pieces_from_starts(turns, [])  # too short to split, but still under PIECE_CHAR_CAP
    # ponytail: a window edge always starts a piece, so a task spanning it is cut in two; overlap windows if that
    # shows up on real sessions. Turn ids are global, so each window's outline numbers its turns from its offset.
    windows = range(0, len(turns), OUTLINE_WINDOW_TURNS)
    splits = await asyncio.gather(
        *(
            ask(
                SPLIT_PROMPT.format(
                    n=len(turns[w : w + OUTLINE_WINDOW_TURNS]), outline=outline(turns[w : w + OUTLINE_WINDOW_TURNS], w)
                ),
                Split,
                "retain_scan_split",
            )
            for w in windows
        )
    )
    return pieces_from_starts(turns, [i for w, split in zip(windows, splits) for i in (w, *split.starts)])


async def piece_texts(content: str, ask: AskFn) -> list[str]:
    """Each piece is the document's own lines for its turns (unchanged, timestamps and all). Text that is not a
    conversation (a chunk of prose) is one piece."""
    lines = turn_lines(content)
    if lines is None:
        return [content]
    return ["\n".join(lines[i] for i in p) for p in await split_pieces(parse_turns(lines), ask)]
