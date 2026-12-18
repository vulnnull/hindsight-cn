"""Scan chunking's split call finds where one piece of work ends and the next begins.

The mechanics (pieces cover every turn once, tiny tails join a neighbour, windows keep global ids) are unit-tested
with scripted replies in test_retain_scan.py. This checks the part only a model can do: reading the outline of a
real-looking session and putting each task, from request to verdict, in one piece.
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

TASKS = [
    [
        ("user", "The login page returns 500 since this morning. Can you find out why?"),
        ("assistant", "Checking the server logs for the /login route."),
        ("assistant", "The logs show a KeyError: SESSION_SECRET is missing from the environment after the deploy."),
        ("assistant", "I added SESSION_SECRET back to the deploy config and redeployed. Login returns 200 now."),
        ("user", "Confirmed, login works again. Thanks."),
    ],
    [
        ("user", "Next: rename the `utils` package to `common` across the repo."),
        ("assistant", "Running a search for imports of utils: 48 files."),
        ("assistant", "Renamed the package and updated all 48 imports. The test suite passes."),
        ("user", "You missed the Dockerfile, it still copies utils/. Fix that too."),
        ("assistant", "Fixed the COPY line in the Dockerfile; the image builds."),
    ],
    [
        ("user", "Last one: write a short release note for version 2.3."),
        ("assistant", "Draft: 2.3 fixes the login outage and renames utils to common."),
        ("user", "Too terse. Mention the Dockerfile change, it affects people building their own images."),
        ("assistant", "Updated the note to call out the Dockerfile COPY path change for custom images."),
        ("user", "Good, ship it."),
    ],
]


@pytest.mark.asyncio
async def test_each_task_is_one_piece_from_request_to_verdict():
    lines = [json.dumps({"role": role, "content": text}) for task in TASKS for role, text in task]
    ask = _Asker(LLMConfig.from_env(), _get_raw_config().retain_max_completion_tokens, TokenUsage())
    pieces = await scan.piece_texts("\n".join(lines), ask)

    rendered = "\n\n".join(
        f"PIECE {n}:\n" + "\n".join(json.loads(line)["content"] for line in piece.splitlines())
        for n, piece in enumerate(pieces, 1)
    )
    await assert_meets_criteria(
        response=rendered,
        criteria=(
            "There are exactly three pieces: one for the login 500 fix, one for the utils-to-common rename "
            "(including the Dockerfile follow-up), and one for the 2.3 release note. No piece mixes two tasks, "
            "and each task's verdict or feedback is in the same piece as its request."
        ),
        context="An agent session with three consecutive tasks, cut into pieces of work by the split call.",
    )
