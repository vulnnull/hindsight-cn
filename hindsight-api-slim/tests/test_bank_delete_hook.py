"""``on_bank_delete_complete`` runs once a bank is gone, and only then.

Clearing a bank's memories shares the delete's validation, so an extension that
cleaned up its own per-bank state there would lose it for a bank that remains."""

import uuid

import pytest

from hindsight_api.extensions import BankDeleteResult, OperationValidatorExtension, ValidationResult
from hindsight_api.extensions.operation_validator import OperationValidationError
from hindsight_api.models import RequestContext


class _Recording(OperationValidatorExtension):
    def __init__(self, memory):
        super().__init__({})
        self.memory = memory
        self.deleted: list[tuple[str, bool]] = []
        self.refuse = False
        self.fail = False

    async def validate_retain(self, ctx):
        return ValidationResult.accept()

    async def validate_recall(self, ctx):
        return ValidationResult.accept()

    async def validate_reflect(self, ctx):
        return ValidationResult.accept()

    async def validate_bank_write(self, ctx):
        return ValidationResult.reject("no", status_code=403) if self.refuse else ValidationResult.accept()

    async def on_bank_delete_complete(self, result: BankDeleteResult) -> None:
        async with self.memory._pool.acquire() as conn:
            exists = await conn.fetchval("SELECT 1 FROM banks WHERE bank_id = $1", result.bank_id)
        self.deleted.append((result.bank_id, bool(exists)))
        if self.fail:
            raise RuntimeError("hook down")


@pytest.fixture
async def recording(memory):
    bank_id = f"delete-hook-{uuid.uuid4().hex[:8]}"
    await memory._ensure_bank_exists(bank_id, RequestContext())
    original = memory._operation_validator
    validator = _Recording(memory)
    memory._operation_validator = validator
    try:
        yield bank_id, validator
    finally:
        memory._operation_validator = original


async def test_runs_after_the_bank_is_gone(memory, recording):
    bank_id, validator = recording
    await memory.delete_bank(bank_id, request_context=RequestContext())
    assert validator.deleted == [(bank_id, False)]


@pytest.mark.parametrize("fact_type", [None, "world"])
async def test_clearing_memories_does_not_run_it(memory, recording, fact_type):
    bank_id, validator = recording
    await memory.delete_bank(bank_id, fact_type=fact_type, delete_bank_profile=False, request_context=RequestContext())
    assert validator.deleted == []


async def test_a_refused_delete_does_not_run_it(memory, recording):
    bank_id, validator = recording
    validator.refuse = True
    with pytest.raises(OperationValidationError):
        await memory.delete_bank(bank_id, request_context=RequestContext())
    assert validator.deleted == []


async def test_a_failing_hook_does_not_fail_the_delete_and_repeating_it_retries(memory, recording):
    bank_id, validator = recording
    validator.fail = True
    result = await memory.delete_bank(bank_id, request_context=RequestContext())
    assert result["bank_deleted"] is True
    await memory.delete_bank(bank_id, request_context=RequestContext())
    assert validator.deleted == [(bank_id, False), (bank_id, False)]


async def test_runs_for_a_knowledge_bank_too(memory, recording):
    """The knowledge-bank service validates its own delete, then deletes through the engine."""
    bank_id, validator = recording
    await memory.delete_bank(bank_id, request_context=RequestContext(), _knowledge_bank=True)
    assert validator.deleted == [(bank_id, False)]
