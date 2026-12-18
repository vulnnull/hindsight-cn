"""The consolidation answer, one entry per new fact, turned into actions.

The model writes one entry per new fact and names each observation it repeats, changes or ends
(``effect``). These tests pin how that answer becomes creates, updates and skips — the
model's own verdicts decide, the code only reads them — and what the prompt is shown.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from hindsight_api.engine.consolidation.consolidator import (
    _BatchLLMResult,
    _build_fact_response_model,
    _consolidate_batch_with_llm,
    _CreateAction,
    _FactBatchResponse,
    _settle_skips,
    _SkipAction,
)
from hindsight_api.engine.consolidation.prompts import build_consolidation_system_prompt
from hindsight_api.engine.response_models import LLMCallResult
from hindsight_api.engine.structured_output import provider_json_schema, strict_json_schema

POOL = {"o-port": "ledger-sink listens on port 8444.", "o-fav": "The user's favorite framework is Svelte."}


def _answer(*facts: dict[str, Any], ids: tuple[str, ...] = ("f1", "f2", "f3")) -> Any:
    return _build_fact_response_model(list(ids)).model_validate({"facts": list(facts)})


def _actions(
    answer: Any,
    later: set[tuple[str, str]] = frozenset(),
    ids: tuple[str, ...] = ("f1", "f2", "f3"),
) -> Any:
    """``later``: the (fact, observation) pairs where the observation was stated after the fact."""
    texts = {fid: f"{fid}: Fact {fid} says so" for fid in ids}
    return answer.to_actions(POOL, texts, lambda f, o: (f, o) in later)


def _change(oid: str, effect: str, text: str = "") -> dict[str, str]:
    return {"observation_id": oid, "observation_text": POOL.get(oid, ""), "effect": effect, "text": text}


def test_a_fact_touching_no_observation_is_created() -> None:
    actions = _actions(
        _answer(
            {
                "fact_id": "f1",
                "kind": "lasting",
                "existing": [],
                "adds": "yes",
                "new": ["ledger-sync listens on port 8443."],
            }
        )
    )
    assert actions.updates == []
    assert [(c.text, c.source_fact_ids) for c in actions.creates] == [("ledger-sync listens on port 8443.", ["f1"])]


def test_a_repeat_is_evidence_with_the_text_unchanged() -> None:
    actions = _actions(
        _answer(
            {
                "fact_id": "f1",
                "kind": "lasting",
                "existing": [_change("o-port", "repeats")],
                "adds": "no",
                "new": ["dup"],
            }
        )
    )
    assert [(u.observation_id, u.text, u.source_fact_ids) for u in actions.updates] == [
        ("o-port", POOL["o-port"], ["f1"])
    ]
    assert actions.creates == []  # adds: "no" drops what it wrote anyway


def test_a_repeat_of_an_observation_stated_after_the_fact_adds_no_earlier_state() -> None:
    # A repeat says nothing the observation does not: it is evidence, not an earlier value.
    actions = _actions(
        _answer(
            {
                "fact_id": "f1",
                "kind": "lasting",
                "existing": [_change("o-fav", "repeats")],
                "adds": "no",
                "new": ["dup"],
            }
        ),
        later={("f1", "o-fav")},
    )
    assert [(u.text, u.source_fact_ids) for u in actions.updates] == [(POOL["o-fav"], ["f1"])]
    assert actions.creates == []


def test_an_older_fact_ending_a_later_observation_lands_as_its_earlier_state() -> None:
    actions = _actions(
        _answer({"fact_id": "f1", "kind": "lasting", "existing": [_change("o-fav", "ends")], "adds": "no"}),
        later={("f1", "o-fav")},
    )
    assert [u.text for u in actions.updates] == ["The user's favorite framework is Svelte. (f1: Fact f1 says so)"]


def test_the_prompt_leaves_the_time_comparison_to_the_code() -> None:
    # Told which observations were stated after a fact, gemma-4 filed an older fact that said the
    # same as a later observation as its earlier state (#7302). The code compares the times instead.
    prompt = build_consolidation_system_prompt()
    assert "stated after this fact" not in prompt and "newer_than_input_facts" not in prompt


def test_a_change_rewrites_the_observation() -> None:
    actions = _actions(
        _answer(
            {
                "fact_id": "f1",
                "kind": "lasting",
                "existing": [_change("o-port", "changes", "ledger-sink listens on port 9443.")],
                "adds": "no",
                "new": [],
            }
        )
    )
    assert [u.text for u in actions.updates] == ["ledger-sink listens on port 9443."]


def test_an_older_fact_only_adds_the_earlier_state_and_creates_nothing() -> None:
    answer = _answer(
        {
            "fact_id": "f1",
            "kind": "lasting",
            "existing": [_change("o-fav", "changes", "Until it was removed, React.")],
            "adds": "yes",
            "new": ["The user's favorite framework is React."],
        }
    )
    actions = _actions(answer, later={("f1", "o-fav")})
    # The note is the fact's own text, whatever the model wrote.
    assert [u.text for u in actions.updates] == ["The user's favorite framework is Svelte. (f1: Fact f1 says so)"]
    assert actions.creates == []


def test_two_older_facts_both_land_as_earlier_states() -> None:
    actions = _actions(
        _answer(
            {"fact_id": "f1", "kind": "lasting", "existing": [_change("o-fav", "changes", "Before, Vue.")]},
            {"fact_id": "f2", "kind": "lasting", "existing": [_change("o-fav", "changes", "Before that, React.")]},
        ),
        later={("f1", "o-fav"), ("f2", "o-fav")},
    )
    assert [(u.text, u.source_fact_ids) for u in actions.updates] == [
        (
            # Facts come oldest first: the later one's earlier state reads first.
            "The user's favorite framework is Svelte. (f2: Fact f2 says so) (f1: Fact f1 says so)",
            ["f1", "f2"],
        )
    ]


def test_a_repeat_after_a_change_keeps_the_change() -> None:
    actions = _actions(
        _answer(
            {"fact_id": "f1", "kind": "lasting", "existing": [_change("o-port", "changes", "port 9443.")]},
            {
                "fact_id": "f2",
                "kind": "lasting",
                "existing": [_change("o-port", "repeats"), _change("o-port", "repeats")],
            },
        )
    )
    assert [(u.text, u.source_fact_ids) for u in actions.updates] == [("port 9443.", ["f1", "f2"])]


def test_an_earlier_state_in_another_language_gets_no_words_of_ours() -> None:
    pool = {"o-zh": "用户最喜欢的框架是Svelte。"}
    answer = _answer({"fact_id": "f1", "kind": "lasting", "existing": [_change("o-zh", "changes")]})
    actions = answer.to_actions(pool, {"f1": "2026-10-10 09:00: 用户最喜欢Vue"}, lambda f, o: True)
    assert [u.text for u in actions.updates] == ["用户最喜欢的框架是Svelte。 (2026-10-10 09:00: 用户最喜欢Vue)"]


def test_earlier_states_keep_only_the_newest_three_without_duplicates() -> None:
    """#6264: a topic that keeps coming up must not pile up notes the model then loops over."""
    pool = {
        "o-build": "The nightly build takes 41 minutes."
        " (2025-03-11 18:02: Nightly builds run for roughly 40 minutes.)"
        " (2025-03-11 09:15: The nightly build finished in 39 minutes.)"
        " (2025-03-10 17:40: The nightly build takes around 40 minutes to complete.)"
    }
    answer = _answer(
        {"fact_id": "f1", "kind": "lasting", "existing": [_change("o-build", "changes")]},
        {"fact_id": "f2", "kind": "lasting", "existing": [_change("o-build", "changes")]},
    )
    states = {
        "f1": "2025-03-11 18:02: Nightly builds run for roughly 40 minutes.",  # already there
        "f2": "2025-03-12 09:10: The nightly build took about 40 minutes.",
    }
    actions = answer.to_actions(pool, states, lambda f, o: True)
    assert [(u.text, u.source_fact_ids) for u in actions.updates] == [
        (
            "The nightly build takes 41 minutes."
            " (2025-03-12 09:10: The nightly build took about 40 minutes.)"
            " (2025-03-11 18:02: Nightly builds run for roughly 40 minutes.)"
            " (2025-03-11 09:15: The nightly build finished in 39 minutes.)",
            ["f1", "f2"],
        )
    ]


def test_a_change_before_an_earlier_state_note_is_kept() -> None:
    """An undated fact sorts first and is never "stated after": its change comes before a note."""
    actions = _actions(
        _answer(
            {"fact_id": "f1", "kind": "lasting", "existing": [_change("o-fav", "changes", "Fav is Solid.")]},
            {"fact_id": "f2", "kind": "lasting", "existing": [_change("o-fav", "changes")]},
        ),
        later={("f2", "o-fav")},
    )
    assert [u.text for u in actions.updates] == ["Fav is Solid. (f2: Fact f2 says so)"]


def test_an_older_change_never_overwrites_a_later_observation() -> None:
    """The model is not told which observation is newer: whatever it wrote, an older fact's change
    of a later observation is that observation's earlier state."""
    actions = _actions(
        _answer({"fact_id": "f1", "kind": "lasting", "existing": [_change("o-fav", "changes", "Fav is React.")]}),
        later={("f1", "o-fav")},
    )
    assert [(u.text, u.source_fact_ids) for u in actions.updates] == [
        ("The user's favorite framework is Svelte. (f1: Fact f1 says so)", ["f1"])
    ]


def test_a_momentary_fact_is_skipped_as_chatter_whatever_it_wrote() -> None:
    actions = _actions(
        _answer({"fact_id": "f1", "kind": "momentary", "adds": "yes", "new": ["The user is having coffee."]})
    )
    assert actions.creates == []
    assert [s.fact_id for s in actions.skips] == ["f1"]


def test_a_restated_fact_joins_the_earlier_facts_create() -> None:
    actions = _actions(
        _answer(
            {"fact_id": "f1", "kind": "lasting", "adds": "yes", "new": ["ledger-sync listens on port 8443."]},
            {"fact_id": "f2", "kind": "lasting", "adds": "no", "new": [], "same_as_fact": "f1"},
        )
    )
    assert [c.source_fact_ids for c in actions.creates] == [["f1", "f2"]]


def test_a_restated_fact_that_also_wrote_new_joins_the_earlier_create() -> None:
    actions = _actions(
        _answer(
            {"fact_id": "f1", "kind": "lasting", "adds": "yes", "new": ["ledger-sync listens on port 8443."]},
            {
                "fact_id": "f2",
                "kind": "lasting",
                "adds": "no",
                "new": ["ledger-sync is on 8443."],
                "same_as_fact": "f1",
            },
        )
    )
    assert [c.source_fact_ids for c in actions.creates] == [["f1", "f2"]]


def test_short_ids_map_back_and_unknown_ids_stay() -> None:
    answer = _FactBatchResponse.model_validate(
        {
            "facts": [
                {
                    "fact_id": "F1",
                    "existing": [{"observation_id": "O1", "effect": "repeats"}],
                    "same_as_fact": "F2",
                },
                {"fact_id": "zz", "existing": [{"observation_id": "made-up", "effect": "repeats"}]},
            ],
            "deletes": [{"observation_id": "O1", "merged_into": "O2"}],
        }
    ).with_real_ids({"F1": "f-1", "F2": "f-2", "O1": "o-1", "O2": "o-2"})
    first, second = answer.facts
    assert (first.fact_id, first.same_as_fact, first.existing[0].observation_id) == ("f-1", "f-2", "o-1")
    assert (second.fact_id, second.existing[0].observation_id) == ("zz", "made-up")
    assert (answer.deletes[0].observation_id, answer.deletes[0].merged_into) == ("o-1", "o-2")


def test_a_repeat_of_this_answers_own_create_under_an_invented_id_joins_it() -> None:
    created = "Companies are moving to open-weight models."
    actions = _actions(
        _answer(
            {"fact_id": "f1", "kind": "lasting", "adds": "yes", "new": [created]},
            {
                "fact_id": "f2",
                "kind": "lasting",
                "existing": [
                    {"observation_id": "made-up", "observation_text": created, "effect": "repeats", "text": ""}
                ],
                "adds": "no",
                "new": [],
            },
        )
    )
    assert [c.source_fact_ids for c in actions.creates] == [["f1", "f2"]]
    assert actions.updates == []


def test_a_change_aimed_at_the_fact_itself_is_a_new_observation() -> None:
    actions = _actions(
        _answer({"fact_id": "f1", "kind": "lasting", "existing": [_change("f1", "changes", "Kotlin.")], "adds": "no"})
    )
    assert [(c.text, c.source_fact_ids) for c in actions.creates] == [("Kotlin.", ["f1"])]
    assert actions.updates == []


def test_entries_without_fact_ids_are_matched_by_position() -> None:
    actions = _actions(
        _answer(
            {"kind": "lasting", "adds": "yes", "new": ["a"]},
            {"kind": "lasting", "adds": "yes", "new": ["b"]},
            ids=("f1", "f2"),
        ),
        ids=("f1", "f2"),
    )
    assert [c.source_fact_ids for c in actions.creates] == [["f1"], ["f2"]]


def test_a_broken_entry_costs_only_itself() -> None:
    answer = _answer(
        ["f1", "positional", "garbage"], {"fact_id": "f2", "kind": "lasting", "adds": "yes", "new": ["kept"]}
    )
    assert [f.fact_id for f in answer.facts] == ["f2"]


def test_the_schema_pins_ids_and_verdicts() -> None:
    schema = str(_build_fact_response_model(["f1"]).model_json_schema())
    for value in ("'f1'", "'lasting'", "'momentary'", "'unrelated'", "'repeats'", "'changes'", "'ends'"):
        assert value in schema


def _missing_required(node: Any, schema: dict[str, Any], defs: dict[str, Any], path: str = "$") -> list[str]:
    """Every key the strict schema requires that ``node`` leaves out."""
    if "$ref" in schema:
        schema = defs[schema["$ref"].rsplit("/", 1)[-1]]
    if isinstance(node, list):
        item = schema.get("items", {})
        return [m for i, v in enumerate(node) for m in _missing_required(v, item, defs, f"{path}[{i}]")]
    if not isinstance(node, dict):
        return []
    if "anyOf" in schema:  # a tagged union: the variant whose tag the node carries
        variants = [defs[v["$ref"].rsplit("/", 1)[-1]] if "$ref" in v else v for v in schema["anyOf"]]
        tag = node.get("effect")
        schema = next(
            v
            for v in variants
            if tag in (v["properties"]["effect"].get("enum") or [v["properties"]["effect"].get("const")])
        )
        missing = [f"{path}.{key}" for key in node if key not in schema["properties"]]  # strict: no extra keys
    else:
        missing = []
    missing += [f"{path}.{key}" for key in schema.get("required", []) if key not in node]
    for key, value in node.items():
        if key in schema.get("properties", {}):
            missing += _missing_required(value, schema["properties"][key], defs, f"{path}.{key}")
    return missing


def test_strict_schema_asks_each_verdict_only_for_the_fields_it_uses() -> None:
    # #7125: strict mode requires every field, so the flat shape made the model write two empty
    # texts on every "unrelated" entry — 9 in 10 of them.
    defs = strict_json_schema(_build_fact_response_model(["F1"], strict_schema=True))["$defs"]
    required = {name: set(d["required"]) for name, d in defs.items() if name.endswith("Change")}
    assert required == {
        "_UnrelatedChange": {"observation_id", "observation_about", "effect"},
        "_RepeatChange": {"observation_id", "observation_about", "effect", "observation_text"},
        "_RewriteChange": {"observation_id", "observation_about", "effect", "observation_text", "text"},
    }


def test_without_strict_schema_the_prompt_keeps_the_flat_shape() -> None:
    # Without strict schema the schema is pasted into the prompt, where three shapes cost more
    # input tokens than the optional fields they would replace.
    existing = provider_json_schema(_build_fact_response_model(["F1"]))["$defs"]["_Fact"]["properties"]["existing"]
    assert "anyOf" not in existing["items"]


def test_both_shapes_turn_one_answer_into_the_same_writes() -> None:
    created = "Companies are moving to open-weight models."
    facts = [
        {
            "fact_id": "f1",
            "kind": "lasting",
            "existing": [_change("o-fav", "unrelated")],
            "adds": "yes",
            "new": [created],
        },
        {
            "fact_id": "f2",
            "kind": "lasting",
            "existing": [
                _change("o-port", "changes", "ledger-sink listens on port 9443."),
                {"observation_id": "made-up", "observation_text": created, "effect": "repeats"},
            ],
            "adds": "no",
        },
        {"fact_id": "f3", "kind": "lasting", "existing": [_change("o-fav", "repeats")], "adds": "no"},
    ]
    flat, per_verdict = (
        _actions(_build_fact_response_model(["f1", "f2", "f3"], strict_schema=strict).model_validate({"facts": facts}))
        for strict in (False, True)
    )
    assert per_verdict == flat
    assert [(u.observation_id, u.text, u.source_fact_ids) for u in flat.updates] == [
        ("o-port", "ledger-sink listens on port 9443.", ["f2"]),
        ("o-fav", POOL["o-fav"], ["f3"]),
    ]
    assert [c.source_fact_ids for c in flat.creates] == [["f1", "f2"]]


def test_the_prompt_example_is_a_valid_strict_answer() -> None:
    # Under strict mode every field is required; an example (or a rule) that leaves one out tells a
    # small model to do what the grammar forbids, and it pads whitespace up to the token cap (#6752).
    schema = strict_json_schema(_build_fact_response_model(["F1", "F2", "F3", "F4", "F5", "F6"], strict_schema=True))
    prompt = build_consolidation_system_prompt()
    match = re.search(r"Output:\n\n(\{.*?\n\"deletes\": \[\]\})", prompt, re.S)
    assert match is not None
    assert _missing_required(json.loads(match.group(1)), schema, schema.get("$defs", {})) == []
    assert "Leave it out" not in prompt


def test_a_chatter_skip_settles_a_fact_no_action_cites() -> None:
    result = _BatchLLMResult(
        creates=[_CreateAction(text="Pages go to #oncall.", source_fact_ids=["f2"])],
        skips=[_SkipAction(fact_id="f1"), _SkipAction(fact_id="f2")],
    )
    assert _settle_skips(result) == {"f1"}


async def test_the_prompt_uses_short_ids_oldest_first_and_older_changes_become_earlier_states() -> None:
    def at(day: int) -> datetime:
        return datetime(2026, 10, day, tzinfo=timezone.utc)

    def observation(oid: str, text: str, day: int) -> SimpleNamespace:
        return SimpleNamespace(
            id=oid, text=text, occurred_start=None, occurred_end=None, mentioned_at=at(day), source_fact_ids=[]
        )

    # Facts are stated on day 10 (f-old) and 25 (f-new). All three observations are later than f-old.
    pool = [
        observation("o-fav", POOL["o-fav"], 20),
        observation("o-lang", "The user codes in Rust.", 28),
        observation("o-city", "The user lives in Lisbon.", 15),
    ]
    sent: dict[str, Any] = {}

    class _LLM:
        async def call(self, **kwargs: Any) -> Any:
            sent.update(kwargs)
            answer = {
                "facts": [
                    {
                        "fact_id": "F1",
                        "kind": "lasting",
                        "existing": [
                            {"observation_id": "O1", "effect": "changes", "text": "Before, Vue."},
                            {"observation_id": "O2", "effect": "changes", "text": "Before, Go."},
                            {"observation_id": "O3", "effect": "changes", "text": "The user lives in Rome."},
                        ],
                        "adds": "no",
                    },
                ]
            }
            return LLMCallResult(content=kwargs["response_format"].model_validate(answer))

    config = SimpleNamespace(
        llm_output_language=None,
        observations_mission=None,
        consolidation_max_attempts=1,
        consolidation_llm_max_retries=None,
        llm_temperature_consolidation=0.0,
        llm_strict_schema_consolidation=False,
        consolidation_max_completion_tokens=None,
    )
    memories = [
        {"id": "f-new", "text": "newer", "mentioned_at": at(25)},
        {"id": "f-old", "text": "older", "mentioned_at": at(10)},
    ]
    result = await _consolidate_batch_with_llm(
        _LLM(),
        memories,
        pool,
        {},
        config,
        remaining_observation_slots=0,
        max_observations_per_scope=5,
        closest={"f-old": ["o-fav"], "f-new": ["o-fav"]},
    )

    user = sent["messages"][-1]["content"]
    assert "f-old" not in user and "o-fav" not in user
    assert user.index("[F1] older") < user.index("[F2] newer")
    assert "[F1] older (mentioned_at=2026-10-10T00:00Z)\n  closest existing observations: O1\n" in user
    assert '"id": "O1"' in user and '"id": "O2"' in user
    assert "stated after this fact" not in user and "newer_than_input_facts" not in user
    # The answer's short ids come back as the real ones. Each observation is newer than f-old, so its
    # change is the observation's earlier state, added after the text, whatever the model wrote.
    assert [(u.observation_id, u.source_fact_ids, u.text) for u in result.updates] == [
        ("o-fav", ["f-old"], f"{POOL['o-fav']} (2026-10-10 00:00: older)"),
        ("o-lang", ["f-old"], "The user codes in Rust. (2026-10-10 00:00: older)"),
        ("o-city", ["f-old"], "The user lives in Lisbon. (2026-10-10 00:00: older)"),
    ]
    assert sent["messages"][0]["content"] == build_consolidation_system_prompt()
    # The prompt says what those brackets are, for the next call that sees them in the pool.
    assert "is an earlier state that the text before it replaced" in sent["messages"][0]["content"]
    # A full scope is told in the answer's own terms: no `new` sentences.
    assert 'Write no `new` sentences (set `adds` to "no")' in user


async def test_an_earlier_state_note_is_dated_in_the_bank_zone() -> None:
    """#6978: the note's date is read again in the next prompt, under "local time in <zone>".
    23:30 UTC on 9 Nov is 00:30 on 10 Nov in Berlin, which is what the prompt shows."""
    pool = [
        SimpleNamespace(
            id="o-deploy",
            text="The team deploys on Thursdays.",
            occurred_start=None,
            occurred_end=None,
            mentioned_at=datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc),
            source_fact_ids=[],
        )
    ]
    sent: dict[str, Any] = {}

    class _LLM:
        async def call(self, **kwargs: Any) -> Any:
            sent.update(kwargs)
            answer = {
                "facts": [
                    {
                        "fact_id": "F1",
                        "kind": "lasting",
                        "existing": [{"observation_id": "O1", "effect": "changes", "text": ""}],
                        "adds": "no",
                    }
                ]
            }
            return LLMCallResult(content=kwargs["response_format"].model_validate(answer))

    config = SimpleNamespace(
        llm_output_language=None,
        observations_mission=None,
        consolidation_max_attempts=1,
        consolidation_llm_max_retries=None,
        llm_temperature_consolidation=0.0,
        llm_strict_schema_consolidation=False,
        consolidation_max_completion_tokens=None,
        default_timezone="Europe/Berlin",
    )
    stated = datetime(2026, 11, 9, 23, 30, tzinfo=timezone.utc)
    memories = [{"id": "f-old", "text": "The team deploys on Tuesdays.", "mentioned_at": stated}]
    result = await _consolidate_batch_with_llm(_LLM(), memories, pool, {}, config, closest={"f-old": ["o-deploy"]})

    user = sent["messages"][-1]["content"]
    assert "[F1] The team deploys on Tuesdays. (mentioned_at=2026-11-10T00:30+01:00)" in user
    assert [u.text for u in result.updates] == [
        "The team deploys on Thursdays. (2026-11-10 00:30: The team deploys on Tuesdays.)"
    ]


async def test_a_reply_in_the_wrong_shape_is_asked_again_with_its_errors() -> None:
    """Two JSON values back to back parse as a list (#5572): the model is told so, once, and the
    second answer is used. The first request stays the prefix of the second."""
    good = {"facts": [{"fact_id": "F1", "kind": "lasting", "existing": [], "adds": "yes", "new": ["Uses Rust."]}]}
    calls: list[dict[str, Any]] = []

    class _LLM:
        async def call(self, **kwargs: Any) -> Any:
            calls.append(kwargs)
            if len(calls) == 1:
                assert kwargs["skip_validation"] is True
                return LLMCallResult(content=[good, good])
            return LLMCallResult(content=kwargs["response_format"].model_validate(good))

    config = SimpleNamespace(
        llm_output_language=None,
        observations_mission=None,
        consolidation_max_attempts=1,
        consolidation_llm_max_retries=None,
        llm_temperature_consolidation=0.0,
        llm_strict_schema_consolidation=False,
        consolidation_max_completion_tokens=None,
    )
    result = await _consolidate_batch_with_llm(_LLM(), [{"id": "f1", "text": "uses rust"}], [], {}, config)

    assert not result.failed
    assert [c.text for c in result.creates] == ["Uses Rust."]
    first, second = calls
    assert "skip_validation" not in second
    assert second["messages"][:2] == first["messages"]
    assert second["messages"][2]["role"] == "assistant"
    assert "(top level)" in second["messages"][3]["content"]


def test_a_newer_change_with_no_text_writes_nothing_while_an_older_one_is_the_earlier_state() -> None:
    """#6957: a newer fact that "changes" an observation but leaves ``text`` empty must not turn
    into an update carrying the old text — that counted the correction applied while the
    observation stayed stale. Empty text from an older fact is the earlier-state answer."""
    actions = _actions(
        _answer(
            {"fact_id": "f1", "kind": "lasting", "existing": [_change("o-port", "changes")], "adds": "no"},
            {"fact_id": "f2", "kind": "lasting", "existing": [_change("o-fav", "changes")], "adds": "no"},
        ),
        later={("f2", "o-fav")},
    )
    assert [(u.observation_id, u.text) for u in actions.updates] == [
        ("o-fav", "The user's favorite framework is Svelte. (f2: Fact f2 says so)")
    ]


@dataclass
class _LaunchRun:
    result: _BatchLLMResult
    calls: list[dict[str, Any]]


async def _launch_batch(replies: list[dict[str, Any]], mission: str | None = None) -> _LaunchRun:
    """Two facts against one observation stated on day 20: F1 (day 10) is older than it, F2
    (day 25) newer. Each LLM call answers with the next of ``replies``."""

    def at(day: int) -> datetime:
        return datetime(2026, 11, day, tzinfo=timezone.utc)

    calls: list[dict[str, Any]] = []

    class _LLM:
        async def call(self, **kwargs: Any) -> Any:
            calls.append(kwargs)
            return LLMCallResult(content=kwargs["response_format"].model_validate(replies[len(calls) - 1]))

    config = SimpleNamespace(
        llm_output_language=None,
        observations_mission=mission,
        consolidation_max_attempts=1,
        consolidation_llm_max_retries=None,
        llm_temperature_consolidation=0.0,
        llm_strict_schema_consolidation=False,
        consolidation_max_completion_tokens=None,
    )
    pool = [
        SimpleNamespace(
            id="o-launch",
            text="The Cedar launch is on 3 December.",
            occurred_start=None,
            occurred_end=None,
            mentioned_at=at(20),
            source_fact_ids=[],
        )
    ]
    memories = [
        {"id": "f-old", "text": "The launch was planned for 1 December.", "mentioned_at": at(10)},
        {"id": "f-new", "text": "The launch moved to 10 December.", "mentioned_at": at(25)},
    ]
    result = await _consolidate_batch_with_llm(_LLM(), memories, pool, {}, config, closest={"f-old": ["o-launch"]})
    return _LaunchRun(result=result, calls=calls)


def _launch_reply(new_text: str | None) -> dict[str, Any]:
    """F1 changes O1 with empty text (older: the earlier-state answer); F2, when ``new_text`` is
    not None, changes it with ``new_text``."""
    facts = [{"fact_id": "F1", "kind": "lasting", "existing": [{"observation_id": "O1", "effect": "changes"}]}]
    if new_text is not None:
        change = {"observation_id": "O1", "effect": "changes", "text": new_text}
        facts.append({"fact_id": "F2", "kind": "lasting", "existing": [change]})
    return {"facts": facts}


async def test_a_newer_change_with_no_text_is_asked_again() -> None:
    """#6957: the blank correction is named back to the model and its second answer is written.
    The older fact's blank text is its earlier state, not part of the complaint."""
    run = await _launch_batch([_launch_reply(""), _launch_reply("The Cedar launch is on 10 December.")])

    assert not run.result.failed
    # The newer value replaces the older fact's note; both facts stay cited.
    assert [(u.text, sorted(u.source_fact_ids)) for u in run.result.updates] == [
        ("The Cedar launch is on 10 December.", ["f-new", "f-old"])
    ]
    first, second = run.calls
    assert second["messages"][:2] == first["messages"]
    complaint = second["messages"][3]["content"]
    assert "fact F2, observation O1: effect is 'changes' but text is empty" in complaint
    assert "fact F1" not in complaint


async def test_a_newer_change_left_blank_twice_fails_the_batch() -> None:
    """Still blank when asked again: the batch fails (and is bisected) instead of counting the
    correction applied with the old text."""
    run = await _launch_batch([_launch_reply(""), _launch_reply("")])

    assert run.result.failed
    assert len(run.calls) == 2


async def test_an_older_fact_left_blank_is_not_asked_again() -> None:
    run = await _launch_batch([_launch_reply(None)])

    assert len(run.calls) == 1
    assert [u.text for u in run.result.updates] == [
        "The Cedar launch is on 3 December. (2026-11-10 00:00: The launch was planned for 1 December.)"
    ]


async def test_an_older_fact_adds_no_note_under_a_mission() -> None:
    # #7379: the note is the fact's own sentence, which no model wrote under the mission, so it
    # would carry what the mission leaves out. The observation keeps its text and cites the fact.
    run = await _launch_batch([_launch_reply(None)], mission="Leave out earlier plans.")

    assert [(u.text, u.source_fact_ids) for u in run.result.updates] == [
        ("The Cedar launch is on 3 December.", ["f-old"])
    ]
    assert run.result.creates == []


async def test_an_event_date_or_a_sub_minute_gap_does_not_mark_an_observation_later() -> None:
    # #7343: "stated after" is mentioned_at at the minute the prompt shows. A checkup stated on
    # 11-02 for 12-08 is older than news from 11-13, and an observation 20 ms after a fact, in the
    # same shown minute, is not later than it.
    def obs(oid: str, mentioned: datetime, event: datetime | None = None) -> SimpleNamespace:
        return SimpleNamespace(
            id=oid, text=oid, occurred_start=event, occurred_end=event, mentioned_at=mentioned, source_fact_ids=[]
        )

    same_minute = datetime(2011, 12, 19, 8, 53, 0, 10000, tzinfo=timezone.utc)
    pool = [
        obs("o-checkup", datetime(2023, 11, 2, tzinfo=timezone.utc), datetime(2023, 12, 8, tzinfo=timezone.utc)),
        obs("o-swing", same_minute + timedelta(milliseconds=20)),
    ]
    sent: dict[str, Any] = {}

    class _LLM:
        async def call(self, **kwargs: Any) -> Any:
            sent.update(kwargs)
            return LLMCallResult(content=kwargs["response_format"].model_validate({"facts": [], "deletes": []}))

    config = SimpleNamespace(
        llm_output_language=None,
        observations_mission=None,
        consolidation_max_attempts=1,
        consolidation_llm_max_retries=None,
        llm_temperature_consolidation=0.0,
        llm_strict_schema_consolidation=False,
        consolidation_max_completion_tokens=None,
    )
    memories = [
        {"id": "f-mixup", "text": "mix-up", "mentioned_at": datetime(2023, 11, 13, tzinfo=timezone.utc)},
        {"id": "f-swing", "text": "swing", "mentioned_at": same_minute},
    ]
    await _consolidate_batch_with_llm(
        _LLM(),
        memories,
        pool,
        {},
        config,
        remaining_observation_slots=5,
        max_observations_per_scope=10,
        closest={"f-mixup": ["o-checkup"], "f-swing": ["o-swing"]},
    )

    user = sent["messages"][-1]["content"]
    assert "stated after this fact" not in user
    assert "newer_than_input_facts" not in user
