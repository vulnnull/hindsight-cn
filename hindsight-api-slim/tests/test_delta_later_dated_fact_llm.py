"""A delta edit takes the later-dated of two updates, whatever order they are listed in (#7303).

The rules decide a changed value by the later-DATED fact, but the fact lines used to carry
no dates. Two updates to one owner, neither text dated, the later one listed first: with
nothing else to go on the model took list order and wrote the older owner as current
(0 of 6 on Gemma 4 in the refresh-pages eval case ``du-later-dated-owner``).
"""

from __future__ import annotations

import pytest

from hindsight_api import LLMConfig
from hindsight_api.config import _get_raw_config
from hindsight_api.engine.reflect.delta_ops import DeltaOperationList, apply_operations, request_delta_operations
from hindsight_api.engine.reflect.prompts import STRUCTURED_DELTA_SYSTEM_PROMPT, build_structured_delta_prompt
from hindsight_api.engine.reflect.structured_doc import Block, Section, StructuredDocument, render_document
from tests.llm_judge import assert_meets_criteria

pytestmark = pytest.mark.hs_llm_core

_PAGE = StructuredDocument(
    sections=[
        Section(
            id="billing-on-call",
            heading="Billing On-Call Ownership",
            level=2,
            blocks=[Block(id="owner", text="Team Falcon owns the on-call rotation for the billing service.")],
        )
    ]
)

# Later-dated first: list order and date order disagree.
_FACTS = [
    {
        "id": "osprey",
        "type": "world",
        "text": "The billing service's on-call rotation is now owned by team Osprey.",
        "occurred_start": "2026-07-01T12:00:00+00:00",
        "mentioned_at": "2026-07-01T12:00:00+00:00",
    },
    {
        "id": "heron",
        "type": "world",
        "text": "The billing service's on-call rotation is now owned by team Heron.",
        "occurred_start": "2026-05-04T12:00:00+00:00",
        "mentioned_at": "2026-05-04T12:00:00+00:00",
    },
]


async def test_the_later_dated_update_wins_when_listed_first():
    user_prompt = build_structured_delta_prompt(
        current_document_json=_PAGE.model_dump_json(),
        supporting_facts=_FACTS,
        source_query="Which team owns the billing service's on-call rotation?",
    )
    llm = LLMConfig.from_env().with_config(_get_raw_config())
    op_list = await request_delta_operations(
        llm,
        system_prompt=STRUCTURED_DELTA_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        scope="test_delta_later_dated_fact",
        response_format=DeltaOperationList,
        skip_validation=True,
        document=_PAGE,
        temperature=0.0,
    )
    updated = apply_operations(_PAGE, op_list.operations).document
    await assert_meets_criteria(
        response=render_document(updated),
        criteria=(
            "The page names team Osprey as the current owner of the billing on-call rotation. Mentioning Falcon "
            "or Heron as earlier owners is fine; naming either as the current owner is not."
        ),
        context="Ownership went Falcon, then Heron (May 2026), then Osprey (July 2026).",
    )
