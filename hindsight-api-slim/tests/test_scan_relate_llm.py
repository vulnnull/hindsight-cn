"""On an append, scan picks the earlier turns the new ones go back to, even when they name nothing.

The mechanics (window, cap, order, the new turns never offered back as context) are unit-tested with scripted
replies in test_retain_scan.py. This checks the part only a model can do: reading the outline of a session that
moved on to another topic, and finding the turns "the earlier thing" means.
"""

import json

import pytest

from hindsight_api import LLMConfig
from hindsight_api.config import _get_raw_config
from hindsight_api.engine.response_models import TokenUsage
from hindsight_api.engine.retain import scan
from hindsight_api.engine.retain.fact_extraction import _Asker
from tests.llm_judge import assert_meets_criteria

pytestmark = pytest.mark.hs_llm_core

EARLIER = [
    ("user", "CI is red: test_login_redirect fails about one run in ten. Locally it always passes."),
    (
        "assistant",
        "It asserts the cookie expiry with two datetime.now() calls; a run crossing a second fails. The clock.",
    ),
    ("user", "What would you do?"),
    ("assistant", "Freeze the clock with freezegun's @freeze_time on the test, so both calls read the same instant."),
    ("user", "I'll try it later. Different thing: plan moving the orders database from Postgres 12 to 16."),
    ("assistant", "With 1.8 TB and a 10-minute write budget, use logical replication rather than pg_upgrade."),
    ("user", "Logical replication it is. Priya owns the cutover, Sunday 7 December at 02:00 UTC."),
    ("assistant", "Noted. Start the initial sync by Thursday; it takes 20 to 30 hours for 1.8 TB."),
    ("user", "Do sequences come across with logical replication?"),
    ("assistant", "No. Right before cutover we copy each sequence's last_value to 16 with setval plus a margin."),
]
NEW = [("user", "oh btw, about the earlier thing - I froze the clock like you said and it still fails.")]


def _jsonl(turns: list[tuple[str, str]]) -> str:
    return "\n".join(json.dumps({"role": role, "content": text}) for role, text in turns)


@pytest.mark.asyncio
async def test_an_unnamed_return_to_an_earlier_topic_gets_that_topics_turns():
    ask = _Asker(LLMConfig.from_env(), _get_raw_config().retain_max_completion_tokens, TokenUsage())
    context = await scan.related_context(_jsonl(EARLIER + NEW), _jsonl(NEW), ask)

    await assert_meets_criteria(
        response=context or "(no turns picked)",
        criteria=(
            "The picked turns include the ones about the flaky test_login_redirect test and freezing the clock "
            "(the topic 'the earlier thing' refers to). Turns only about the Postgres orders migration are mostly "
            "absent: at most one of them is picked."
        ),
        context=f"The new turn: {NEW[0][1]!r}. The earlier conversation first discussed a flaky test, then a "
        "database migration.",
    )
