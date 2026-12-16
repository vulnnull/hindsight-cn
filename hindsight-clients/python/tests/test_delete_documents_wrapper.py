"""The maintained wrapper threads every bulk-delete selector field into the request body.

Kept in step with the TypeScript wrapper's tests/delete_documents_mapping.test.ts: a field
the wrapper drops silently widens the selection, so each one is asserted.
"""

from unittest.mock import MagicMock

from hindsight_client import Hindsight


def test_delete_documents_forwards_every_selector_field(monkeypatch):
    client = Hindsight(base_url="http://example.invalid")
    seen: dict[str, object] = {}

    async def fake_delete(**kwargs):
        seen.update(kwargs)
        return MagicMock(dry_run=True)

    monkeypatch.setattr(client._documents_api, "delete_documents", fake_delete)

    client.delete_documents(
        "test-bank",
        document_ids=["a"],
        id_prefix="git:",
        tags=["repo"],
        tags_match="all",
        metadata={"source": "git-diff"},
        dry_run=True,
    )

    request = seen["delete_documents_request"]
    assert seen["bank_id"] == "test-bank"
    assert request.document_ids == ["a"]
    assert request.id_prefix == "git:"
    assert request.tags == ["repo"]
    assert request.tags_match == "all"
    assert request.metadata == {"source": "git-diff"}
    assert request.dry_run is True
