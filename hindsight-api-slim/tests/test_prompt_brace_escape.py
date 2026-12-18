"""User text in prompts reaches the model exactly as written (#7688).

Missions, custom instructions and capacity notes may hold any braces: JSON examples,
nested objects, literal ``{{x}}``, or a ``{facts_text}`` that looks like a placeholder.
None of it may be read as a template: no brace lost, none doubled, no crash. The
assertions compare exact text — a substring check passes when braces are doubled,
since ``{x}`` sits inside ``{{x}}``.
"""

import dataclasses

import pytest

BRACE_TEXTS = [
    '{"dedup": true, "merge": true}',
    '{"user": {"name": "x"}}',
    '{"a": {"b": {"c": 1}}}',
    "Literal {{x}}",
    "Track {entity} changes",
    "Fill {facts_text} and {observations_text}",
    "}}weird{{ trailing { leading }",
]

# ---------------------------------------------------------------------------
# Consolidation prompt
# ---------------------------------------------------------------------------


class TestConsolidationBraceSafety:
    @pytest.mark.parametrize("mission", BRACE_TEXTS)
    def test_mission_is_verbatim(self, mission):
        from hindsight_api.engine.consolidation.prompts import build_consolidation_input, build_mission_section

        rendered = build_consolidation_input(
            facts_text="<facts>", observations_text="<obs>", observations_mission=mission
        )
        assert rendered.split("\n\n")[1] == mission
        assert build_mission_section(mission) == f"## MISSION\n\n{mission}"
        # The batch still lands in its own slots, untouched by the mission.
        assert rendered.endswith("### New facts\n\n<facts>\n\n### Existing observations\n\n<obs>")

    @pytest.mark.parametrize("note", BRACE_TEXTS)
    def test_capacity_note_is_verbatim(self, note):
        from hindsight_api.engine.consolidation.prompts import build_consolidation_input

        rendered = build_consolidation_input(
            facts_text="<facts>",
            observations_text="<obs>",
            observations_mission="m",
            observation_capacity_note=note,
        )
        assert f"## CAPACITY CONSTRAINT\n\n{note}\n\n" in rendered

    def test_facts_with_braces_are_verbatim(self):
        from hindsight_api.engine.consolidation.prompts import build_consolidation_input

        facts = '[F1] payload was {"a": {"b": 1}}'
        rendered = build_consolidation_input(facts_text=facts, observations_text="[]", observations_mission="m")
        assert f"### New facts\n\n{facts}\n\n" in rendered


# ---------------------------------------------------------------------------
# Reflect prompt
# ---------------------------------------------------------------------------


class TestReflectBraceSafety:
    @pytest.mark.parametrize("mission", BRACE_TEXTS)
    def test_mission_is_verbatim(self, mission):
        from hindsight_api.engine.reflect.prompts import build_final_system_prompt

        prompt = build_final_system_prompt(mission=mission)
        assert f"\n\n{mission}\n\n" in prompt


# ---------------------------------------------------------------------------
# Retain / fact extraction prompt
# ---------------------------------------------------------------------------


class TestRetainBraceSafety:
    def _make_config(self, **overrides):
        """A real config for _build_extraction_prompt_and_schema.

        Not a stub: the retain path reads its config fields directly, so a partial
        namespace raises AttributeError on the first field it does not define.
        """
        from hindsight_api.config import _get_raw_config

        defaults = {
            "retain_extraction_mode": "concise",
            "retain_extract_causal_links": False,
            "retain_mission": None,
            "retain_custom_instructions": None,
        }
        defaults.update(overrides)
        return dataclasses.replace(_get_raw_config(), **defaults)

    def test_retain_mission_with_json(self):
        from hindsight_api.engine.retain.fact_extraction import (
            _build_extraction_prompt_and_schema,
            _retain_mission_preamble,
        )

        config = self._make_config(retain_mission='{"focus": "compliance"}')
        prompt = _build_extraction_prompt_and_schema(config).system_prompt
        # The mission no longer lives in the (cached, bank-agnostic) system prompt;
        # it rides in the per-request user-message preamble, verbatim and unescaped
        # (the preamble is not passed through str.format(), so braces are safe).
        assert '{"focus": "compliance"}' not in prompt
        assert '{"focus": "compliance"}' in _retain_mission_preamble(config)

    @pytest.mark.parametrize("instructions", BRACE_TEXTS)
    def test_custom_instructions_are_verbatim(self, instructions):
        from hindsight_api.engine.retain.fact_extraction import (
            _build_extraction_prompt_and_schema,
        )

        config = self._make_config(retain_extraction_mode="custom", retain_custom_instructions=instructions)
        prompt = _build_extraction_prompt_and_schema(config).system_prompt
        assert f"\n{instructions}\n" in prompt

    def test_both_mission_and_custom_with_braces(self):
        from hindsight_api.engine.retain.fact_extraction import (
            _build_extraction_prompt_and_schema,
            _retain_mission_preamble,
        )

        config = self._make_config(
            retain_extraction_mode="custom",
            retain_mission='{"scope": "all"}',
            retain_custom_instructions="Format: {k: v}",
        )
        prompt = _build_extraction_prompt_and_schema(config).system_prompt
        # Mission → user-message preamble; custom instructions stay in the system prompt.
        assert '{"scope": "all"}' in _retain_mission_preamble(config)
        assert "{k: v}" in prompt
