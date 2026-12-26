import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.services.ai_operation_attempts_service import AIOperationAttemptsService
from app.services.ai_operation_recovery_service import AIOperationRecoveryService
from freellm.errors import (
    FreeLLMRateLimitError,
    FreeLLMRequestError,
    FreeLLMUnavailableError,
)
from freellm.operations import OperationManager, OperationState, OperationValidationError
from freellm.recovery import AttemptOutcome, AttemptRecord, RetryPolicy


class FakeClock:
    def __init__(self):
        self.current = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
        self.sleeps = []

    def now(self):
        return self.current

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.current = self.current + timedelta(seconds=seconds)


def make_service(manager, policy, clock, attempts=None):
    return AIOperationRecoveryService(
        manager,
        policy=policy,
        attempts=attempts or AIOperationAttemptsService(),
        sleep=clock.sleep,
        clock=clock.now,
    )


@pytest.mark.asyncio
async def test_transient_failure_retries_updates_state_records_attempts_and_completes():
    manager = OperationManager()
    clock = FakeClock()
    policy = RetryPolicy(
        max_attempts=3,
        initial_delay_seconds=0.5,
        multiplier=2.0,
        jitter_ratio=0.0,
        max_total_seconds=30.0,
    )
    service = make_service(manager, policy, clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)
    calls = 0

    async def action():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise FreeLLMUnavailableError(message="upstream failed", status_code=503)
        return {"answer": "ok"}

    completed = await service.execute(operation.operation_id, action)

    assert calls == 2
    assert completed.state is OperationState.COMPLETED
    assert completed.result == {"answer": "ok"}
    assert completed.attempts == 2
    assert clock.sleeps == [0.5]
    assert [event.to_state for event in completed.history] == [
        OperationState.RECEIVED,
        OperationState.PROCESSING,
        OperationState.RETRYING,
        OperationState.PROCESSING,
        OperationState.COMPLETED,
    ]
    attempts = await service.attempts.list_attempts(operation.operation_id)
    assert [attempt.outcome for attempt in attempts] == [
        AttemptOutcome.FAILED_TRANSIENT,
        AttemptOutcome.SUCCEEDED,
    ]
    assert attempts[0].delay_seconds == 0.5
    assert attempts[0].next_retry_at == attempts[0].finished_at + timedelta(seconds=0.5)
    assert attempts[0].status_code == 503
    assert attempts[1].attempt_number == 2


@pytest.mark.asyncio
async def test_permanent_failure_is_not_retried_and_operation_fails_controlled():
    manager = OperationManager()
    clock = FakeClock()
    service = make_service(manager, RetryPolicy(max_attempts=5), clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)
    calls = 0

    async def action():
        nonlocal calls
        calls += 1
        raise FreeLLMRequestError(
            message="bad request",
            status_code=400,
            error_type="invalid_request_error",
            code="provider_rejected_request",
        )

    with pytest.raises(FreeLLMRequestError):
        await service.execute(operation.operation_id, action)

    assert calls == 1
    assert clock.sleeps == []
    failed = await manager.get(operation.operation_id)
    assert failed.state is OperationState.FAILED
    assert failed.error["type"] == "non_retryable_error"
    assert failed.error["reason"] == "non_retryable_error"
    assert failed.error["last_error"]["code"] == "provider_rejected_request"
    attempts = await service.attempts.list_attempts(operation.operation_id)
    assert len(attempts) == 1
    assert attempts[0].outcome is AttemptOutcome.FAILED_PERMANENT
    assert not attempts[0].retryable


@pytest.mark.asyncio
async def test_attempt_exhaustion_ends_in_failed_state_with_controlled_error():
    manager = OperationManager()
    clock = FakeClock()
    policy = RetryPolicy(
        max_attempts=2,
        initial_delay_seconds=0.1,
        multiplier=2.0,
        jitter_ratio=0.0,
        max_total_seconds=10.0,
    )
    service = make_service(manager, policy, clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)
    calls = 0

    async def action():
        nonlocal calls
        calls += 1
        raise FreeLLMUnavailableError(message="still degraded", status_code=503)

    with pytest.raises(FreeLLMUnavailableError):
        await service.execute(operation.operation_id, action)

    assert calls == 2
    assert clock.sleeps == [0.1]
    failed = await manager.get(operation.operation_id)
    assert failed.state is OperationState.FAILED
    assert failed.completed_at is not None
    assert failed.error["type"] == "retry_exhausted"
    assert failed.error["reason"] == "max_attempts_exhausted"
    assert failed.error["attempts"] == 2
    attempts = await service.attempts.list_attempts(operation.operation_id)
    assert [attempt.outcome for attempt in attempts] == [
        AttemptOutcome.FAILED_TRANSIENT,
        AttemptOutcome.EXHAUSTED,
    ]
    assert failed.metadata["recovery"]["reason"] == "max_attempts_exhausted"


@pytest.mark.asyncio
async def test_retry_after_from_freellm_is_honored():
    manager = OperationManager()
    clock = FakeClock()
    policy = RetryPolicy(
        max_attempts=3,
        initial_delay_seconds=0.1,
        max_delay_seconds=1.0,
        jitter_ratio=0.0,
        max_retry_after_seconds=5.0,
        max_total_seconds=30.0,
    )
    service = make_service(manager, policy, clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)
    calls = 0

    async def action():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise FreeLLMRateLimitError(
                message="rate limited",
                status_code=429,
                retry_after_seconds=3.5,
            )
        return {"ok": True}

    completed = await service.execute(operation.operation_id, action)
    assert completed.state is OperationState.COMPLETED
    assert clock.sleeps == [3.5]
    attempts = await service.attempts.list_attempts(operation.operation_id)
    assert attempts[0].retry_after_seconds == 3.5
    assert attempts[0].delay_seconds == 3.5


@pytest.mark.asyncio
async def test_retry_after_above_cap_prevents_waiting_and_fails_controlled():
    manager = OperationManager()
    clock = FakeClock()
    policy = RetryPolicy(
        max_attempts=5,
        max_retry_after_seconds=5.0,
        jitter_ratio=0.0,
    )
    service = make_service(manager, policy, clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)

    async def action():
        raise FreeLLMRateLimitError(
            message="daily quota",
            status_code=429,
            retry_after_seconds=600.0,
        )

    with pytest.raises(FreeLLMRateLimitError):
        await service.execute(operation.operation_id, action)

    assert clock.sleeps == []
    failed = await manager.get(operation.operation_id)
    assert failed.state is OperationState.FAILED
    assert failed.error["type"] == "retry_exhausted"
    assert failed.error["reason"] == "retry_after_exceeded"


@pytest.mark.asyncio
async def test_total_recovery_time_budget_stops_retries():
    manager = OperationManager()
    clock = FakeClock()
    policy = RetryPolicy(
        max_attempts=10,
        initial_delay_seconds=0.5,
        multiplier=1.0,
        jitter_ratio=0.0,
        max_total_seconds=0.8,
    )
    service = make_service(manager, policy, clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)

    async def action():
        raise FreeLLMUnavailableError(message="down", status_code=503)

    with pytest.raises(FreeLLMUnavailableError):
        await service.execute(operation.operation_id, action)

    assert clock.sleeps == [0.5]
    failed = await manager.get(operation.operation_id)
    assert failed.state is OperationState.FAILED
    assert failed.error["reason"] == "max_total_time_exceeded"
    assert failed.error["type"] == "retry_exhausted"


@pytest.mark.asyncio
async def test_invalid_result_is_not_retried_and_marks_failed():
    manager = OperationManager()
    clock = FakeClock()
    service = make_service(manager, RetryPolicy(max_attempts=3), clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)
    calls = 0

    async def action():
        nonlocal calls
        calls += 1
        return {"choices": []}

    def validator(result):
        return bool(result.get("choices"))

    with pytest.raises(OperationValidationError):
        await service.execute(
            operation.operation_id,
            action,
            validator=validator,
        )

    assert calls == 1
    failed = await manager.get(operation.operation_id)
    assert failed.state is OperationState.FAILED
    assert failed.error["type"] == "result_validation_failed"
    attempts = await service.attempts.list_attempts(operation.operation_id)
    assert attempts[-1].outcome is AttemptOutcome.FAILED_PERMANENT


class RecordingConnection:
    def __init__(self):
        self.calls = []

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        return {}

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return []


@pytest.mark.asyncio
async def test_attempts_repository_uses_parameterized_sql():
    from app.services.ai_operation_attempts_repository import (
        AIOperationAttemptsRepository,
    )

    operation_id = uuid.uuid4()
    malicious = "x'); DROP TABLE fastbi_ai.ai_operation_attempts; --"
    connection = RecordingConnection()
    repository = AIOperationAttemptsRepository()
    now = datetime.now(UTC)
    await repository.insert_attempt(
        connection,
        operation_id=operation_id,
        attempt_number=1,
        outcome="FAILED_TRANSIENT",
        retryable=True,
        started_at=now,
        finished_at=now,
        duration_ms=1.0,
        status_code=429,
        error_type=malicious,
        error_code=malicious,
        error_message=malicious,
        execution_id=malicious,
        retry_after_seconds=7.0,
        delay_seconds=7.0,
        next_retry_at=now,
        detail=malicious,
        metadata="{}",
    )
    await repository.list_by_operation(connection, operation_id=operation_id)
    phrases = [
        "INSERT INTO fastbi_ai.ai_operation_attempts",
        "SELECT",
    ]
    assert len(connection.calls) == 2
    for (sql, args), phrase in zip(connection.calls, phrases):
        assert phrase in sql
        assert malicious not in sql
        assert "$1" in sql
        assert args


@pytest.mark.asyncio
async def test_queued_operation_is_received_and_progressive_delays_are_applied():
    manager = OperationManager()
    clock = FakeClock()
    policy = RetryPolicy(
        max_attempts=4,
        initial_delay_seconds=0.5,
        multiplier=2.0,
        jitter_ratio=0.0,
        max_total_seconds=30.0,
    )
    service = make_service(manager, policy, clock)
    operation = await manager.create()
    calls = 0

    async def action():
        nonlocal calls
        calls += 1
        if calls < 3:
            raise FreeLLMUnavailableError(message="down", status_code=503)
        return {"answer": "ok"}

    completed = await service.execute(operation.operation_id, action)
    assert completed.state is OperationState.COMPLETED
    assert calls == 3
    assert clock.sleeps == [0.5, 1.0]
    assert completed.attempts == 3
    assert completed.history[0].to_state is OperationState.QUEUED
    attempts = await service.attempts.list_attempts(operation.operation_id)
    assert [attempt.delay_seconds for attempt in attempts] == [0.5, 1.0, None]


@pytest.mark.asyncio
async def test_execute_serializes_result_and_rejects_terminal_operation():
    manager = OperationManager()
    clock = FakeClock()
    service = make_service(manager, RetryPolicy(max_attempts=2), clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)
    completed = await service.execute(
        operation.operation_id,
        lambda: _return_value({"raw": 1}),
        serialize=lambda value: {"serialized": value["raw"]},
    )
    assert completed.result == {"serialized": 1}

    from freellm.operations import InvalidOperationTransitionError

    with pytest.raises(InvalidOperationTransitionError):
        await service.execute(operation.operation_id, lambda: _return_value({"raw": 2}))


async def _return_value(value):
    return value


@pytest.mark.asyncio
async def test_cancelled_execution_is_recorded():
    import asyncio

    manager = OperationManager()
    clock = FakeClock()
    service = make_service(manager, RetryPolicy(max_attempts=2), clock)
    operation = await manager.create(initial_state=OperationState.RECEIVED)

    async def action():
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await service.execute(operation.operation_id, action)
    attempts = await service.attempts.list_attempts(operation.operation_id)
    assert len(attempts) == 1
    assert attempts[0].outcome is AttemptOutcome.CANCELLED
    assert (await manager.get(operation.operation_id)).state is OperationState.PROCESSING


@pytest.mark.asyncio
async def test_attempts_service_persists_and_reads_rows_with_metadata():
    from contextlib import asynccontextmanager

    from app.services.ai_operation_attempts_repository import (
        AIOperationAttemptsRepository,
    )

    now = datetime.now(UTC)
    operation_id = str(uuid.uuid4())

    class FakeRepository(AIOperationAttemptsRepository):
        def __init__(self):
            self.inserted = None

        async def insert_attempt(self, connection, **kwargs):
            self.inserted = kwargs
            return None

        async def list_by_operation(self, connection, *, operation_id):
            return [
                {
                    "attempt_number": 1,
                    "outcome": "FAILED_TRANSIENT",
                    "retryable": True,
                    "started_at": now,
                    "finished_at": now,
                    "duration_ms": 2.5,
                    "status_code": 503,
                    "error_type": "service_unavailable",
                    "error_code": "provider_degraded",
                    "error_message": "degraded",
                    "execution_id": "exec-1",
                    "retry_after_seconds": None,
                    "delay_seconds": 0.5,
                    "next_retry_at": now + timedelta(seconds=0.5),
                    "detail": "retry",
                    "metadata": '{"reason": "transient_failure"}',
                }
            ]

    class FakeDatabase:
        def __init__(self):
            self.conn = object()

        @asynccontextmanager
        async def transaction(self):
            yield self.conn

        @asynccontextmanager
        async def connection(self):
            yield self.conn

    repository = FakeRepository()
    service = AIOperationAttemptsService(FakeDatabase(), repository=repository)
    attempt = AttemptRecord(
        attempt_number=1,
        outcome=AttemptOutcome.FAILED_TRANSIENT,
        retryable=True,
        started_at=now,
        finished_at=now,
        duration_ms=2.5,
        status_code=503,
        delay_seconds=0.5,
        next_retry_at=now + timedelta(seconds=0.5),
        metadata={"reason": "transient_failure"},
    )
    await service.record(operation_id, attempt)
    assert repository.inserted["operation_id"] == uuid.UUID(operation_id)
    assert repository.inserted["outcome"] == "FAILED_TRANSIENT"
    assert '"reason": "transient_failure"' in repository.inserted["metadata"]

    rows = await service.list_attempts(operation_id)
    assert len(rows) == 1
    assert rows[0].metadata == {"reason": "transient_failure"}
    assert rows[0].status_code == 503
    assert await service.list_attempts("not-a-uuid") == []


@pytest.mark.asyncio
async def test_repository_lists_due_retries_with_parameterized_query():
    from app.services.ai_operation_attempts_repository import (
        AIOperationAttemptsRepository,
    )

    connection = RecordingConnection()
    repository = AIOperationAttemptsRepository()
    now = datetime.now(UTC)
    rows = await repository.list_due_retries(connection, now=now, limit=25)
    assert rows == []
    sql, args = connection.calls[0]
    assert "next_retry_at <= $1" in sql
    assert "$2" in sql
    assert args == (now, 25)
