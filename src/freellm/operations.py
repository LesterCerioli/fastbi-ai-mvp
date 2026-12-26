from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OperationState(str, Enum):
    QUEUED = "QUEUED"
    RECEIVED = "RECEIVED"
    PROCESSING = "PROCESSING"
    RETRYING = "RETRYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES: frozenset[OperationState] = frozenset(
    {OperationState.COMPLETED, OperationState.FAILED, OperationState.CANCELLED}
)
ACTIVE_STATES: frozenset[OperationState] = frozenset(
    state for state in OperationState if state not in TERMINAL_STATES
)

VALID_TRANSITIONS: dict[OperationState, frozenset[OperationState]] = {
    OperationState.QUEUED: frozenset({OperationState.RECEIVED, OperationState.CANCELLED}),
    OperationState.RECEIVED: frozenset(
        {OperationState.PROCESSING, OperationState.FAILED, OperationState.CANCELLED}
    ),
    OperationState.PROCESSING: frozenset(
        {
            OperationState.RETRYING,
            OperationState.COMPLETED,
            OperationState.FAILED,
            OperationState.CANCELLED,
        }
    ),
    OperationState.RETRYING: frozenset(
        {OperationState.PROCESSING, OperationState.FAILED, OperationState.CANCELLED}
    ),
    OperationState.COMPLETED: frozenset(),
    OperationState.FAILED: frozenset(),
    OperationState.CANCELLED: frozenset(),
}


class OperationError(Exception):
    def __init__(self, message: str, **context: Any) -> None:
        super().__init__(message)
        self.message = message
        self.context = context


class OperationNotFoundError(OperationError):
    pass


class OperationAlreadyExistsError(OperationError):
    pass


class InvalidOperationTransitionError(OperationError):
    def __init__(
        self,
        operation_id: str,
        from_state: OperationState,
        to_state: OperationState,
        allowed_states: Iterable[OperationState],
    ) -> None:
        self.operation_id = operation_id
        self.from_state = from_state
        self.to_state = to_state
        self.allowed_states = sorted(state.value for state in allowed_states)
        super().__init__(
            f"Transição inválida para operação {operation_id}: {from_state.value} -> {to_state.value}",
            operation_id=operation_id,
            from_state=from_state.value,
            to_state=to_state.value,
            allowed_states=self.allowed_states,
        )


class OperationValidationError(OperationError):
    def __init__(self, message: str, *, operation_id: str | None = None, reason: str | None = None) -> None:
        self.operation_id = operation_id
        self.reason = reason or message
        super().__init__(message, operation_id=operation_id, reason=self.reason)


class OperationConcurrencyLimitError(OperationError):
    def __init__(self, limit: int, active: int) -> None:
        self.limit = limit
        self.active = active
        super().__init__(
            f"Limite de operações simultâneas atingido ({active}/{limit})",
            limit=limit,
            active=active,
        )


class OperationEvent(BaseModel):
    from_state: OperationState | None = None
    to_state: OperationState
    at: datetime
    detail: str | None = None


class AIOperation(BaseModel):
    operation_id: str
    request_id: str | None = None
    state: OperationState
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    result: Any | None = None
    error: dict[str, Any] | None = None
    attempts: int = 0
    history: list[OperationEvent] = Field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def is_active(self) -> bool:
        return self.state in ACTIVE_STATES


class OperationCreateRequest(BaseModel):
    request_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    initial_state: OperationState = OperationState.QUEUED


class OperationTransitionRequest(BaseModel):
    target_state: OperationState
    detail: str | None = None
    result: Any | None = None
    error: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None


class OperationCompleteRequest(BaseModel):
    result: Any | None = None
    detail: str | None = None


class OperationFailRequest(BaseModel):
    error: dict[str, Any] | None = None
    detail: str | None = None


class OperationActionRequest(BaseModel):
    detail: str | None = None


ResultValidator = Callable[[Any], bool | None | Awaitable[bool | None]]


def _default_validate_result(result: Any) -> None:
    if result is None:
        raise OperationValidationError("Resultado ausente: operação não pode ser concluída.")
    if isinstance(result, str) and not result.strip():
        raise OperationValidationError("Resultado vazio: operação não pode ser concluída.")
    if isinstance(result, (dict, list, tuple, set)) and len(result) == 0:
        raise OperationValidationError("Resultado vazio: operação não pode ser concluída.")


async def validate_operation_result(
    result: Any,
    validator: ResultValidator | None,
    *,
    operation_id: str,
) -> None:
    if validator is None:
        try:
            _default_validate_result(result)
        except OperationValidationError as exc:
            raise OperationValidationError(
                exc.message, operation_id=operation_id, reason=exc.reason
            ) from exc
        return

    try:
        verdict = validator(result)
        if inspect.isawaitable(verdict):
            verdict = await verdict
    except OperationValidationError as exc:
        raise OperationValidationError(
            exc.message, operation_id=operation_id, reason=exc.reason
        ) from exc
    except Exception as exc:
        raise OperationValidationError(
            f"Resultado inválido: {exc}", operation_id=operation_id, reason=str(exc)
        ) from exc
    if verdict is False:
        raise OperationValidationError(
            "Resultado rejeitado pelo validador.", operation_id=operation_id, reason="rejected"
        )


class OperationManager:
    
    def __init__(self, *, max_concurrent: int | None = None) -> None:
        self._operations: dict[str, AIOperation] = {}
        self._lock = asyncio.Lock()
        self._max_concurrent = max_concurrent if max_concurrent and max_concurrent > 0 else None

    @property
    def max_concurrent(self) -> int | None:
        return self._max_concurrent

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    def _active_count(self) -> int:
        return sum(1 for operation in self._operations.values() if operation.is_active)

    async def create(
        self,
        *,
        request_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        operation_id: str | None = None,
        initial_state: OperationState = OperationState.QUEUED,
    ) -> AIOperation:
        state = OperationState(initial_state)
        async with self._lock:
            if self._max_concurrent is not None:
                active = self._active_count()
                if active >= self._max_concurrent:
                    raise OperationConcurrencyLimitError(self._max_concurrent, active)
            resolved_id = operation_id or str(uuid.uuid4())
            if resolved_id in self._operations:
                raise OperationAlreadyExistsError(
                    f"Operação já existe: {resolved_id}", operation_id=resolved_id
                )
            now = self._now()
            operation = AIOperation(
                operation_id=resolved_id,
                request_id=request_id,
                state=state,
                created_at=now,
                updated_at=now,
                started_at=now if state in (OperationState.PROCESSING, OperationState.RETRYING) else None,
                completed_at=now if state in TERMINAL_STATES else None,
                metadata=dict(metadata or {}),
                history=[OperationEvent(from_state=None, to_state=state, at=now, detail="created")],
            )
            self._operations[resolved_id] = operation
            return operation.model_copy(deep=True)

    async def _validate_result(
        self,
        result: Any,
        validator: ResultValidator | None,
        *,
        operation_id: str,
    ) -> None:
        await validate_operation_result(result, validator, operation_id=operation_id)

    async def transition(
        self,
        operation_id: str,
        target_state: OperationState,
        *,
        detail: str | None = None,
        result: Any | None = None,
        error: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        validator: ResultValidator | None = None,
    ) -> AIOperation:
        target = OperationState(target_state)
        async with self._lock:
            operation = self._operations.get(operation_id)
            if operation is None:
                raise OperationNotFoundError(
                    f"Operação não encontrada: {operation_id}", operation_id=operation_id
                )
            allowed = VALID_TRANSITIONS[operation.state]
            if target not in allowed:
                raise InvalidOperationTransitionError(
                    operation_id, operation.state, target, allowed
                )

            if target is OperationState.COMPLETED:
                await self._validate_result(result, validator, operation_id=operation_id)

            now = self._now()
            started_at = operation.started_at
            completed_at = operation.completed_at
            attempts = operation.attempts
            op_result = operation.result
            op_error = operation.error
            op_metadata = dict(operation.metadata)
            if metadata:
                op_metadata.update(metadata)

            if target is OperationState.PROCESSING:
                if started_at is None:
                    started_at = now
                attempts += 1
            elif target is OperationState.RETRYING:
                if started_at is None:
                    started_at = now
            elif target is OperationState.COMPLETED:
                op_result = result
                op_error = None
                completed_at = now
            elif target in (OperationState.FAILED, OperationState.CANCELLED):
                op_error = error if error is not None else operation.error
                completed_at = now

            updated = operation.model_copy(
                update={
                    "state": target,
                    "updated_at": now,
                    "started_at": started_at,
                    "completed_at": completed_at,
                    "attempts": attempts,
                    "result": op_result,
                    "error": op_error,
                    "metadata": op_metadata,
                    "history": [
                        *operation.history,
                        OperationEvent(
                            from_state=operation.state, to_state=target, at=now, detail=detail
                        ),
                    ],
                }
            )
            self._operations[operation_id] = updated
            return updated.model_copy(deep=True)

    async def receive(
        self,
        operation_id: str,
        *,
        detail: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AIOperation:
        return await self.transition(
            operation_id, OperationState.RECEIVED, detail=detail, metadata=metadata
        )

    async def start_processing(
        self,
        operation_id: str,
        *,
        detail: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AIOperation:
        return await self.transition(
            operation_id, OperationState.PROCESSING, detail=detail, metadata=metadata
        )

    async def retry(
        self,
        operation_id: str,
        *,
        detail: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AIOperation:
        return await self.transition(
            operation_id, OperationState.RETRYING, detail=detail, metadata=metadata
        )

    async def complete(
        self,
        operation_id: str,
        result: Any,
        *,
        validator: ResultValidator | None = None,
        detail: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AIOperation:
        return await self.transition(
            operation_id,
            OperationState.COMPLETED,
            detail=detail,
            result=result,
            metadata=metadata,
            validator=validator,
        )

    async def fail(
        self,
        operation_id: str,
        *,
        error: dict[str, Any] | None = None,
        detail: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AIOperation:
        return await self.transition(
            operation_id,
            OperationState.FAILED,
            detail=detail,
            error=error,
            metadata=metadata,
        )

    async def cancel(
        self,
        operation_id: str,
        *,
        detail: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AIOperation:
        return await self.transition(
            operation_id,
            OperationState.CANCELLED,
            detail=detail,
            metadata=metadata,
        )

    async def get(self, operation_id: str) -> AIOperation:
        async with self._lock:
            operation = self._operations.get(operation_id)
            if operation is None:
                raise OperationNotFoundError(
                    f"Operação não encontrada: {operation_id}", operation_id=operation_id
                )
            return operation.model_copy(deep=True)

    async def list_operations(
        self,
        *,
        states: Iterable[OperationState] | None = None,
        active_only: bool = False,
    ) -> list[AIOperation]:
        state_filter = {OperationState(state) for state in states} if states else None
        async with self._lock:
            operations = [
                operation
                for operation in self._operations.values()
                if (state_filter is None or operation.state in state_filter)
                and (not active_only or operation.is_active)
            ]
            operations.sort(key=lambda operation: operation.created_at)
            return [operation.model_copy(deep=True) for operation in operations]

    async def list_active(self) -> list[AIOperation]:
        return await self.list_operations(active_only=True)

    async def count_active(self) -> int:
        async with self._lock:
            return self._active_count()

    async def clear(self) -> None:
        async with self._lock:
            self._operations.clear()
