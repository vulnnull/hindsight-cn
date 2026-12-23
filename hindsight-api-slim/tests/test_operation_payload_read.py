"""An operation's submitted payload is authorized apart from its status.

For a retain the payload is the text itself, so a validator can let a caller
see that an operation ran (status, counts, errors) while refusing what it was
given (``GET_OPERATION_PAYLOAD``)."""

import uuid

import pytest

from hindsight_api.extensions import (
    BankReadOperation,
    OperationValidationError,
    OperationValidatorExtension,
    ValidationResult,
)
from hindsight_api.models import RequestContext


class _NoPayloads(OperationValidatorExtension):
    def __init__(self):
        super().__init__({})
        self.reads: list[str] = []

    async def validate_retain(self, ctx):
        return ValidationResult.accept()

    async def validate_recall(self, ctx):
        return ValidationResult.accept()

    async def validate_reflect(self, ctx):
        return ValidationResult.accept()

    async def validate_bank_read(self, ctx):
        self.reads.append(str(ctx.operation))
        if ctx.operation == BankReadOperation.GET_OPERATION_PAYLOAD:
            return ValidationResult.reject("no payloads", status_code=403)
        return ValidationResult.accept()


@pytest.fixture
async def no_payloads(memory):
    original = memory._operation_validator
    validator = _NoPayloads()
    memory._operation_validator = validator
    try:
        yield validator
    finally:
        memory._operation_validator = original


async def test_status_is_allowed_while_the_payload_is_refused(memory, no_payloads):
    bank_id = f"op-payload-{uuid.uuid4().hex[:8]}"
    ctx = RequestContext()
    op = await memory.submit_async_retain(
        bank_id=bank_id, contents=[{"content": "A private note."}], request_context=ctx
    )

    status = await memory.get_operation_status(bank_id, op["operation_id"], request_context=ctx)
    assert status["operation_id"] == op["operation_id"]
    assert "get_operation_payload" not in no_payloads.reads

    with pytest.raises(OperationValidationError) as e:
        await memory.get_operation_status(bank_id, op["operation_id"], request_context=ctx, include_payload=True)
    assert e.value.status_code == 403
