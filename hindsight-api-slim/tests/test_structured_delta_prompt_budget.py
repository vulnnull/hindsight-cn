"""Tests for structured-delta prompt input budgeting."""

from zoneinfo import ZoneInfo

from hindsight_api.engine.reflect.prompts import (
    STRUCTURED_DELTA_SYSTEM_PROMPT,
    _fit_structured_delta_prompt_parts,
    build_mental_model_refresh_context,
    build_structured_delta_prompt,
)
from hindsight_api.engine.reflect.tokenization import count_prompt_tokens


def test_build_structured_delta_prompt_truncates_huge_document():
    huge_doc = (
        '{"sections": [{"id": "s1", "heading": "H", "level": 1, "blocks": [{"type": "paragraph", "text": "'
        + ("word " * 50_000)
        + '"}]}]}'
    )
    prompt = build_structured_delta_prompt(
        current_document_json=huge_doc,
        supporting_facts=[{"id": "1", "text": "new fact", "type": "world"}],
        source_query="topic?",
        max_input_tokens=4000,
    )
    total = count_prompt_tokens(STRUCTURED_DELTA_SYSTEM_PROMPT) + count_prompt_tokens(prompt)
    assert total < 12_000
    assert "truncated to fit the model" in prompt


def test_fit_structured_delta_keeps_small_prompt_unchanged():
    fitted = _fit_structured_delta_prompt_parts(
        source_query="q",
        current_document_json='{"sections": []}',
        candidate_markdown="hello",
        facts_block="one line",
        budget_hint="",
        task_footer="## Task\nDo it.",
        max_input_tokens=24_000,
    )
    assert not fitted.truncated
    assert fitted.document_json == '{"sections": []}'
    assert fitted.candidate == "hello"
    assert fitted.facts == "one line"


def test_retraction_prompt_does_not_transpose_surviving_and_retracted():
    """The two fact lists must land under their own headings.

    ``build_structured_retraction_prompt`` reuses ``_fit_structured_delta_prompt_parts``
    with the surviving facts in the ``candidate`` slot and the retracted ones in the
    ``facts`` slot. Both are ``str``, so transposing them type-checks and produces a
    grammatical prompt — one that tells the model to strip content resting on facts
    that are still valid and keep content resting on facts that were withdrawn.
    This asserts the mapping directly, since no type can.
    """
    from hindsight_api.engine.reflect.prompts import build_structured_retraction_prompt

    prompt = build_structured_retraction_prompt(
        current_document_json='{"sections": []}',
        retracted_facts=[{"id": "r1", "text": "WITHDRAWN_MARKER", "type": "world", "context": ""}],
        surviving_facts=[{"id": "v1", "text": "STILL_VALID_MARKER", "type": "world", "context": ""}],
        source_query="topic",
    )

    surviving_heading = prompt.index("## STILL-SUPPORTED FACTS")
    retracted_heading = prompt.index("## RETRACTED FACTS")
    assert surviving_heading < prompt.index("STILL_VALID_MARKER") < retracted_heading, (
        "the surviving fact must appear under STILL-SUPPORTED, before the RETRACTED heading"
    )
    assert prompt.index("WITHDRAWN_MARKER") > retracted_heading, "the retracted fact must appear under RETRACTED FACTS"


def test_delta_prompt_ends_with_the_date_order_rule():
    """The date-order rule is the last thing the model reads.

    Facts arrive out of date order, so a delta batch can bring an ownership change
    OLDER than the owner the page records. Stated only in the system prompt, a
    35B model kept the newer owner in 0 of 8 replays; the same rule at the end of
    the user message, where it is read last, kept it in 7 of 8. So the position is
    part of the contract, not just the wording.
    """
    prompt = build_structured_delta_prompt(
        current_document_json='{"sections": []}',
        supporting_facts=[{"id": "1", "text": "new fact", "type": "world"}],
        source_query="topic?",
        max_output_tokens=2000,
    )
    tail = prompt[prompt.index("## Task") :]
    assert "latest-dated event is the current state" in tail
    assert prompt.rstrip().endswith("only adds history.")
    assert "later-DATED statement" in STRUCTURED_DELTA_SYSTEM_PROMPT


def test_delta_prompt_asks_for_a_reread_of_the_opening_summary():
    """The task tells the model to re-read the whole page, opening summary first.

    #5228: a refresh fixed the block a new fact was about and left the opening summary
    saying the old owner, with no change recorded. Its rate is graded end to end by
    system-evals ``test_10``; this pins the instruction and its place before the
    date-order rule.
    """
    prompt = build_structured_delta_prompt(
        current_document_json='{"sections": []}',
        supporting_facts=[{"id": "1", "text": "new fact", "type": "world"}],
        source_query="topic?",
    )
    tail = prompt[prompt.index("## Task") :]
    # Most pages open with a heading and have no 'preamble' section (#7303).
    assert "summary (section 'preamble' if there is one, else the first section)" in tail
    assert tail.index("re-read CURRENT DOCUMENT") < tail.index("Facts arrive out of date order")


def test_delta_fact_lines_show_their_dates():
    """The rules decide by the later date, so each fact line must carry its dates (#7303)."""
    prompt = build_structured_delta_prompt(
        current_document_json='{"sections": []}',
        supporting_facts=[
            {
                "id": "a",
                "text": "HWC is 250 litres",
                "type": "observation",
                "occurred_start": "2014-03-01T00:00:00+00:00",
                "occurred_end": "2014-03-02T00:00:00+00:00",
                "mentioned_at": "2014-03-05T10:00:00+00:00",
            },
            {"id": "b", "text": "HWC is 180 litres", "type": "world", "mentioned_at": "2013-07-01T00:00:00+00:00"},
            {"id": "c", "text": "no dates", "type": "world", "occurred_start": None, "mentioned_at": None},
        ],
        source_query="topic?",
    )
    assert (
        "- [observation:a] (occurred 2014-03-01 to 2014-03-02; mentioned 2014-03-05 10:00) HWC is 250 litres" in prompt
    )
    assert "- [world:b] (mentioned 2013-07-01) HWC is 180 litres" in prompt
    assert "- [world:c] no dates" in prompt
    assert "``occurred`` is when the event" in STRUCTURED_DELTA_SYSTEM_PROMPT


def test_delta_fact_dates_are_in_the_bank_zone():
    """Like every other prompt, the fact dates read in the bank's zone (#6441)."""
    prompt = build_structured_delta_prompt(
        current_document_json='{"sections": []}',
        supporting_facts=[{"id": "a", "text": "x", "type": "world", "mentioned_at": "2013-07-01T00:00:00+00:00"}],
        source_query="topic?",
        tz=ZoneInfo("Asia/Shanghai"),
    )
    assert "- [world:a] (mentioned 2013-07-01 08:00) x" in prompt


def test_refresh_context_gives_time_advice_to_full_refresh_only():
    """Only a full refresh is told how to treat time.

    A full refresh writes the page, so it must record since when each state holds —
    without that date a backfilled event cannot be ordered against it. A delta
    synthesis never reaches the page, so any time rule there only fights the system
    prompt's temporal and grounding rules (#7304).
    """
    full = build_mental_model_refresh_context("Ownership", delta=False)
    delta = build_mental_model_refresh_context("Ownership", delta=True)

    for context in (full, delta):
        assert context.startswith('You are writing a document called "Ownership".')
    assert "say since when it has been true" in full
    assert full.startswith(delta)
    for phrase in ("current", "latest", "did not happen", "dated events"):
        assert phrase not in delta.lower()


def test_delta_prompt_carries_no_batch_synthesis():
    """The ops call sees the document and the new facts, never the batch-only synthesis.

    The synthesis is written from the new batch alone, so "no release was deployed"
    in it describes the batch — and two models read it as a statement about the
    topic and overwrote a release recorded one wave earlier, despite the prompt
    calling it untrusted (#5272). Nothing in the prompt may invite that reading.
    """
    prompt = build_structured_delta_prompt(
        current_document_json='{"sections": []}',
        supporting_facts=[{"id": "1", "text": "new fact", "type": "world"}],
        source_query="topic?",
    )
    for text in (prompt, STRUCTURED_DELTA_SYSTEM_PROMPT):
        assert "SYNTHESIS" not in text.upper()


def test_an_empty_candidate_slot_gives_its_budget_to_the_document():
    """The refresh no longer sends a synthesis, so its share must not sit unused."""
    doc = "word " * 20_000
    kwargs = {
        "source_query": "q",
        "current_document_json": doc,
        "facts_block": "fact",
        "budget_hint": "",
        "task_footer": "## Task",
        "max_input_tokens": 8000,
    }
    with_candidate = _fit_structured_delta_prompt_parts(candidate_markdown="surviving facts", **kwargs)
    without = _fit_structured_delta_prompt_parts(candidate_markdown="", **kwargs)
    assert len(without.document_json) > len(with_candidate.document_json) * 1.4


def test_a_small_page_leaves_its_budget_to_the_facts():
    """A batch of new memories past the facts reserve is shown whole when the page is small.

    A cut fact is never shown again: the next refresh starts after it. With a flat
    reserve, ten new rows behind a short page lost their last five.
    """
    facts = "\n".join(f"- [world:{i}] Incident INC-{i} " + "detail " * 40 for i in range(300))
    assert count_prompt_tokens(facts) > 24_000 // 8
    fitted = _fit_structured_delta_prompt_parts(
        source_query="q",
        current_document_json='{"sections": []}',
        candidate_markdown="",
        facts_block=facts,
        budget_hint="",
        task_footer="## Task",
        max_input_tokens=24_000,
    )
    assert fitted.facts == facts


def test_a_full_page_still_keeps_the_facts_reserve():
    doc = "word " * 60_000
    fitted = _fit_structured_delta_prompt_parts(
        source_query="q",
        current_document_json=doc,
        candidate_markdown="",
        facts_block="fact " * 10_000,
        budget_hint="",
        task_footer="## Task",
        max_input_tokens=24_000,
    )
    assert count_prompt_tokens(fitted.facts) >= 24_000 // 8 - 64
    assert count_prompt_tokens(fitted.document_json) + count_prompt_tokens(fitted.facts) <= 24_000
