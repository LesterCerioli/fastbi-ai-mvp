from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from freellm.operations import (
    VALID_TRANSITIONS,
    AIOperation,
    InvalidOperationTransitionError,
    OperationError,
    OperationState,
    OperationValidationError,
    ResultValidator,
)
from freellm.recovery import (
    AttemptOutcome,
    AttemptRecord,
    RetryPolicy,
    classify_failure,
    retry_at_utc,
)

from .ai_operation_attempts_service import AIOperationAttemptsService

T = TypeVar("T")
Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
Serializer = Callable[[Any], Any]


class AIOperationRecoveryService:
    def __init__(
        self,
        operations: Any,
        *,
        policy: RetryPolicy | None = None,
        attempts: AIOperationAttemptsService | None = None,
        sleep: Sleep | None = None,
        clock: Clock | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._operations = operations
        self._policy = policy or RetryPolicy()
        self._attempts = attempts or AIOperationAttemptsService()
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or (lambda: datetime.now(UTC))
        self._rng = rng

    @property
    def policy(self) -> RetryPolicy:
        return self._policy

    @property
    def attempts(self) -> AIOperationAttemptsService:
        return self._attempts

    @staticmethod
    def _duration_ms(started_at: datetime, finished_at: datetime) -> float:
        return max(0.0, (finished_at - started_at).total_seconds() * 1000.0)

    async def _ensure_processing(self, operation_id: str) -> AIOperation:
        current = await self._operations.get(operation_id)
        if current.state is OperationState.QUEUED:
            current = await self._operations.receive(
                operation_id, detail="operação recebida para processamento"
            )
        if current.state is OperationState.RECEIVED:
            return await self._operations.start_processing(
                operation_id, detail="tentativa 1 iniciada"
            )
        if current.state is OperationState.RETRYING:
            return await self._operations.start_processing(
                operation_id,
                detail=f"tentativa {current.attempts + 1} iniciada",
            )
        if current.state is OperationState.PROCESSING:
            return current
        raise InvalidOperationTransitionError(
            operation_id,
            current.state,
            OperationState.PROCESSING,
            VALID_TRANSITIONS[current.state],
        )

    def _delay_metadata(
        self,
        *,
        attempt_number: int,
        delay_seconds: float | None,
        next_retry_at: datetime | None,
        reason: str,
    ) -> dict[str, Any]:
        return {
            "recovery": {
                "attempt": attempt_number,
                "max_attempts": self._policy.max_attempts,
                "delay_seconds": delay_seconds,
                "next_retry_at": next_retry_at.isoformat() if next_retry_at else None,
                "reason": reason,
            }
        }

    async def execute(
        self,
        operation_id: str,
        action: Callable[[], Awaitable[T]],
        *,
        validator: ResultValidator | None = None,
        serialize: Serializer | None = None,
        detail: str | None = None,
    ) -> AIOperation:
        current = await self._ensure_processing(operation_id)
        attempt_number = max(1, current.attempts)
        recovery_started_at = self._clock()

        while True:
            started_at = self._clock()
            try:
                value = await action()
            except asyncio.CancelledError:
                finished_at = self._clock()
                await self._attempts.record(
                    operation_id,
                    AttemptRecord(
                        attempt_number=attempt_number,
                        outcome=AttemptOutcome.CANCELLED,
                        retryable=False,
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=self._duration_ms(started_at, finished_at),
                        detail="execução cancelada",
                    ),
                )
                raise
            except Exception as exc:
                finished_at = self._clock()
                failure = classify_failure(exc)
                elapsed_seconds = max(
                    0.0, (finished_at - recovery_started_at).total_seconds()
                )
                decision = self._policy.decide(
                    attempt_number,
                    elapsed_seconds=elapsed_seconds,
                    failure=failure,
                    rng=self._rng,
                )

                if decision.should_retry and decision.delay_seconds is not None:
                    next_retry_at = retry_at_utc(finished_at, decision.delay_seconds)
                    detail_text = (
                        f"tentativa {attempt_number} falhou ({failure.message}); "
                        f"nova tentativa em {decision.delay_seconds:.2f}s"
                    )
                    await self._attempts.record(
                        operation_id,
                        AttemptRecord(
                            attempt_number=attempt_number,
                            outcome=AttemptOutcome.FAILED_TRANSIENT,
                            retryable=True,
                            started_at=started_at,
                            finished_at=finished_at,
                            duration_ms=self._duration_ms(started_at, finished_at),
                            status_code=failure.status_code,
                            error_type=failure.error_type,
                            error_code=failure.code,
                            error_message=failure.message,
                            execution_id=failure.execution_id,
                            retry_after_seconds=failure.retry_after_seconds,
                            delay_seconds=decision.delay_seconds,
                            next_retry_at=next_retry_at,
                            detail=detail_text,
                            metadata={
                                "category": failure.category.value,
                                "reason": decision.reason,
                            },
                        ),
                    )
                    await self._operations.retry(
                        operation_id,
                        detail=detail_text,
                        metadata=self._delay_metadata(
                            attempt_number=attempt_number,
                            delay_seconds=decision.delay_seconds,
                            next_retry_at=next_retry_at,
                            reason=decision.reason,
                        ),
                    )
                    await self._sleep(decision.delay_seconds)
                    state_after_sleep = await self._operations.get(operation_id)
                    if state_after_sleep.is_terminal:
                        raise OperationError(
                            f"Operação encerrada durante recuperação: {operation_id}",
                            operation_id=operation_id,
                            state=state_after_sleep.state.value,
                        )
                    await self._operations.start_processing(
                        operation_id,
                        detail=f"tentativa {attempt_number + 1} iniciada",
                    )
                    attempt_number += 1
                    continue

                outcome = (
                    AttemptOutcome.EXHAUSTED
                    if decision.exhausted
                    else AttemptOutcome.FAILED_PERMANENT
                )
                await self._attempts.record(
                    operation_id,
                    AttemptRecord(
                        attempt_number=attempt_number,
                        outcome=outcome,
                        retryable=failure.retryable,
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=self._duration_ms(started_at, finished_at),
                        status_code=failure.status_code,
                        error_type=failure.error_type,
                        error_code=failure.code,
                        error_message=failure.message,
                        execution_id=failure.execution_id,
                        retry_after_seconds=failure.retry_after_seconds,
                        delay_seconds=decision.delay_seconds,
                        next_retry_at=None,
                        detail=decision.reason,
                        metadata={
                            "category": failure.category.value,
                            "reason": decision.reason,
                        },
                    ),
                )
                error_payload = {
                    "type": "retry_exhausted" if decision.exhausted else "non_retryable_error",
                    "reason": decision.reason,
                    "message": failure.message,
                    "attempts": attempt_number,
                    "max_attempts": self._policy.max_attempts,
                    "last_error": failure.to_error_payload(),
                }
                await self._operations.fail(
                    operation_id,
                    error=error_payload,
                    detail=(
                        f"tentativas esgotadas: {decision.reason}"
                        if decision.exhausted
                        else f"falha permanente: {decision.reason}"
                    ),
                    metadata=self._delay_metadata(
                        attempt_number=attempt_number,
                        delay_seconds=None,
                        next_retry_at=None,
                        reason=decision.reason,
                    ),
                )
                raise

            finished_at = self._clock()
            result_payload = serialize(value) if serialize is not None else value
            try:
                completed = await self._operations.complete(
                    operation_id,
                    result_payload,
                    validator=validator,
                    detail=detail or "resultado validado",
                )
            except OperationValidationError as exc:
                await self._attempts.record(
                    operation_id,
                    AttemptRecord(
                        attempt_number=attempt_number,
                        outcome=AttemptOutcome.FAILED_PERMANENT,
                        retryable=False,
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=self._duration_ms(started_at, finished_at),
                        error_type="result_validation_failed",
                        error_message=exc.message,
                        detail=exc.reason,
                        metadata={"reason": exc.reason},
                    ),
                )
                await self._operations.fail(
                    operation_id,
                    error={
                        "type": "result_validation_failed",
                        "message": exc.message,
                        "reason": exc.reason,
                    },
                    detail="resultado inválido",
                )
                raise

            await self._attempts.record(
                operation_id,
                AttemptRecord(
                    attempt_number=attempt_number,
                    outcome=AttemptOutcome.SUCCEEDED,
                    retryable=False,
                    started_at=started_at,
                    finished_at=finished_at,
                    duration_ms=self._duration_ms(started_at, finished_at),
                    detail=detail or "resultado validado",
                ),
            )
            return completed
