"""Keeping what Memory Defense removed out of the stored operation payload.

A queued retain is written to ``async_operations.task_payload`` before a worker runs it, so
the row holds the text exactly as it was submitted. Memory Defense screens it later, inside
the retain. Without this module the memories and the document were clean while the finished
operation kept the original text, readable with ``include_payload=true``, until the row was
pruned.

The retain records each non-allow decision here and the job handler applies them to the
stored payload once the attempt ends. The decisions are reused rather than screening the
payload again: an extension's ``screen()`` may have side effects (audit rows, webhooks) or
cost an LLM call. A payload nothing matched in is never touched.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

#: Set on a stored item whose text was blocked. A retry must block it again, whatever the
#: bank's policy says by then: its text is gone, and the placeholder is not a memory.
BLOCKED_ITEM_KEY = "_memory_defense_blocked"
BLOCKED_PLACEHOLDER = "[BLOCKED by Memory Defense]"

_MARKER = re.compile(r"\[REDACTED:[^\]]*\]")


@dataclass(frozen=True)
class ScreenedText:
    """One non-allow decision: the text that was screened and what replaced it."""

    original: str
    redacted: str | None
    """The text with its matches replaced, or None when the item was blocked."""


# The list is shared by reference, so sub-batches running in their own tasks (which copy the
# context) still record into the job's list.
_recorder: ContextVar[list[ScreenedText] | None] = ContextVar("payload_screening_recorder", default=None)


@contextmanager
def record_screening() -> Iterator[list[ScreenedText]]:
    """Collect the decisions made by the retain that runs inside this block."""
    screened: list[ScreenedText] = []
    token = _recorder.set(screened)
    try:
        yield screened
    finally:
        _recorder.reset(token)


def note_screened(original: str, redacted: str | None) -> None:
    """Record a non-allow decision. No-op outside :func:`record_screening`."""
    recorder = _recorder.get()
    if recorder is not None and original != redacted:
        recorder.append(ScreenedText(original=original, redacted=redacted))


def _removed_values(screened: ScreenedText) -> list[str] | None:
    """The substrings redaction removed, or None if they cannot be worked out."""
    kept = _MARKER.split(screened.redacted or "")
    if len(kept) < 2:
        return None
    match = re.fullmatch("(.+?)".join(re.escape(part) for part in kept), screened.original, re.DOTALL)
    return list(match.groups()) if match else None


def _block(item: dict[str, Any]) -> None:
    item["content"] = BLOCKED_PLACEHOLDER
    item[BLOCKED_ITEM_KEY] = True


def scrub_contents(contents: list[dict[str, Any]], screened: list[ScreenedText]) -> bool:
    """Apply recorded decisions to stored items in place. True if anything changed.

    ``contents`` must be every item the decisions could have come from: a decision that
    matches none of them is treated as unplaceable, not as belonging elsewhere.
    """
    # Placed against the text as submitted, so a decision recorded twice (an append redone
    # after losing its race) or one overlapping another is still recognized as placed.
    submitted = [item.get("content") or "" for item in contents]
    changed = False
    for decision in dict.fromkeys(screened):
        # An oversized item is screened slice by slice, so look for the text inside each item.
        holders = [i for i, text in enumerate(submitted) if decision.original in text]
        if decision.redacted is None and holders:
            for i in holders:
                _block(contents[i])
            changed = True
            continue
        placed = False
        for i in holders:
            contents[i]["content"] = contents[i]["content"].replace(decision.original, decision.redacted or "")
            placed = changed = True
        if placed:
            continue
        # A slice of a re-serialized document (a JSON conversation) is not a substring of it,
        # but the values redaction removed still are.
        values = _removed_values(decision) if decision.redacted is not None else None
        for value in values or ():
            for i, text in enumerate(submitted):
                if value in text:
                    contents[i]["content"] = contents[i]["content"].replace(value, "[REDACTED]")
                    placed = changed = True
        if not placed:
            # Which item it came from is unknown. Keeping text that is known to hold something
            # the policy removes is the one wrong answer, so none of it is kept.
            for item in contents:
                _block(item)
            return bool(contents)
    return changed
