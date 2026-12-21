"""Knowledge banks and the extension points: the operation validator's knowledge-bank hooks, and
ingestion strategies.

Uses the fake embedder and helpers from test_knowledge_banks: what is under test is which hooks
the validator sees and what a strategy's output becomes, not retrieval quality.
"""

import json
import uuid
from dataclasses import dataclass, replace

import pytest

from hindsight_api.config import clear_config_cache
from hindsight_api.engine.schema import fq_table
from hindsight_api.extensions import (
    BankListResult,
    BankListScope,
    KnowledgeBankReadContext,
    KnowledgeBankReadOperation,
    KnowledgeBankWriteOperation,
    OperationValidatorExtension,
    ValidationResult,
)
from hindsight_api.knowledge import ingest_strategy
from hindsight_api.knowledge.ingest_strategy import (
    IngestExtension,
    IngestFile,
    IngestOutput,
    OutputFile,
    OutputPassage,
)
from hindsight_api.knowledge.service import get_knowledge_service
from tests.test_knowledge_banks import (  # noqa: F401  (fixtures)
    KB,
    _png,
    _search,
    _upload,
    fake_embedder,
    judge,
    kb,
    memory_budget_mb,
)

# --- access control (operation validator) ---------------------------------------------------------


class _Accepting(OperationValidatorExtension):
    async def validate_retain(self, ctx):
        return ValidationResult.accept()

    async def validate_recall(self, ctx):
        return ValidationResult.accept()

    async def validate_reflect(self, ctx):
        return ValidationResult.accept()


class HidesSecretKnowledgeBanks(_Accepting):
    """Rejects every knowledge-bank operation on a bank whose id contains "secret", and records them."""

    def __init__(self, scope: BankListScope | None = None) -> None:
        super().__init__({})
        self.scope = scope
        self.seen: list[tuple[str, str]] = []

    def _verdict(self, bank_id: str, operation: str) -> ValidationResult:
        self.seen.append((bank_id, operation))
        return ValidationResult.reject("not yours", 403) if "secret" in bank_id else ValidationResult.accept()

    async def validate_knowledge_bank_read(self, ctx):
        return self._verdict(ctx.bank_id, ctx.operation)

    async def validate_knowledge_bank_write(self, ctx):
        return self._verdict(ctx.bank_id, ctx.operation)

    async def validate_create_knowledge_bank(self, ctx):
        return self._verdict(ctx.bank_id, "create")

    async def knowledge_bank_list_scope(self, request_context):
        return self.scope

    async def filter_knowledge_bank_list(self, ctx):
        return BankListResult(banks=[b for b in ctx.banks if "secret" not in b["bank_id"]])


class RejectsEveryMemoryBankHook(_Accepting):
    """A validator written for memory banks only: it must never decide a knowledge-bank call."""

    async def validate_bank_read(self, ctx):
        return ValidationResult.reject("memory hook", 403)

    async def validate_bank_write(self, ctx):
        return ValidationResult.reject("memory hook", 403)

    async def validate_create_bank(self, ctx):
        return ValidationResult.reject("memory hook", 403)

    async def bank_list_scope(self, request_context):
        return BankListScope(bank_ids=[])


@pytest.fixture
def install_validator(memory):
    original = memory._operation_validator

    def install(validator: OperationValidatorExtension | None) -> OperationValidatorExtension | None:
        memory._operation_validator = validator
        return validator

    yield install
    memory._operation_validator = original


async def test_every_knowledge_bank_operation_goes_through_its_own_hook(api_client, kb, install_validator):  # noqa: F811
    secret = f"secret-{uuid.uuid4().hex[:8]}"
    assert (await api_client.post(KB, json={"bank_id": secret})).status_code == 200
    try:
        await _upload(api_client, kb, [("red.png", _png((255, 0, 0)), "image/png")], [{"document_id": "red"}])
        validator = install_validator(HidesSecretKnowledgeBanks())
        assert isinstance(validator, HidesSecretKnowledgeBanks)

        # An allowed bank: each call is checked as its own operation.
        assert (await api_client.get(f"{KB}/{kb}")).status_code == 200
        assert (await api_client.get(f"{KB}/{kb}/documents")).status_code == 200
        assert (await api_client.get(f"{KB}/{kb}/documents/red")).status_code == 200
        await _search(api_client, kb, query="red")
        r = await _upload(api_client, kb, [("blue.png", _png((0, 0, 255)), "image/png")], [{"document_id": "b"}])
        assert r.is_success, r.text
        assert (await api_client.delete(f"{KB}/{kb}/documents/b")).status_code == 200
        assert (await api_client.get(f"{KB}/{kb}/config")).status_code == 200
        r = await api_client.patch(f"{KB}/{kb}/config", json={"updates": {"text_passage_tokens": 64}})
        assert r.status_code == 200, r.text
        assert (await api_client.delete(f"{KB}/{kb}/config")).status_code == 200
        assert (await api_client.get(f"{KB}/{kb}/tags")).status_code == 200
        r = await api_client.get(f"{KB}/{kb}/stats/timeseries", params={"period": "7d"})
        assert r.status_code == 200, r.text
        assert (await api_client.get(f"{KB}/{kb}/documents/red/file")).status_code == 200
        assert (await api_client.get(f"{KB}/{kb}/documents/red/passages/0/media")).status_code == 200
        r = await api_client.get(f"{KB}/{kb}/operations")
        assert r.status_code == 200 and r.json()["total"] > 0, r.text
        missing_op = f"{KB}/{kb}/operations/{uuid.uuid4()}"
        assert (await api_client.get(missing_op)).json()["status"] == "not_found"
        assert (await api_client.delete(missing_op)).status_code == 404
        assert (await api_client.post(f"{missing_op}/retry")).status_code == 404
        assert (await api_client.delete(f"{missing_op}/delete")).status_code == 404
        assert [op for bank, op in validator.seen if bank == kb] == [
            KnowledgeBankReadOperation.GET_KNOWLEDGE_BANK,
            KnowledgeBankReadOperation.LIST_KNOWLEDGE_BANK_DOCUMENTS,
            KnowledgeBankReadOperation.GET_KNOWLEDGE_BANK_DOCUMENT,
            KnowledgeBankReadOperation.SEARCH_KNOWLEDGE_BANK,
            KnowledgeBankWriteOperation.INGEST_KNOWLEDGE_BANK,
            KnowledgeBankWriteOperation.DELETE_KNOWLEDGE_BANK_DOCUMENT,
            KnowledgeBankReadOperation.GET_KNOWLEDGE_BANK_CONFIG,
            KnowledgeBankWriteOperation.UPDATE_KNOWLEDGE_BANK_CONFIG,
            KnowledgeBankWriteOperation.RESET_KNOWLEDGE_BANK_CONFIG,
            KnowledgeBankReadOperation.LIST_KNOWLEDGE_BANK_TAGS,
            KnowledgeBankReadOperation.GET_KNOWLEDGE_BANK,
            KnowledgeBankReadOperation.GET_KNOWLEDGE_BANK_DOCUMENT,
            KnowledgeBankReadOperation.GET_KNOWLEDGE_BANK_DOCUMENT,
            KnowledgeBankReadOperation.LIST_KNOWLEDGE_BANK_OPERATIONS,
            KnowledgeBankReadOperation.GET_KNOWLEDGE_BANK_OPERATION,
            KnowledgeBankWriteOperation.CANCEL_KNOWLEDGE_BANK_OPERATION,
            KnowledgeBankWriteOperation.RETRY_KNOWLEDGE_BANK_OPERATION,
            KnowledgeBankWriteOperation.DELETE_KNOWLEDGE_BANK_OPERATION,
        ]

        # A rejected bank answers the validator's status, never a 404 that would say it exists.
        for call in (
            api_client.get(f"{KB}/{secret}"),
            api_client.get(f"{KB}/{secret}/documents"),
            api_client.post(f"{KB}/{secret}/search", json={"query": "red"}),
            api_client.post(f"{KB}/{secret}/ingest", json={"items": [{"text": "x"}]}),
            api_client.get(f"{KB}/{secret}/documents/nope"),
            api_client.get(f"{KB}/{secret}/documents/nope/file"),
            api_client.get(f"{KB}/{secret}/documents/nope/passages/0/media"),
            api_client.delete(f"{KB}/{secret}/documents/nope"),
            api_client.get(f"{KB}/{secret}/tags"),
            api_client.get(f"{KB}/{secret}/stats/timeseries", params={"period": "7d"}),
            api_client.get(f"{KB}/{secret}/config"),
            api_client.patch(f"{KB}/{secret}/config", json={"updates": {"text_passage_tokens": 64}}),
            api_client.delete(f"{KB}/{secret}/config"),
            api_client.get(f"{KB}/{secret}/operations"),
            api_client.get(f"{KB}/{secret}/operations/{uuid.uuid4()}"),
            api_client.delete(f"{KB}/{secret}/operations/{uuid.uuid4()}"),
            api_client.post(f"{KB}/{secret}/operations/{uuid.uuid4()}/retry"),
            api_client.delete(f"{KB}/{secret}/operations/{uuid.uuid4()}/delete"),
            # The memory-bank routes refuse a knowledge bank, but only after its own hook: a caller
            # it rejects gets the rejection, never a 400 that says the bank is a knowledge bank.
            api_client.get(f"/v1/default/banks/{secret}/operations"),
            api_client.get(f"/v1/default/banks/{secret}/config"),
            api_client.delete(f"/v1/default/banks/{secret}"),
            api_client.delete(f"{KB}/{secret}"),
            api_client.post(KB, json={"bank_id": f"secret-{uuid.uuid4().hex[:8]}"}),
        ):
            r = await call
            assert r.status_code == 403 and r.json()["detail"] == "not yours", r.text
        assert (secret, KnowledgeBankWriteOperation.DELETE_KNOWLEDGE_BANK) in validator.seen
    finally:
        install_validator(None)
        await api_client.delete(f"{KB}/{secret}")


class RecordsCompletions(_Accepting):
    """Records the post-operation hooks, so a test can check each fires with its work's size."""

    def __init__(self) -> None:
        super().__init__({})
        self.searches: list = []
        self.ingests: list = []
        self.deletes: list = []

    async def on_knowledge_bank_search_complete(self, result) -> None:
        self.searches.append(result)

    async def on_knowledge_bank_ingest_complete(self, result) -> None:
        self.ingests.append(result)

    async def on_knowledge_bank_delete_complete(self, result) -> None:
        self.deletes.append(result)


async def test_completion_hooks_fire_with_their_work_size(api_client, kb, install_validator):  # noqa: F811
    """Search, ingest and delete each fire their completion hook with what the operation did:
    the passages committed, the passages removed, and what a search's results weigh."""
    validator = install_validator(RecordsCompletions())
    assert isinstance(validator, RecordsCompletions)
    try:
        r = await _upload(api_client, kb, [("red.png", _png((255, 0, 0)), "image/png")], [{"document_id": "red"}])
        assert r.is_success, r.text
        # An ingest fired, carrying the bank and at least one committed passage, and the document's
        # billable content size — for an image, its bytes at the media rate (so at least one token).
        assert validator.ingests, "ingest hook did not fire"
        assert all(i.bank_id == kb for i in validator.ingests)
        assert sum(i.passages for i in validator.ingests) >= 1
        assert sum(i.content_tokens for i in validator.ingests) >= 1

        # Traced or not, a search reports what its results weigh: the figure the trace calls tokens_used.
        r = await api_client.post(f"{KB}/{kb}/search", json={"query": "red", "trace": True})
        assert r.status_code == 200, r.text
        await _search(api_client, kb, query="red")
        traced, untraced = validator.searches[-2:]
        assert traced.bank_id == untraced.bank_id == kb
        assert traced.result_count == untraced.result_count == len(r.json()["results"]) >= 1
        assert traced.results_tokens == untraced.results_tokens == r.json()["trace"]["tokens_used"] > 0

        assert (await api_client.delete(f"{KB}/{kb}/documents/red")).status_code == 200
        assert validator.deletes, "delete hook did not fire"
        assert sum(d.passages for d in validator.deletes) >= 1
        assert sum(d.content_tokens for d in validator.deletes) >= 1
    finally:
        install_validator(None)


@dataclass
class SearchHooks:
    rerank: bool | None
    reranked: bool


class RecordsSearches(RecordsCompletions):
    """Also records the read gate's context, so a test sees both search hooks."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[KnowledgeBankReadContext] = []

    async def validate_knowledge_bank_read(self, ctx: KnowledgeBankReadContext) -> ValidationResult:
        self.reads.append(ctx)
        return ValidationResult.accept()


async def test_both_search_hooks_see_whether_the_search_is_reranked(api_client, kb, judge, install_validator):  # noqa: F811
    validator = install_validator(RecordsSearches())
    assert isinstance(validator, RecordsSearches)
    try:
        r = await api_client.post(f"{KB}/{kb}/ingest", json={"items": [{"document_id": "a", "text": "a blue note"}]})
        assert r.status_code == 200, r.text

        async def hooks(**body) -> SearchHooks:
            validator.reads.clear()
            validator.searches.clear()
            await _search(api_client, kb, **body)
            (read,) = [c for c in validator.reads if c.operation == KnowledgeBankReadOperation.SEARCH_KNOWLEDGE_BANK]
            (done,) = validator.searches
            return SearchHooks(rerank=read.rerank, reranked=done.reranked)

        # One hit: the search is to be reranked, but there is nothing to compare, so no request is sent.
        assert await hooks(query="blue") == SearchHooks(rerank=True, reranked=False)
        assert judge.requests == []
        r = await api_client.post(f"{KB}/{kb}/ingest", json={"items": [{"document_id": "b", "text": "another blue"}]})
        assert r.status_code == 200, r.text
        assert await hooks(query="blue") == SearchHooks(rerank=True, reranked=True)
        assert await hooks(query="blue", enable_reranking=False) == SearchHooks(rerank=False, reranked=False)
        assert judge.requests == [2]

        # Any other read carries no rerank decision.
        validator.reads.clear()
        assert (await api_client.get(f"{KB}/{kb}/documents")).status_code == 200
        assert [c.rerank for c in validator.reads] == [None]
    finally:
        install_validator(None)


class RaisesInCompletions(_Accepting):
    """Every completion hook raises — metering must stay best-effort: the operation still succeeds."""

    async def on_knowledge_bank_search_complete(self, result) -> None:
        raise RuntimeError("metering down")

    async def on_knowledge_bank_ingest_complete(self, result) -> None:
        raise RuntimeError("metering down")

    async def on_knowledge_bank_delete_complete(self, result) -> None:
        raise RuntimeError("metering down")


async def test_a_raising_completion_hook_does_not_fail_the_operation(api_client, kb, install_validator):  # noqa: F811
    """A metering extension that raises in a completion hook must not fail the ingest (whose
    passages are already committed, and whose hook fires inside the batch's retry try), the search,
    or the delete."""
    install_validator(RaisesInCompletions({}))
    try:
        r = await _upload(api_client, kb, [("red.png", _png((255, 0, 0)), "image/png")], [{"document_id": "red"}])
        assert r.is_success, r.text
        # The document is ready despite the ingest hook raising.
        doc = await api_client.get(f"{KB}/{kb}/documents/red")
        assert doc.status_code == 200 and doc.json()["status"] == "ready", doc.text
        # Search still returns (its helper asserts 200), delete still succeeds.
        await _search(api_client, kb, query="red")
        assert (await api_client.delete(f"{KB}/{kb}/documents/red")).status_code == 200
    finally:
        install_validator(None)


async def test_memory_bank_hooks_never_apply_to_a_knowledge_bank(api_client, install_validator, fake_embedder):  # noqa: F811
    install_validator(RejectsEveryMemoryBankHook({}))
    bank_id = f"kb-{uuid.uuid4().hex[:8]}"
    try:
        assert (await api_client.post(KB, json={"bank_id": bank_id})).status_code == 200
        r = await api_client.post(f"{KB}/{bank_id}/ingest", json={"items": [{"document_id": "d", "text": "red"}]})
        assert r.is_success, r.text
        assert (await api_client.get(f"{KB}/{bank_id}/documents/d")).status_code == 200
        assert bank_id in [b["bank_id"] for b in (await api_client.get(KB)).json()["banks"]]
        # Its background jobs are its own, under the knowledge-bank API: the memory hooks that reject
        # everything do not stop the owner from watching an ingest (a file upload always queues one).
        r = await _upload(api_client, bank_id, [("red.png", _png((255, 0, 0)), "image/png")], [{"document_id": "red"}])
        assert r.is_success, r.text
        r = await api_client.get(f"{KB}/{bank_id}/operations")
        assert r.status_code == 200 and r.json()["total"] > 0, r.text
        op_id = r.json()["operations"][0]["id"]
        assert (await api_client.get(f"{KB}/{bank_id}/operations/{op_id}")).status_code == 200
        # The memory-bank routes refuse a knowledge bank before any memory hook runs: a 400 that
        # points at the knowledge-bank API, not the memory hooks' 403.
        for call in (
            api_client.patch(f"/v1/default/banks/{bank_id}/config", json={"updates": {"retain_mission": "x"}}),
            api_client.get(f"/v1/default/banks/{bank_id}/operations"),
        ):
            r = await call
            assert r.status_code == 400 and "is a knowledge bank" in r.json()["detail"], r.text
        assert (await api_client.delete(f"{KB}/{bank_id}")).status_code == 200
    finally:
        install_validator(None)
        await api_client.delete(f"{KB}/{bank_id}")


@pytest.mark.parametrize("declares_scope", [False, True])
async def test_the_bank_list_shows_only_what_the_validator_allows(
    api_client,
    install_validator,
    declares_scope,
    fake_embedder,  # noqa: F811
):
    tag = uuid.uuid4().hex[:8]
    ids = [f"kb-{tag}-open", f"kb-{tag}-secret"]
    for bank_id in ids:
        assert (await api_client.post(KB, json={"bank_id": bank_id})).status_code == 200
    try:
        # A validator either declares the allowed ids up front, or filters the whole list.
        install_validator(HidesSecretKnowledgeBanks(BankListScope(bank_ids=[ids[0]]) if declares_scope else None))
        page = (await api_client.get(KB, params={"q": tag})).json()
        assert [b["bank_id"] for b in page["banks"]] == [ids[0]] and page["total"] == 1
        assert (await api_client.get(KB, params={"q": tag, "offset": 1})).json() == {
            **page,
            "banks": [],
            "offset": 1,
        }
    finally:
        install_validator(None)
        for bank_id in ids:
            await api_client.delete(f"{KB}/{bank_id}")


async def test_reflect_leaves_out_a_linked_bank_the_caller_cannot_read(
    api_client,
    memory,
    kb,  # noqa: F811
    request_context,
    install_validator,
):
    from hindsight_api.engine.reflect.tools import tool_recall

    secret = f"secret-{uuid.uuid4().hex[:8]}"
    assert (await api_client.post(KB, json={"bank_id": secret})).status_code == 200
    mem_bank = f"mem-{uuid.uuid4().hex[:8]}"
    try:
        for bank_id, doc in ((kb, "open"), (secret, "hidden")):
            await _upload(api_client, bank_id, [(f"{doc}.png", _png((255, 0, 0)), "image/png")], [{"document_id": doc}])
        await api_client.post(f"/v1/default/banks/{mem_bank}/memories", json={"items": [{"content": "Red cars."}]})
        r = await api_client.patch(
            f"/v1/default/banks/{mem_bank}/config", json={"updates": {"knowledge_banks": [kb, secret]}}
        )
        assert r.status_code == 200, r.text
        validator = install_validator(HidesSecretKnowledgeBanks())
        assert isinstance(validator, HidesSecretKnowledgeBanks)

        # Reflect's recall tool runs internally, but the linked banks are checked as the caller.
        internal = replace(request_context, internal=True)
        linked = await tool_recall(memory, mem_bank, "red", internal, include_documents=True)
        assert [d["document_id"] for d in linked["documents"]] == ["open"]
        assert (secret, KnowledgeBankReadOperation.SEARCH_KNOWLEDGE_BANK) in validator.seen
    finally:
        install_validator(None)
        await memory.delete_bank(mem_bank, request_context=request_context)
        await api_client.delete(f"{KB}/{secret}")


# --- ingestion strategies ------------------------------------------------------------------------


class Unbundle(IngestExtension):
    """A JSON file of {name: text} becomes one raw Markdown file per entry."""

    async def ingest(self, file: IngestFile) -> IngestOutput:
        return IngestOutput(
            files=[
                OutputFile(name=name, data=text.encode(), filename=f"{name}.md", content_type="text/markdown")
                for name, text in json.loads(file.data).items()
            ]
        )


class LinePassages(IngestExtension):
    """Already chunked: one text passage per non-empty line, prefixed by its ``prefix`` setting."""

    version = "test-1"

    async def ingest(self, file: IngestFile) -> IngestOutput:
        lines = [line for line in file.data.decode().splitlines() if line.strip()]
        prefix = self.settings["prefix"]
        return IngestOutput(passages=[OutputPassage(modality="text", text=f"{prefix} {x}") for x in lines])


class PassagesWithoutOriginal(IngestExtension):
    """One text passage per line, and the upload is not kept: the passages are all the bank needs."""

    async def ingest(self, file: IngestFile) -> IngestOutput:
        lines = [line for line in file.data.decode().splitlines() if line.strip()]
        return IngestOutput(passages=[OutputPassage(modality="text", text=x) for x in lines], keep_original=False)


class DrawsViews(IngestExtension):
    """A JSON file {"view_of": name or null, "colors": [[r, g, b], ...]}: one picture per color, each marked as
    a view of ``view_of``, the way a 3D model is drawn from several corners."""

    version = "test-1"

    async def ingest(self, file: IngestFile) -> IngestOutput:
        spec = json.loads(file.data)
        return IngestOutput(
            passages=[
                OutputPassage(modality="image", data=_png(tuple(c)), mime="image/png", view_of=spec["view_of"])
                for c in spec["colors"]
            ]
        )


class EmitsAnUnreadableFile(IngestExtension):
    async def ingest(self, file: IngestFile) -> IngestOutput:
        return IngestOutput(files=[OutputFile(name="x", data=b"\x00", filename="x.bin")])


def _entry(cls: type, **settings) -> dict:
    return {"extension": f"{__name__}:{cls.__name__}", "settings": settings}


STRATEGIES = {
    # .bundle files are unpacked; .log files are chunked by the extension, by extension or content type.
    "assets": {
        ".bundle": _entry(Unbundle),
        "text/x-log": _entry(LinePassages, prefix="LOG"),
        ".views": _entry(DrawsViews),
    },
    "other-prefix": {".log": _entry(LinePassages, prefix="OTHER")},
    "broken": {".bundle": _entry(EmitsAnUnreadableFile)},
    "passages-only": {".model": _entry(PassagesWithoutOriginal)},
}


@pytest.fixture
def strategies(monkeypatch):
    def configure(default: str | None = None) -> None:
        monkeypatch.setenv("HINDSIGHT_API_KB_INGEST_STRATEGIES", json.dumps(STRATEGIES))
        if default:
            monkeypatch.setenv("HINDSIGHT_API_KB_INGEST_DEFAULT_STRATEGY", default)
        else:
            monkeypatch.delenv("HINDSIGHT_API_KB_INGEST_DEFAULT_STRATEGY", raising=False)
        clear_config_cache()

    configure()
    yield configure
    monkeypatch.delenv("HINDSIGHT_API_KB_INGEST_STRATEGIES")
    monkeypatch.delenv("HINDSIGHT_API_KB_INGEST_DEFAULT_STRATEGY", raising=False)
    clear_config_cache()


def _passages(detail: dict) -> list[str]:
    return [p["text"] for p in detail["passages"]]


async def test_a_strategy_applies_only_when_chosen(api_client, kb, strategies):  # noqa: F811
    log = b"boot ok\n\nred alert raised\n"
    # Nothing chosen: we chunk the file, whatever the strategies map.
    await _upload(api_client, kb, [("app.log", log, "text/x-log")], [{"document_id": "plain"}])
    plain = (await api_client.get(f"{KB}/{kb}/documents/plain")).json()
    assert plain["passages"] and not any(t.startswith("LOG") for t in _passages(plain))

    # Chosen on the item: the extension its type maps to chunks it, with that entry's settings.
    await _upload(api_client, kb, [("app.log", log, "text/x-log")], [{"document_id": "log", "strategy": "assets"}])
    assert _passages((await api_client.get(f"{KB}/{kb}/documents/log")).json()) == [
        "LOG boot ok",
        "LOG red alert raised",
    ]

    # A type the chosen strategy does not map is chunked by us, as with no strategy.
    r = await api_client.post(
        f"{KB}/{kb}/ingest", json={"items": [{"document_id": "t", "text": "red", "strategy": "assets"}]}
    )
    assert r.is_success, r.text
    assert _passages((await api_client.get(f"{KB}/{kb}/documents/t")).json()) == ["red"]

    # An unknown name is refused before anything is stored.
    r = await api_client.post(f"{KB}/{kb}/ingest", json={"items": [{"text": "x", "strategy": "nope"}]})
    assert r.status_code == 400 and "unknown ingestion strategy 'nope'" in r.json()["detail"]


async def test_the_server_default_strategy_applies_unless_the_item_names_another(api_client, kb, strategies):  # noqa: F811
    strategies(default="assets")
    log = b"one\ntwo\n"
    await _upload(api_client, kb, [("a.log", log, "text/x-log")], [{"document_id": "default"}])
    assert _passages((await api_client.get(f"{KB}/{kb}/documents/default")).json()) == ["LOG one", "LOG two"]
    await _upload(
        api_client, kb, [("a.log", log, "text/x-log")], [{"document_id": "named", "strategy": "other-prefix"}]
    )
    assert _passages((await api_client.get(f"{KB}/{kb}/documents/named")).json()) == ["OTHER one", "OTHER two"]


async def test_an_extension_unpacks_a_file_into_documents_we_chunk(api_client, kb, strategies):  # noqa: F811
    bundle = json.dumps({"keys": "API keys expire after 90 days.", "red": "The red car is fast."}).encode()
    opts = [{"document_id": "pack", "strategy": "assets"}]
    r = await _upload(api_client, kb, [("pack.bundle", bundle, "application/octet-stream")], opts)
    assert r.is_success, r.text  # a type only the extension reads is accepted
    docs = {d["document_id"]: d for d in (await api_client.get(f"{KB}/{kb}/documents")).json()["documents"]}
    assert set(docs) == {"pack", "pack/keys", "pack/red"}
    assert docs["pack"]["status"] == "ready" and docs["pack"]["passage_count"] == 0
    assert docs["pack/keys"]["status"] == "ready" and docs["pack/keys"]["filename"] == "keys.md"
    assert docs["pack/keys"]["source_document_id"] == "pack" and docs["pack"]["source_document_id"] is None
    hits = await _search(api_client, kb, query="red")
    assert hits[0]["document_id"] == "pack/red"

    # Ingested again with one entry fewer, the document it no longer holds is gone.
    smaller = json.dumps({"keys": "API keys expire after 90 days."}).encode()
    await _upload(api_client, kb, [("pack.bundle", smaller, "application/octet-stream")], opts)
    docs = (await api_client.get(f"{KB}/{kb}/documents")).json()["documents"]
    assert {d["document_id"] for d in docs} == {"pack", "pack/keys"}

    # Deleting the source deletes what was split out of it.
    assert (await api_client.delete(f"{KB}/{kb}/documents/pack")).status_code == 200
    assert (await api_client.get(f"{KB}/{kb}/documents")).json()["documents"] == []


async def test_a_raw_file_we_cannot_chunk_fails_its_source_with_the_reason(api_client, kb, strategies):  # noqa: F811
    opts = [{"document_id": "pack", "strategy": "broken"}]
    await _upload(api_client, kb, [("pack.bundle", b"{}", "application/octet-stream")], opts)
    doc = (await api_client.get(f"{KB}/{kb}/documents/pack")).json()
    assert doc["status"] == "failed" and "unsupported file type" in doc["error"]


async def test_an_extension_can_keep_its_passages_and_not_the_original(api_client, memory, kb, strategies, monkeypatch):  # noqa: F811
    deleted: list[str] = []
    real_delete = memory._file_storage.delete

    async def delete(key: str) -> None:
        deleted.append(key)
        await real_delete(key)

    monkeypatch.setattr(memory._file_storage, "delete", delete)
    model = b"a red chair\na wooden table\n"
    # A slash in the id, as a document named after where its original lives.
    doc_id = "s3://assets/props/chair.model"
    opts = [{"document_id": doc_id, "strategy": "passages-only"}]
    await _upload(api_client, kb, [("chair.model", model, "application/octet-stream")], opts)

    # Ready and searchable from its passages; the upload itself is gone from storage.
    detail = (await api_client.get(f"{KB}/{kb}/documents/{doc_id}")).json()
    assert detail["status"] == "ready", detail
    assert _passages(detail) == ["a red chair", "a wooden table"]
    assert detail["has_original"] is False
    assert (await api_client.get(f"{KB}/{kb}/documents/{doc_id}/file")).status_code == 404
    assert len(deleted) == 1
    with pytest.raises(FileNotFoundError):
        await memory._file_storage.retrieve(deleted[0])
    assert [r["document_id"] for r in await _search(api_client, kb, query="chair")] == [doc_id]

    # The same file again is recognised as unchanged, though its original is not there to compare.
    again = await _upload(api_client, kb, [("chair.model", model, "application/octet-stream")], opts)
    assert again.json()["unchanged_document_ids"] == [doc_id], again.text

    # A changed file is ingested again, and its upload dropped the same way.
    await _upload(api_client, kb, [("chair.model", b"a blue chair\n", "application/octet-stream")], opts)
    detail = (await api_client.get(f"{KB}/{kb}/documents/{doc_id}")).json()
    assert _passages(detail) == ["a blue chair"] and detail["has_original"] is False
    assert len(deleted) == 2


@pytest.fixture
def after_commit(memory, monkeypatch):
    """Runs something between the commit of a document's passages and the drop of its original."""
    store = get_knowledge_service(memory).store
    real = store.replace_passages

    def configure(change_items=lambda items: items, then=None) -> None:
        async def commit(bank_id, items):
            done = await real(bank_id, change_items(items))
            if then:
                await then(store, bank_id, items)
            return done

        monkeypatch.setattr(store, "replace_passages", commit)

    return configure


async def _ingest_model(api_client, memory, kb, text: bytes = b"a red chair\na wooden table\n"):  # noqa: F811
    opts = [{"document_id": "m", "strategy": "passages-only"}]
    await _upload(api_client, kb, [("chair.model", text, "application/octet-stream")], opts)
    return (await get_knowledge_service(memory).store.get_documents(kb, ["m"]))["m"]


async def test_the_original_stays_when_the_committed_document_is_short(  # noqa: F811
    api_client, memory, kb, strategies, after_commit
):
    # Two copies of one task running at once can lose staged pieces: the original is then the only whole copy.
    after_commit(change_items=lambda items: [replace(i, passages=i.passages[:-1]) for i in items])
    doc = await _ingest_model(api_client, memory, kb)
    assert doc.status == "ready" and doc.passage_count == 1
    assert doc.storage_key and await memory._file_storage.retrieve(doc.storage_key)


async def test_the_original_stays_when_staged_pieces_were_lost_but_the_count_says_otherwise(  # noqa: F811
    api_client, memory, kb, strategies, after_commit
):
    # A store may record the count the commit announced, so the passages themselves are what is checked.
    async def lose_one(store, bank_id, items):
        async with (await store._pool()).acquire() as conn:
            await conn.execute(f"DELETE FROM {fq_table('kb_passages')} WHERE bank_id = $1 AND idx = 0", bank_id)

    after_commit(then=lose_one)
    doc = await _ingest_model(api_client, memory, kb)
    assert doc.status == "ready" and doc.passage_count == 2
    assert await memory._file_storage.retrieve(doc.storage_key)


async def test_a_newer_upload_is_not_dropped_for_the_version_before_it(  # noqa: F811
    api_client, memory, kb, strategies, after_commit
):
    newer = "kb/files/newer/chair.model"
    await memory._file_storage.store(b"newer", newer)

    async def upload_lands(store, bank_id, items):
        async with (await store._pool()).acquire() as conn:
            await conn.execute(
                f"UPDATE {fq_table('kb_documents')} SET storage_key = $1, status = 'pending' "
                "WHERE bank_id = $2 AND document_id = 'm'",
                newer,
                bank_id,
            )

    after_commit(then=upload_lands)
    doc = await _ingest_model(api_client, memory, kb)
    assert (doc.storage_key, doc.status) == (newer, "pending")
    assert await memory._file_storage.retrieve(newer) == b"newer"


async def test_a_document_is_ready_when_its_original_cannot_be_dropped(  # noqa: F811
    api_client, memory, kb, strategies, monkeypatch
):
    store = get_knowledge_service(memory).store
    real = store.set_statuses

    async def set_statuses(bank_id, updates):
        if any(u.drop_file for u in updates):
            raise RuntimeError("database away")
        return await real(bank_id, updates)

    monkeypatch.setattr(store, "set_statuses", set_statuses)
    doc = await _ingest_model(api_client, memory, kb)
    assert doc.status == "ready" and doc.passage_count == 2
    assert await memory._file_storage.retrieve(doc.storage_key)


async def test_a_document_ingested_in_staged_pieces_drops_its_original(  # noqa: F811
    api_client, memory, kb, strategies, monkeypatch, memory_budget_mb
):
    memory_budget_mb(1)
    store = get_knowledge_service(memory).store
    pieces: list[int] = []
    real = store.stage_passages

    async def spy(bank_id, items):
        pieces.extend(len(i.passages) for i in items)
        return await real(bank_id, items)

    monkeypatch.setattr(store, "stage_passages", spy)
    lines = "\n".join(f"part {n} " + "word " * 400 for n in range(1000))  # ~2 MB
    doc = await _ingest_model(api_client, memory, kb, lines.encode())
    assert pieces and doc.status == "ready" and doc.passage_count == 1000 > sum(pieces)
    assert doc.storage_key is None


async def test_an_extension_keeps_the_original_unless_it_says_otherwise(api_client, kb, strategies):  # noqa: F811
    opts = [{"document_id": "log", "strategy": "assets"}]
    await _upload(api_client, kb, [("app.log", b"boot ok\n", "text/x-log")], opts)
    detail = (await api_client.get(f"{KB}/{kb}/documents/log")).json()
    assert detail["status"] == "ready" and detail["has_original"] is True
    assert (await api_client.get(f"{KB}/{kb}/documents/log/file")).content == b"boot ok\n"


def test_only_passages_can_leave_the_original_behind():
    IngestOutput(passages=[], keep_original=False)
    with pytest.raises(ValueError, match="keep_original=False applies to passages"):
        IngestOutput(files=[], keep_original=False)


def test_strategies_are_parsed_and_matched_by_extension_or_content_type():
    parsed = ingest_strategy.parse_strategies(
        {"zip": {".ZIP": {"extension": "m:C"}, "application/zip": {"extension": "m:C", "settings": {"a": 1}}}}
    )["zip"]
    assert parsed.handler_for("application/octet-stream", "assets.zip").settings == {}
    assert parsed.handler_for("application/zip; charset=binary", None).settings == {"a": 1}
    assert parsed.handler_for("text/plain", "notes.txt") is None
    with pytest.raises(ValueError, match="needs an 'extension'"):
        ingest_strategy.parse_strategies({"zip": {".zip": {}}})
    with pytest.raises(ValueError, match="either files or passages"):
        IngestOutput()


async def test_a_split_document_stays_ready_when_another_document_of_its_batch_fails(
    api_client,
    kb,  # noqa: F811
    strategies,
    fake_embedder,  # noqa: F811
    monkeypatch,
):
    import aiohttp

    real = fake_embedder.embed_documents

    async def down_for_b(items):
        if any("bravo" in (i.text or "") for i in items):
            raise aiohttp.ClientConnectionError("embedder down")
        return await real(items)

    monkeypatch.setattr(fake_embedder, "embed_documents", down_for_b)
    items = [
        {
            "document_id": "pack",
            "text": json.dumps({"a": "alpha red"}),
            "filename": "pack.bundle",
            "strategy": "assets",
        },
        {"document_id": "b", "text": "bravo blue"},
    ]
    r = await api_client.post(f"{KB}/{kb}/ingest", json={"items": items})
    assert r.status_code == 503, r.text
    # The split committed before the embedder went down on "b": it is not reset by that failure.
    statuses = {d: (await api_client.get(f"{KB}/{kb}/documents/{d}")).json()["status"] for d in ("pack", "b")}
    assert statuses == {"pack": "ready", "b": "failed"}


async def test_views_an_extension_marks_come_back_as_one_result(api_client, kb, strategies):  # noqa: F811
    """Three red pictures marked as views of one model are one search result; three unmarked red pictures of
    another file are three. The document keeps every view, and the trace points each left-out view at the
    result that shows its model."""
    reds = [[255, 0, 0], [250, 10, 10], [245, 20, 20]]
    for document_id, view_of in (("model", "model"), ("frames", None)):
        spec = json.dumps({"view_of": view_of, "colors": reds}).encode()
        await _upload(
            api_client,
            kb,
            [(f"{document_id}.views", spec, "application/json")],
            [{"document_id": document_id, "strategy": "assets"}],
        )
    detail = (await api_client.get(f"{KB}/{kb}/documents/model")).json()
    assert [p["view_of"] for p in detail["passages"]] == ["model"] * 3

    r = await api_client.post(f"{KB}/{kb}/search", json={"query": "red", "trace": True})
    assert r.status_code == 200, r.text
    found = r.json()
    assert sorted(h["document_id"] for h in found["results"]) == ["frames", "frames", "frames", "model"]
    # A client finds the other views of a result by its view_of, among the document's passages.
    assert {h["document_id"]: h["view_of"] for h in found["results"]} == {"frames": None, "model": "model"}
    model_rank = next(n for n, h in enumerate(found["results"], 1) if h["document_id"] == "model")
    traced = [h for h in found["trace"]["hits"] if h["document_id"] == "model"]
    assert [h["outcome"] for h in traced].count("returned") == 1
    returned = next(h for h in traced if h["outcome"] == "returned")
    assert returned["result_rank"] == model_rank
    left_out = [h for h in traced if h["outcome"] == "merged"]
    assert len(left_out) == 2 and all(h["merged_into_rank"] == returned["rank"] for h in left_out)


async def test_a_search_of_views_holds_as_many_things_as_its_depth(api_client, kb, strategies, monkeypatch):  # noqa: F811
    """Two models, each three identical pictures, so a model's views rank side by side. Two pictures deep holds
    one model; the search sees two views per thing, asks again four deep, and returns both models once each."""
    from hindsight_api.knowledge import service as service_module

    for document_id, color in (("a", [255, 0, 0]), ("b", [235, 30, 30])):
        spec = json.dumps({"view_of": "model", "colors": [color] * 3}).encode()
        await _upload(
            api_client,
            kb,
            [(f"{document_id}.views", spec, "application/json")],
            [{"document_id": document_id, "strategy": "assets"}],
        )
    monkeypatch.setitem(service_module.SEARCH_CANDIDATES, "mid", 2)
    r = await api_client.post(f"{KB}/{kb}/search", json={"query": "red", "budget": "mid", "trace": True})
    assert r.status_code == 200, r.text
    found = r.json()
    assert sorted(h["document_id"] for h in found["results"]) == ["a", "b"]
    # The trace describes the deeper search alone: each candidate once, not both searches' lists together.
    for arm in found["trace"]["candidate_searches"]:
        seen = [(h["document_id"], h["index"]) for h in arm["results"]]
        assert len(seen) == len(set(seen)), arm
    traced = [(h["document_id"], h["index"]) for h in found["trace"]["hits"]]
    assert len(traced) == len(set(traced))
    returned = {h["document_id"]: h["rank"] for h in found["trace"]["hits"] if h["outcome"] == "returned"}
    for h in found["trace"]["hits"]:
        if h["outcome"] == "merged":
            assert h["merged_into_rank"] == returned[h["document_id"]]


async def test_a_view_name_with_a_nul_is_stored_without_it(api_client, kb, strategies):  # noqa: F811
    """Postgres text cannot hold NUL. A ``view_of`` an extension read out of a binary file may carry one; it is
    stripped like a passage's text, so the ingest succeeds and the views still group."""
    spec = json.dumps({"view_of": "mesh\u0000", "colors": [[255, 0, 0], [250, 10, 10]]}).encode()
    await _upload(api_client, kb, [("m.views", spec, "application/json")], [{"document_id": "m", "strategy": "assets"}])
    detail = (await api_client.get(f"{KB}/{kb}/documents/m")).json()
    assert detail["status"] == "ready", detail
    assert [p["view_of"] for p in detail["passages"]] == ["mesh", "mesh"]
    r = await api_client.post(f"{KB}/{kb}/search", json={"query": "red"})
    assert [h["document_id"] for h in r.json()["results"]] == ["m"]
