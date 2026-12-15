"""Which base URLs are OpenCode Go hosts.

``apply_opencode_session`` keys the ``x-opencode-session`` header on this (#4071), so a
look-alike domain must not match.
"""

import pytest

from hindsight_api.config import ENV_LLM_OPENCODE_DOMAINS
from hindsight_api.engine.cache_affinity import is_opencode_host


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://opencode.ai/zen/go/v1", True),
        ("https://api.opencode.ai/v1", True),
        ("https://api.openai.com/v1", False),
        ("https://evil-opencode.ai", False),
        ("https://opencode.ai.evil.example", False),
        ("", False),
        (None, False),
    ],
)
def test_is_opencode_host(base_url, expected):
    assert is_opencode_host(base_url) is expected


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        # Configured gateways match exactly and as a parent domain, case-insensitively.
        ("https://newapi.example.com/v1", True),
        ("https://eu.newapi.example.com/v1", True),
        ("https://gw.internal/v1", True),
        # The built-in host is kept, not replaced.
        ("https://opencode.ai/zen/go/v1", True),
        # Look-alikes of a configured host still don't match.
        ("https://evil-newapi.example.com/v1", False),
        ("https://newapi.example.com.evil.example/v1", False),
        ("https://example.com/v1", False),
    ],
)
def test_configured_opencode_domains(monkeypatch, base_url, expected):
    # conftest's autouse fixture rebuilds the cached config, so the env var applies.
    monkeypatch.setenv(ENV_LLM_OPENCODE_DOMAINS, " NewAPI.example.com , gw.internal ,")
    assert is_opencode_host(base_url) is expected
