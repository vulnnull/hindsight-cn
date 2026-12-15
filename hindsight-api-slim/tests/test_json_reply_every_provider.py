"""Every LLM provider decodes a structured reply through ``parse_json_reply`` (#7231).

The bare ``json.loads`` paths were how openai-responses, anthropic, copilot, cursor and xai
kept paying a retry (or failing the call) for a trailing comma the shared repair fixes. A
new provider fails here until it routes its structured replies through the shared helper,
or it is added to the exemption list below with the reason.

It reads the source rather than importing it, like ``test_content_policy_every_provider``,
because several providers need an optional SDK that is not installed everywhere.
"""

from tests.test_content_policy_every_provider import PROVIDERS_DIR, _classes, _files_in_chain

# Provider modules that never decode a structured reply themselves, each with its reason.
EXEMPT = {
    "mock_llm.py": "test double, builds its replies in Python",
    "none_llm.py": "fails every call: there is no model behind it",
    "llamacpp_llm.py": "forwards every call to OpenAICompatibleLLM",
}


def test_every_provider_parses_structured_replies_through_the_shared_helper():
    classes = _classes()
    missing = []
    for path in sorted(PROVIDERS_DIR.glob("*_llm.py")):
        if path.name in EXEMPT:
            continue
        providers = [n for n, (p, _) in classes.items() if p == path and n.endswith("LLM")]
        chain = set().union(*(_files_in_chain(n, classes) for n in providers))
        if not any("parse_json_reply(" in f.read_text() for f in chain):
            missing.append(path.name)
    assert not missing, f"providers that never call parse_json_reply: {missing}"


def test_no_provider_parses_a_stripped_reply_with_bare_json_loads():
    """The exact pattern #7231 replaced: it skips the repair the helper adds."""
    offenders = [p.name for p in PROVIDERS_DIR.glob("*.py") if "json.loads(_strip_code_fences(" in p.read_text()]
    assert not offenders, f"bare json.loads on a reply in: {offenders}"


def test_exemptions_name_real_modules():
    assert all((PROVIDERS_DIR / name).exists() for name in EXEMPT)
