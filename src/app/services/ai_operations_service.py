from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from freellm.operations import (
    ACTIVE_STATES,
    TERMINAL_STATES,
    VALID_TRANSITIONS,
    AIOperation,
    InvalidOperationTransitionError,
    OperationConcurrencyLimitError,
    OperationError,
    OperationEvent,
    OperationNotFoundError,
    OperationState,
    ResultValidator,
    validate_operation_result,
)

from .ai_operation_requests_repository import AIOperationRequestsRepository
from .ai_operations_repository import AIOperationsRepository
from .database import Database

_CONCURRENCY_LOCK_KEY = 764091337


def _parse_operation_id(operation_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(operation_id))
    except (AttributeError, TypeError, ValueError) as exc:
        raise OperationNotFoundError(
            f"Operação não encontrada: {operation_id}", operation_id=operation_id
        ) from exc


def _load_json(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str):
        if not value.strip():
            return None
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _dump_json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


class AIOperationsService:
    
    def __init__(
        self,
        database: Database,
        *,
        repository: AIOperationsRepository | None = None,
        requests_repository: AIOperationRequestsRepository | None = None,
        max_concurrent: int | None = None,
    ) -> None:
        self._database = database
        self._repository = repository or AIOperationsRepository()
        self._requests_repository = requests_repository or AIOperationRequestsRepository()
        self._max_concurrent = max_concurrent if max_concurrent and max_concurrent > 0 else None

    @property
    def max_concurrent(self) -> int | None:
        return self._max_concurrent

    @staticmethod
    def _row_to_operation(row: Any, events: list[Any]) -> AIOperation:
        history = [
            OperationEvent(
                from_state=OperationState(event["from_state"]) if event["from_state"] else None,
                to_state=OperationState(event["to_state"]),
                at=event["occurred_at"],
                detail=event["detail"],
            )
            for event in events
        ]
        return AIOperation(
            operation_id=str(row["id"]),
            request_id=row["request_id"],
            state=OperationState(row["state"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            metadata=_load_json(row["metadata"]) or {},
            result=_load_json(row["result"]),
            error=_load_json(row["error"]),
            attempts=row["attempts"],
            history=history,
        )

    async def create(
        self,
        *,
        request_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        initial_state: OperationState = OperationState.QUEUED,
        request_kind: str | None = None,
        request_payload: dict[str, Any] | None = None,
        next_attempt_at: datetime | None = None,
    ) -> AIOperation:
        state = OperationState(initial_state)
        now = datetime.now(UTC)
        started_at = now if state in (OperationState.PROCESSING, OperationState.RETRYING) else None
        completed_at = now if state in TERMINAL_STATES else None
        async with self._database.transaction() as connection:
            if self._max_concurrent is not None:
                await self._repository.advisory_lock(connection, _CONCURRENCY_LOCK_KEY)
                active = await self._repository.count_active(
                    connection,
                    active_states=[state_item.value for state_item in ACTIVE_STATES],
                )
                if active >= self._max_concurrent:
                    raise OperationConcurrencyLimitError(self._max_concurrent, active)
            row = await self._repository.create_operation(
                connection,
                request_id=request_id,
                state=state.value,
                metadata=_dump_json(dict(metadata or {})) or "{}",
                attempts=0,
                created_at=now,
                updated_at=now,
                started_at=started_at,
                completed_at=completed_at,
            )
            event = await self._repository.create_event(
                connection,
                operation_id=row["id"],
                from_state=None,
                to_state=state.value,
                detail="created",
                occurred_at=now,
            )
            if request_kind is not None:
                await self._requests_repository.create_request(
                    connection,
                    operation_id=row["id"],
                    kind=request_kind,
                    payload=_dump_json(dict(request_payload or {})) or "{}",
                    next_attempt_at=next_attempt_at or now,
                    now=now,
                )
            return self._row_to_operation(row, [event])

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
        parsed_id = _parse_operation_id(operation_id)
        async with self._database.transaction() as connection:
            row = await self._repository.lock_by_id(connection, parsed_id)
            if row is None:
                raise OperationNotFoundError(
                    f"Operação não encontrada: {operation_id}", operation_id=operation_id
                )
            current_state = OperationState(row["state"])
            allowed = VALID_TRANSITIONS[current_state]
            if target not in allowed:
                raise InvalidOperationTransitionError(
                    operation_id, current_state, target, allowed
                )

            if target is OperationState.COMPLETED:
                await validate_operation_result(result, validator, operation_id=operation_id)

            now = datetime.now(UTC)
            started_at = row["started_at"]
            completed_at = row["completed_at"]
            attempts = row["attempts"]
            op_result = _load_json(row["result"])
            op_error = _load_json(row["error"])
            op_metadata = _load_json(row["metadata"]) or {}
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
                op_error = error if error is not None else op_error
                completed_at = now

            updated_row = await self._repository.update_operation(
                connection,
                operation_id=parsed_id,
                expected_revision=row["revision"],
                state=target.value,
                metadata=_dump_json(op_metadata) or "{}",
                result=_dump_json(op_result),
                error=_dump_json(op_error),
                attempts=attempts,
                updated_at=now,
                started_at=started_at,
                completed_at=completed_at,
            )
            if updated_row is None:
                raise OperationError(
                    "Conflito de concorrência ao atualizar operação.",
                    operation_id=operation_id,
                )
            await self._repository.create_event(
                connection,
                operation_id=parsed_id,
                from_state=current_state.value,
                to_state=target.value,
                detail=detail,
                occurred_at=now,
            )
            events = await self._repository.fetch_events(
                connection, operation_ids=[parsed_id]
            )
            return self._row_to_operation(updated_row, events)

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
        parsed_id = _parse_operation_id(operation_id)
        async with self._database.connection() as connection:
            row = await self._repository.get_by_id(connection, parsed_id)
            if row is None:
                raise OperationNotFoundError(
                    f"Operação não encontrada: {operation_id}", operation_id=operation_id
                )
            events = await self._repository.fetch_events(
                connection, operation_ids=[parsed_id]
            )
            return self._row_to_operation(row, events)

    async def list_operations(
        self,
        *,
        states: Iterable[OperationState] | None = None,
        active_only: bool = False,
        limit: int = 1000,
        offset: int = 0,
    ) -> list[AIOperation]:
        state_values = [OperationState(state).value for state in states] if states else None
        active_values = [state.value for state in ACTIVE_STATES]
        async with self._database.connection() as connection:
            rows = await self._repository.list_operations(
                connection,
                states=state_values,
                active_only=active_only,
                active_states=active_values,
                limit=limit,
                offset=offset,
            )
            operation_ids = [row["id"] for row in rows]
            events = await self._repository.fetch_events(
                connection, operation_ids=operation_ids
            )
            grouped_events: dict[str, list[Any]] = {}
            for event in events:
                grouped_events.setdefault(str(event["operation_id"]), []).append(event)
            return [
                self._row_to_operation(row, grouped_events.get(str(row["id"]), []))
                for row in rows
            ]

    async def list_active(self) -> list[AIOperation]:
        return await self.list_operations(active_only=True)

    async def count_active(self) -> int:
        async with self._database.connection() as connection:
            return await self._repository.count_active(
                connection,
                active_states=[state.value for state in ACTIVE_STATES],
            )
