"""A tag-scoped caller may be let through three whole-bank reads, and only those.

A caller confined to a tag scope is refused reads answered for the whole bank.
The operation validator's ``allows_bank_wide_read`` can let one through for the
bank's statistics, its operation list and its webhook list (e.g. for someone who
runs the bank without reading every memory in it). Everything else whole-bank,
such as the audit log, stays refused whatever the hook returns.

Also: ``present_bank_list`` decides how the listed banks are shown, so a
validator can list a bank by name without saying what it's for."""

import uuid

import pytest

from hindsight_api.extensions import (
    OperationValidationError,
    OperationValidatorExtension,
    ValidationResult,
)
from hindsight_api.models import RequestContext


class _Scoped(OperationValidatorExtension):
    """Confines every caller to writing ``team:a``; may allow whole-bank reads."""

    def __init__(self, allow: bool):
        super().__init__({})
        self.allow = allow
        self.asked: list[str] = []

    async def validate_retain(self, ctx):
        return ValidationResult.accept()

    async def validate_recall(self, ctx):
        return ValidationResult.accept()

    async def validate_reflect(self, ctx):
        return ValidationResult.accept()

    async def resolve_write_tag_scope(self, ctx):
        return ["team:a"]

    async def allows_bank_wide_read(self, ctx):
        self.asked.append(str(ctx.operation))
        return self.allow


@pytest.fixture
async def bank(memory):
    bank_id = f"bank-wide-{uuid.uuid4().hex[:8]}"
    await memory.submit_async_retain(
        bank_id=bank_id, contents=[{"content": "A note.", "tags": ["team:a"]}], request_context=RequestContext()
    )
    return bank_id


@pytest.fixture
def scoped(memory):
    original = memory._operation_validator

    def install(allow: bool) -> _Scoped:
        validator = _Scoped(allow)
        memory._operation_validator = validator
        return validator

    yield install
    memory._operation_validator = original


async def _reads(memory, bank_id, ctx):
    await memory.get_bank_stats(bank_id, request_context=ctx)
    await memory.list_operations(bank_id, request_context=ctx)
    await memory.list_webhooks(bank_id, request_context=ctx)


async def test_a_scoped_caller_is_refused_the_whole_bank_reads_by_default(memory, bank, scoped):
    scoped(allow=False)
    ctx = RequestContext()
    for read in (memory.get_bank_stats, memory.list_operations, memory.list_webhooks):
        with pytest.raises(OperationValidationError) as e:
            await read(bank, request_context=ctx)
        assert e.value.status_code == 403


async def test_the_validator_lets_a_scoped_caller_read_counts_operations_and_webhooks(memory, bank, scoped):
    validator = scoped(allow=True)
    await _reads(memory, bank, RequestContext())
    assert validator.asked == ["get_bank_stats", "list_operations", "list_webhooks"]


async def test_the_audit_log_stays_refused_whatever_the_validator_says(memory, bank, scoped):
    validator = scoped(allow=True)
    with pytest.raises(OperationValidationError) as e:
        await memory.list_audit_logs(bank, request_context=RequestContext())
    assert e.value.status_code == 403
    assert validator.asked == []


class _NameOnly(OperationValidatorExtension):
    """Shows every bank's name but not what it's for."""

    def __init__(self):
        super().__init__({})

    async def validate_retain(self, ctx):
        return ValidationResult.accept()

    async def validate_recall(self, ctx):
        return ValidationResult.accept()

    async def validate_reflect(self, ctx):
        return ValidationResult.accept()

    async def present_bank_list(self, ctx):
        return [{**b, "mission": None} for b in ctx.banks]


async def test_the_validator_presents_the_bank_list(memory, bank):
    ctx = RequestContext()
    await memory.set_bank_mission(bank, "A purpose worth hiding.", request_context=ctx)
    listed = await memory.list_banks(request_context=ctx, search_query=bank)
    assert [b["mission"] for b in listed["banks"] if b["bank_id"] == bank] == ["A purpose worth hiding."]

    original = memory._operation_validator
    memory._operation_validator = _NameOnly()
    try:
        listed = await memory.list_banks(request_context=ctx, search_query=bank)
    finally:
        memory._operation_validator = original
    (entry,) = [b for b in listed["banks"] if b["bank_id"] == bank]
    assert entry["mission"] is None
