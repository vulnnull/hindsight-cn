from unittest.mock import MagicMock

from hindsight_api.engine.retain.fact_extraction import (
    ExtractedFact,
    ExtractedFactNoCausal,
    ExtractedFactVerbose,
    _build_extraction_prompt_and_schema,
)


def _baseline_config() -> MagicMock:
    config = MagicMock()
    config.entity_labels = None
    config.entities_allow_free_form = True
    config.retain_extraction_mode = "concise"
    config.retain_extract_causal_links = False
    config.retain_mission = None
    config.retain_custom_instructions = None
    config.llm_output_language = None
    return config


def test_concise_prompt_keeps_user_preferences_rules_and_corrections_world():
    prompt = _build_extraction_prompt_and_schema(_baseline_config()).system_prompt

    assert '"world": Objective/external facts' in prompt
    assert "user's preferences, rules, corrections, constraints" in prompt
    assert 'These stay "world" even when the user states them during an assistant interaction' in prompt
    assert "Use this for the assistant/agent doing" in prompt
    assert "not merely for user facts mentioned in conversation" in prompt


def test_fact_type_schema_descriptions_distinguish_user_facts_from_agent_actions():
    for model in (ExtractedFact, ExtractedFactVerbose, ExtractedFactNoCausal):
        description = model.model_fields["fact_type"].description

        assert description is not None
        assert "preferences" in description
        assert "rules" in description
        assert "corrections" in description
        assert "assistant/agent actually performed" in description


def test_every_extraction_mode_keeps_the_source_rule():
    # #7263: the rule that a fact names who said it must reach every mode, verbose included,
    # which is built from its own template rather than the shared base prompt.
    for mode in ("concise", "verbose", "verbatim", "custom"):
        config = _baseline_config()
        config.retain_extraction_mode = mode
        if mode == "custom":
            config.retain_custom_instructions = "Extract facts."
        prompt = _build_extraction_prompt_and_schema(config).system_prompt

        assert "SOURCE — WHO SAID IT" in prompt, mode
        assert "Take names only from the Context" in prompt, mode
