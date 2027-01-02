"""What was saved or recalled never reaches the audit log; who did what does."""

import ast
import inspect
import json
import re
import typing
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel

from hindsight_api import mcp_tools
from hindsight_api.api import create_app, http
from hindsight_api.api.http import RecallRequest, RecallResponse, RecallResult, RetainRequest
from hindsight_api.engine.audit import _UNLOGGED_FIELDS, AuditEntry, AuditLogger, _body_json
from hindsight_api.mcp_tools import _audited_result

SAID = "the vault code is 4417"


def test_a_retain_keeps_everything_but_what_was_said() -> None:
    request = RetainRequest.model_validate(
        {
            "items": [
                {
                    "content": SAID,
                    "context": SAID,
                    "metadata": {"note": SAID},
                    "entities": [{"text": SAID}],
                    "document_id": "doc-1",
                    "tags": ["user:alice"],
                },
                {"content": [{"type": "text", "text": SAID}]},
            ]
        }
    )
    row = _body_json(request.model_dump(mode="json"))
    assert row is not None and SAID not in row
    [item, blocks] = json.loads(row)["items"]
    assert (item["document_id"], item["tags"]) == ("doc-1", ["user:alice"])
    assert item["content"] == f"[not logged: {len(SAID)} characters]"
    assert blocks["content"].startswith("[not logged: ")


def test_a_recall_keeps_the_question_and_which_memories_answered_it() -> None:
    request = _body_json(RecallRequest(query="where is the vault?", trace=True).model_dump(mode="json"))
    assert request is not None
    asked = json.loads(request)
    assert (asked["query"], asked["trace"]) == ("where is the vault?", True)
    assert "max_tokens" in asked["include"]["entities"], "a recall option, not an entity"

    response = RecallResponse(
        results=[
            RecallResult(
                id="m-1",
                text=SAID,
                context=SAID,
                metadata={"note": SAID},
                entities=[SAID],
                document_id="doc-1",
            )
        ],
        trace={"query": SAID},
    )
    row = _body_json(response)
    assert row is not None and SAID not in row
    [result] = json.loads(row)["results"]
    assert (result["id"], result["document_id"]) == ("m-1", "doc-1")


def test_a_webhook_delivery_keeps_no_secret() -> None:
    row = _body_json(
        {
            "type": "webhook_delivery",
            "url": "https://example.com/hook",
            "secret": "whsec-1",
            "payload": json.dumps({"said": SAID}),
            "http_config": {"method": "POST", "headers": {"Authorization": "Bearer abc"}},
        }
    )
    assert row is not None
    assert not any(secret in row for secret in ("whsec-1", "Bearer abc", SAID))
    assert json.loads(row)["url"] == "https://example.com/hook"


def test_a_body_that_cannot_be_read_is_not_stored_raw() -> None:
    loop: dict[str, typing.Any] = {"content": SAID}
    loop["self"] = loop
    assert _body_json(loop) is None


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        (json.dumps({"results": [{"id": "m-1", "text": SAID}]}), "m-1"),
        (f"Recalled: {SAID}", "not logged"),
        (json.dumps([SAID]), "not logged"),
    ],
)
def test_an_mcp_result_keeps_no_text(text: str, kept: str) -> None:
    result = SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])
    row = _body_json(_audited_result(result))
    assert row is not None and SAID not in row and kept in row


@pytest.mark.asyncio
async def test_the_writer_takes_the_text_out_whoever_calls_it() -> None:
    conn = MagicMock(execute=AsyncMock())
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    audit = AuditLogger(pool_getter=lambda: pool, schema_getter=lambda: "public", enabled=True, allowed_actions=[])
    body = {"contents": [{"content": SAID, "document_id": "doc-1"}]}
    audit.log_fire_and_forget(AuditEntry(action="batch_retain", transport="system", request=body, response=body))
    await audit.drain()
    written = " ".join(str(value) for value in conn.execute.await_args.args)
    assert "doc-1" in written and SAID not in written
    assert body["contents"][0]["content"] == SAID, "the job still needs its own text"


# Text fields an audited call can carry that are fine to log: ids, times, tags, names, settings,
# and the question someone asked. Or they hold objects whose own fields are checked. A field that is in neither this list nor _UNLOGGED_FIELDS is new:
# decide which it is.
_LOGGED_FIELDS = frozenset(
    """
add_tags alias apply_all_directives background bank_id based_on budget chunk_id chunks config
config_updates consolidated_at consolidation_failed_at created_at date deferred_reason directive_id
directives_created directives_updated document_id document_ids document_tags edited_at event_types
exclude_mental_model_ids fact_ids fact_type fact_types filename full_refresh_cron hash id id_prefix
include_based_on include_chunks include_entities include_source_facts include_trace invalidated_at
invalidation_reason is_active kind last_full_refreshed_at last_memory_seen_at last_refresh_failed_at
last_refreshed_at match max_chunk_tokens max_entity_tokens max_source_facts_tokens max_tokens
media_type memory_id memory_ids mental_model_id mental_models_created mental_models_updated
mentioned_at message method min_scores mission mode_fallback_reason name node_id observation_scopes
observations_mission occurred_end occurred_start operation_id operation_ids overrides page_id
parent_id prefer_observations priority query query_timestamp reason reflect_mission reflect_response
refresh_after_consolidation refresh_cron remove_tags rerank resolve_entities response_schema restore
retain_custom_instructions retain_extraction_mode retain_mission retrieved source_fact_ids
source_facts source_memory_ids source_query state status strategy tag_groups tags tags_match
temporal_window timestamp trigger trigger_refresh_after_consolidation type types update_mode
updated_at updates url used warnings
    """.split()
)


def _models(annotation: typing.Any) -> Iterator[type[BaseModel]]:
    if inspect.isclass(annotation) and issubclass(annotation, BaseModel):
        yield annotation
    for arg in typing.get_args(annotation):
        yield from _models(arg)


def _text_fields(annotation: typing.Any, seen: set[type[BaseModel]]) -> Iterator[str]:
    for model in _models(annotation):
        if model in seen:
            continue
        seen.add(model)
        for name, info in model.model_fields.items():
            if any(kind in str(info.annotation) for kind in ("str", "dict", "Any")):
                yield name
            if name not in _UNLOGGED_FIELDS:  # dropped whole, whatever is inside
                yield from _text_fields(info.annotation, seen)


def test_every_text_field_an_audited_call_carries_is_classified() -> None:
    audited = set(re.findall(r"@audited\([^)]*\)\s+async def (\w+)", Path(http.__file__).read_text()))
    found: set[str] = set()
    for route in create_app(MagicMock(), initialize_memory=False).routes:
        endpoint = getattr(route, "endpoint", None)
        if getattr(endpoint, "__name__", None) not in audited:
            continue
        for annotation in [p.annotation for p in inspect.signature(endpoint).parameters.values()] + [
            getattr(route, "response_model", None)
        ]:
            found.update(_text_fields(annotation, set()))
    for tool in ast.walk(ast.parse(Path(mcp_tools.__file__).read_text())):
        if (
            isinstance(tool, ast.AsyncFunctionDef)
            and tool.name in mcp_tools._ALL_TOOLS - mcp_tools._UNAUDITED_MCP_TOOLS
        ):
            found.update(arg.arg for arg in tool.args.args)
    assert {"query", "config_updates"} <= found, "both the HTTP routes and the MCP tools were read"
    assert sorted(found - _UNLOGGED_FIELDS - _LOGGED_FIELDS) == []
