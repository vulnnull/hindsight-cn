"""The bulk-delete seams' defaults, which an external memories store inherits (#6979).

A store that does not override the batch methods must still get a correct bulk delete,
built from the per-document methods it already implements. The base methods are called
unbound on a stand-in that provides only those per-document methods.
"""

from types import SimpleNamespace

import pytest

from hindsight_api.engine.memories.base import (
    DeletedDocument,
    DocumentSelector,
    DocumentSourceUnits,
    MemoriesExtension,
)


def test_selector_matches_ids_prefix_and_metadata():
    selector = DocumentSelector(document_ids=["git:1", "x"], id_prefix="git:", metadata={"source": "diff"})

    assert selector.matches("git:1", {"source": "diff", "other": "y"})
    assert not selector.matches("x", {"source": "diff"})  # prefix
    assert not selector.matches("git:2", {"source": "diff"})  # not in the ids
    assert not selector.matches("git:1", {"source": "log"})
    assert not selector.matches("git:1", None)
    assert DocumentSelector().is_empty()
    assert not DocumentSelector(document_ids=[]).is_empty()


@pytest.mark.asyncio
async def test_defaults_fall_back_to_the_per_document_methods():
    units = {"a": ["u1", "u2"], "b": ["u3"], "gone": []}
    deleted_calls: list[str] = []

    async def document_source_units(*, conn, fq_table, bank_id, document_id):
        return DocumentSourceUnits(unit_ids=units[document_id], units_count=len(units[document_id]) + 1)

    async def delete_document_rows(*, conn, ops, fq_table, bank_id, document_id, unit_ids):
        deleted_calls.append(document_id)
        return DeletedDocument(deleted=document_id != "gone", file_storage_key="k-a" if document_id == "a" else None)

    async def list_documents(*, bank_id, limit, offset, **filters):
        items = [
            {"id": "git:2", "document_metadata": {"source": "diff"}},
            {"id": "git:1", "document_metadata": {"source": "diff"}},
            {"id": "notes", "document_metadata": None},
        ]
        return {"items": items[offset : offset + limit]}

    store = SimpleNamespace(
        document_source_units=document_source_units,
        delete_document_rows=delete_document_rows,
        list_documents=list_documents,
    )

    read = await MemoriesExtension.documents_source_units(
        store, conn=None, fq_table=None, bank_id="b1", document_ids=["a", "b"]
    )
    assert read.unit_ids == ["u1", "u2", "u3"]
    assert read.units_count == 5

    deleted = await MemoriesExtension.delete_documents_rows(
        store, conn=None, ops=None, fq_table=None, bank_id="b1", document_ids=["a", "gone"], unit_ids=["u1"]
    )
    assert deleted_calls == ["a", "gone"]
    assert deleted.deleted_ids == ["a"]
    assert deleted.file_storage_keys == ["k-a"]

    selected = await MemoriesExtension.select_document_ids(
        store, conn=None, fq_table=None, bank_id="b1", selector=DocumentSelector(id_prefix="git:")
    )
    assert selected == ["git:1", "git:2"]
