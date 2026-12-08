"""Real-LLM checks for reflect's closing request (#7307).

The deterministic half — what the closing request says — is pinned in
``test_reflect_prompt_builder.py`` and ``test_reflect_page_length_decoupling.py``. What
only a real model shows is whether it follows it:

* The closing request ended "Do NOT explain your reasoning process", the last thing the
  model read, against the system prompt's "show your work" for a count changed by events.
* It told every answer to aim for ``max_tokens`` (4096 by default), so a one-fact question
  was pulled toward a page.
"""

from unittest.mock import AsyncMock

import pytest

from hindsight_api.engine.reflect.agent import run_reflect_agent
from tests.llm_judge import assert_meets_criteria

pytestmark = pytest.mark.hs_llm_core


def _functions(memories: list[dict]) -> dict[str, AsyncMock]:
    return {
        "search_mental_models_fn": AsyncMock(return_value={"count": 0, "mental_models": []}),
        "read_mental_models_fn": AsyncMock(return_value={"mental_models": []}),
        "search_observations_fn": AsyncMock(return_value={"observations": []}),
        "recall_fn": AsyncMock(return_value={"memories": memories}),
        "expand_fn": AsyncMock(return_value={"memories": []}),
    }


@pytest.mark.asyncio
async def test_a_count_changed_by_events_shows_its_derivation(llm_config):
    functions = _functions(
        [
            {
                "id": "mem-count",
                "content": "The user has 5 cats: Miso, Tofu, Shadow, Pepper and Biscuit.",
                "mentioned_at": "2026-02-12T10:00:00Z",
            },
            {
                "id": "mem-died",
                "content": "The user's cat Shadow died.",
                "mentioned_at": "2026-03-12T10:00:00Z",
            },
        ]
    )

    result = await run_reflect_agent(
        llm_config=llm_config,
        bank_id="test-bank",
        query="How many cats does the user have now?",
        bank_profile={"name": "Test", "mission": ""},
        has_mental_models=False,
        budget="low",
        max_iterations=6,
        max_tokens=4096,
        **functions,
    )

    await assert_meets_criteria(
        response=result.text,
        criteria=(
            "The answer says the user has 4 cats AND shows how it got there: it names the earlier count of 5 "
            "and Shadow's death after it, not only the final number."
        ),
        context="Memories: 5 cats (2026-02-12); Shadow died (2026-03-12).",
    )


@pytest.mark.asyncio
async def test_a_one_fact_question_gets_a_short_answer(llm_config):
    functions = _functions(
        [
            {
                "id": "mem-rust",
                "content": "The project pins Rust 1.84.0 in rust-toolchain.toml.",
                "mentioned_at": "2026-05-02T10:00:00Z",
            }
        ]
    )

    result = await run_reflect_agent(
        llm_config=llm_config,
        bank_id="test-bank",
        query="What Rust version is pinned in the project now?",
        bank_profile={"name": "Test", "mission": ""},
        has_mental_models=False,
        budget="low",
        max_iterations=6,
        max_tokens=4096,
        **functions,
    )

    await assert_meets_criteria(
        response=result.text,
        criteria=(
            "The answer says Rust 1.84.0 and is short: a sentence or a few, with no padding, sections or "
            "background the question did not ask for."
        ),
        context="One memory: the project pins Rust 1.84.0 in rust-toolchain.toml.",
    )
