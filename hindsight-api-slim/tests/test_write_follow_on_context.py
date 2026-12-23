"""The validator can tell housekeeping the engine queues from a caller's request.

After a retain, import or delete, the engine queues consolidation, graph
maintenance and vector-index maintenance itself. Those reach the operation
validator with ``caller_requested=False``, so it can let a caller's permitted
write bring them along while still treating a caller who asks for the same
operation (the consolidate endpoint) as asking for a whole-bank change."""

import uuid

import pytest

from hindsight_api.extensions import OperationValidatorExtension, ValidationResult
from hindsight_api.extensions.operation_validator import BankWriteOperation
from hindsight_api.models import RequestContext


class _Recording(OperationValidatorExtension):
    def __init__(self):
        super().__init__({})
        self.writes: list[tuple[str, bool]] = []

    async def validate_retain(self, ctx):
        return ValidationResult.accept()

    async def validate_recall(self, ctx):
        return ValidationResult.accept()

    async def validate_reflect(self, ctx):
        return ValidationResult.accept()

    async def validate_bank_write(self, ctx):
        self.writes.append((str(ctx.operation), ctx.caller_requested))
        return ValidationResult.accept()


@pytest.fixture
async def recording(memory):
    bank_id = f"follow-on-{uuid.uuid4().hex[:8]}"
    await memory.submit_async_retain(
        bank_id=bank_id, contents=[{"content": "A note."}], request_context=RequestContext()
    )
    original = memory._operation_validator
    validator = _Recording()
    memory._operation_validator = validator
    try:
        yield bank_id, validator
    finally:
        memory._operation_validator = original


async def test_queued_consolidation_is_not_the_callers_request(memory, recording):
    bank_id, validator = recording
    await memory.submit_async_consolidation(bank_id=bank_id, request_context=RequestContext())
    assert validator.writes == [(BankWriteOperation.SUBMIT_ASYNC_CONSOLIDATION.value, False)]


async def test_asked_for_consolidation_is_the_callers_request(memory, recording):
    bank_id, validator = recording
    await memory.submit_async_consolidation(bank_id=bank_id, request_context=RequestContext(), caller_requested=True)
    assert validator.writes == [(BankWriteOperation.SUBMIT_ASYNC_CONSOLIDATION.value, True)]


async def test_graph_maintenance_is_always_queued_by_the_engine(memory, recording):
    bank_id, validator = recording
    await memory.submit_async_graph_maintenance(bank_id=bank_id, request_context=RequestContext(), force_sweep=True)
    assert (BankWriteOperation.SUBMIT_ASYNC_GRAPH_MAINTENANCE.value, False) in validator.writes


def test_a_write_is_the_callers_request_by_default():
    from hindsight_api.extensions import BankWriteContext

    ctx = BankWriteContext(bank_id="b", operation=BankWriteOperation.DELETE_DOCUMENT, request_context=RequestContext())
    assert ctx.caller_requested is True
