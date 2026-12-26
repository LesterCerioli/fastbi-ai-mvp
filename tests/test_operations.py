import asyncio

import pytest

from freellm.operations import (
    InvalidOperationTransitionError,
    OperationConcurrencyLimitError,
    OperationManager,
    OperationNotFoundError,
    OperationState,
    OperationValidationError,
)


@pytest.mark.asyncio
async def test_operation_has_unique_id_valid_state_and_initial_timestamps():
    manager = OperationManager()
    first = await manager.create(request_id="req-1", metadata={"kind": "analysis"})
    second = await manager.create()

    assert first.operation_id != second.operation_id
    assert first.state is OperationState.QUEUED
    assert first.created_at == first.updated_at
    assert first.started_at is None
    assert first.completed_at is None
    assert first.request_id == "req-1"
    assert first.metadata == {"kind": "analysis"}
    assert first.history[0].to_state is OperationState.QUEUED


@pytest.mark.asyncio
async def test_full_lifecycle_records_timestamps_and_history():
    manager = OperationManager()
    op = await manager.create()
    await manager.receive(op.operation_id)
    processing = await manager.start_processing(op.operation_id)
    assert processing.started_at is not None
    assert processing.attempts == 1

    completed = await manager.complete(op.operation_id, {"answer": "ok"})
    assert completed.state is OperationState.COMPLETED
    assert completed.result == {"answer": "ok"}
    assert completed.completed_at is not None
    assert completed.error is None
    assert completed.is_terminal
    assert [event.to_state for event in completed.history] == [
        OperationState.QUEUED,
        OperationState.RECEIVED,
        OperationState.PROCESSING,
        OperationState.COMPLETED,
    ]


@pytest.mark.asyncio
async def test_invalid_transitions_are_blocked_and_terminal_states_are_final():
    manager = OperationManager()
    op = await manager.create()

    with pytest.raises(InvalidOperationTransitionError) as excinfo:
        await manager.complete(op.operation_id, "result")
    assert excinfo.value.from_state is OperationState.QUEUED
    assert excinfo.value.to_state is OperationState.COMPLETED
    assert "RECEIVED" in excinfo.value.allowed_states

    await manager.receive(op.operation_id)
    await manager.start_processing(op.operation_id)
    await manager.complete(op.operation_id, "done")

    with pytest.raises(InvalidOperationTransitionError):
        await manager.cancel(op.operation_id)
    with pytest.raises(InvalidOperationTransitionError):
        await manager.fail(op.operation_id)
    with pytest.raises(InvalidOperationTransitionError):
        await manager.retry(op.operation_id)


@pytest.mark.asyncio
async def test_retry_flow_and_cancel_final_condition():
    manager = OperationManager()
    op = await manager.create(initial_state=OperationState.RECEIVED)
    await manager.start_processing(op.operation_id)
    retrying = await manager.retry(op.operation_id, detail="429")
    assert retrying.state is OperationState.RETRYING

    reparsed = await manager.start_processing(op.operation_id)
    assert reparsed.attempts == 2

    cancelled = await manager.cancel(op.operation_id, detail="solicitado pelo usuário")
    assert cancelled.state is OperationState.CANCELLED
    assert cancelled.completed_at is not None
    assert cancelled.error is None
    assert cancelled.history[-1].detail == "solicitado pelo usuário"


@pytest.mark.asyncio
async def test_completion_requires_validated_result_and_keeps_state_on_failure():
    manager = OperationManager()
    op = await manager.create(initial_state=OperationState.RECEIVED)
    await manager.start_processing(op.operation_id)

    with pytest.raises(OperationValidationError):
        await manager.complete(op.operation_id, None)
    still_processing = await manager.get(op.operation_id)
    assert still_processing.state is OperationState.PROCESSING

    with pytest.raises(OperationValidationError):
        await manager.complete(op.operation_id, "ok", validator=lambda _: False)
    assert (await manager.get(op.operation_id)).state is OperationState.PROCESSING

    async def async_validator(result):
        return bool(result.get("valid"))

    completed = await manager.complete(
        op.operation_id, {"valid": True}, validator=async_validator
    )
    assert completed.state is OperationState.COMPLETED


@pytest.mark.asyncio
async def test_operations_in_progress_are_queryable_and_isolated():
    manager = OperationManager()
    active = await manager.create(metadata={"n": 1})
    processing_op = await manager.create(initial_state=OperationState.RECEIVED)
    await manager.start_processing(processing_op.operation_id)
    done = await manager.create(initial_state=OperationState.RECEIVED)
    await manager.start_processing(done.operation_id)
    await manager.complete(done.operation_id, "ok")

    active_list = await manager.list_active()
    assert [op.operation_id for op in active_list] == [
        active.operation_id,
        processing_op.operation_id,
    ]
    assert await manager.count_active() == 2

    processing = await manager.list_operations(states=[OperationState.PROCESSING])
    assert [op.operation_id for op in processing] == [processing_op.operation_id]

    fetched = await manager.get(active.operation_id)
    fetched.metadata["n"] = 99
    assert (await manager.get(active.operation_id)).metadata["n"] == 1


@pytest.mark.asyncio
async def test_unknown_operation_raises_not_found():
    manager = OperationManager()
    with pytest.raises(OperationNotFoundError):
        await manager.get("missing")
    with pytest.raises(OperationNotFoundError):
        await manager.receive("missing")


@pytest.mark.asyncio
async def test_concurrent_creation_respects_limit_and_transitions_are_serialized():
    manager = OperationManager(max_concurrent=3)

    async def try_create():
        try:
            return await manager.create()
        except OperationConcurrencyLimitError as exc:
            return exc

    results = await asyncio.gather(*(try_create() for _ in range(6)))
    created = [item for item in results if not isinstance(item, Exception)]
    rejected = [item for item in results if isinstance(item, OperationConcurrencyLimitError)]
    assert len(created) == 3
    assert len(rejected) == 3
    assert await manager.count_active() == 3

    targets = [await manager.receive(op.operation_id) for op in created]
    assert all(op.state is OperationState.RECEIVED for op in targets)

    op = created[0]
    await manager.start_processing(op.operation_id)
    outcomes = await asyncio.gather(
        manager.complete(op.operation_id, "ok"),
        manager.fail(op.operation_id, error={"type": "boom"}),
        return_exceptions=True,
    )
    errors = [item for item in outcomes if isinstance(item, InvalidOperationTransitionError)]
    assert len(errors) == 1
    final = await manager.get(op.operation_id)
    assert final.state in (OperationState.COMPLETED, OperationState.FAILED)
