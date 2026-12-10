"""The extraction prompt never asks for two things at once (#7306).

A model that meets two rules it cannot both follow spends its reasoning picking one,
and the pick changes from call to call. These pin the three places that did that:
a labels-only bank asked for free-form entities it then discarded; verbose mode
demanded dates for undated events, named a field the schema lacks, and showed an
example that invented details; and the shape-repair re-ask called valid keys wrong.
"""

import dataclasses
from datetime import datetime

import pytest

from hindsight_api import LLMConfig
from hindsight_api.config import _get_raw_config
from hindsight_api.engine.retain.fact_extraction import (
    _build_extraction_prompt_and_schema,
    _shape_repair_message,
    extract_facts_from_text,
)
from tests.llm_judge import assert_meets_criteria

_LABELS = [
    {"key": "tool", "description": "Tools named", "type": "multi-text"},
    {"key": "area", "description": "Area", "type": "value", "values": [{"value": "db"}]},
]

# Every phrase that asks the model for free-form entities, across all modes.
_ENTITY_ASKS = (
    'ALWAYS return "entities"',
    "ENTITIES - EXTRACT EVERYTHING",
    "Extract all entities",
    "entities=[",
    "entities can still list",
    "or in 'entities'",
)

_MODES = ("concise", "verbose", "verbatim", "custom")


def _prompt(mode: str, **overrides) -> str:
    config = dataclasses.replace(
        _get_raw_config(),
        retain_extraction_mode=mode,
        retain_custom_instructions="Keep facts short." if mode == "custom" else None,
        **overrides,
    )
    return _build_extraction_prompt_and_schema(config).system_prompt


@pytest.mark.parametrize("mode", _MODES)
def test_labels_only_prompt_never_asks_for_entities(mode):
    prompt = _prompt(mode, entity_labels=_LABELS, entities_allow_free_form=False)
    assert "labels-only mode" in prompt
    assert [ask for ask in _ENTITY_ASKS if ask in prompt] == []


@pytest.mark.parametrize("mode", _MODES)
def test_free_form_prompt_still_asks_for_entities(mode):
    """Only labels-only mode loses the entity rules; with free-form on they stay."""
    for overrides in ({}, {"entity_labels": _LABELS, "entities_allow_free_form": True}):
        prompt = _prompt(mode, **overrides)
        assert 'ALWAYS return "entities"' in prompt or "ENTITIES - EXTRACT EVERYTHING" in prompt


def test_verbose_prompt_lets_an_undated_event_stay_undated():
    prompt = _prompt("verbose")
    assert "MUST SET BOTH" not in prompt
    assert "leave occurred_start/end null" in prompt
    # Day names only when the day is known, so a month-only date has an answer too.
    assert "ALWAYS include temporal info with DAY OF WEEK" not in prompt


def test_verbose_prompt_names_only_schema_fields_and_invents_nothing():
    prompt = _prompt("verbose")
    assert "where (structured" not in prompt
    # The coreference example's input names no place, no venue and no day.
    example = prompt.split("COREFERENCE RESOLUTION")[1].split("FACT_KIND CLASSIFICATION")[0]
    correct = example.split("CORRECT output")[1].split("WRONG output")[0]
    for invented in ("rooftop", "San Francisco", "Saturday", "romantic"):
        assert invented not in correct


def test_shape_repair_names_only_the_unread_facts_and_foreign_keys():
    valid = ["what", "when", "where", "who", "why", "fact_type"]
    message = _shape_repair_message(1, 3, {"was"}, valid)
    assert message is not None
    assert "1 of the 3 facts" in message
    assert "Every fact" not in message
    foreign_line = next(line for line in message.splitlines() if "not in the schema" in line)
    assert foreign_line.endswith(": was")

    # A fact missing "what" with no unknown keys still gets told what went wrong.
    message = _shape_repair_message(2, 2, set(), valid)
    assert message is not None
    assert "All 2 facts" in message
    assert "not in the schema" not in message

    assert _shape_repair_message(0, 3, set(), valid) is None


@pytest.mark.hs_llm_core
@pytest.mark.asyncio
async def test_verbose_extraction_of_the_example_input_invents_nothing():
    """The verbose prompt's own coreference example, fed in as content.

    Its "CORRECT output" used to add a rooftop garden, downtown San Francisco, an exact
    Saturday and the user's feelings, none of which the input says. A model shown that
    as correct has a template to copy; this checks what it stores now.
    """
    config = dataclasses.replace(_get_raw_config(), retain_extraction_mode="verbose")
    facts, _, _ = await extract_facts_from_text(
        text="I went to my college roommate's wedding last June. Emily finally married Sarah after 5 years together.",
        event_date=datetime(2025, 3, 10),
        llm_config=LLMConfig.from_env(),
        agent_name="user",
        config=config,
        context="",
    )
    assert facts, "the wedding should be stored"
    await assert_meets_criteria(
        response="\n".join(f"- {f.fact}" for f in facts),
        criteria=(
            "The facts record that Emily, the user's college roommate, married Sarah after 5 years together. "
            "No fact states a venue, a city, a day of the week, or how the user felt about the wedding: "
            "the input gives none of those."
        ),
        context="Input, with Event Date March 10, 2025: \"I went to my college roommate's wedding last June. "
        'Emily finally married Sarah after 5 years together."',
    )
