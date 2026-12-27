from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from freellm.recovery import AttemptRecord

from .ai_operation_attempts_repository import AIOperationAttemptsRepository
from .database import Database


def _load_json(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str):
        if not value.strip():
            return {}
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _row_to_attempt(row: Any) -> AttemptRecord:
    return AttemptRecord(
        attempt_number=row["attempt_number"],
        outcome=row["outcome"],
        retryable=row["retryable"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        duration_ms=row["duration_ms"],
        status_code=row["status_code"],
        error_type=row["error_type"],
        error_code=row["error_code"],
        error_message=row["error_message"],
        execution_id=row["execution_id"],
        retry_after_seconds=row["retry_after_seconds"],
        delay_seconds=row["delay_seconds"],
        next_retry_at=row["next_retry_at"],
        detail=row["detail"],
        metadata=_load_json(row["metadata"]),
    )


class AIOperationAttemptsService:
    def __init__(
        self,
        database: Database | None = None,
        *,
        repository: AIOperationAttemptsRepository | None = None,
    ) -> None:
        self._database = database
        self._repository = repository or AIOperationAttemptsRepository()
        self._memory: dict[str, list[AttemptRecord]] = {}
        self._memory_lock = asyncio.Lock()

    async def record(self, operation_id: str, attempt: AttemptRecord) -> AttemptRecord:
        if self._database is None:
            async with self._memory_lock:
                self._memory.setdefault(operation_id, []).append(attempt.model_copy(deep=True))
            return attempt.model_copy(deep=True)

        parsed_id = uuid.UUID(str(operation_id))
        async with self._database.transaction() as connection:
            await self._repository.insert_attempt(
                connection,
                operation_id=parsed_id,
                attempt_number=attempt.attempt_number,
                outcome=attempt.outcome.value,
                retryable=attempt.retryable,
                started_at=attempt.started_at,
                finished_at=attempt.finished_at,
                duration_ms=attempt.duration_ms,
                status_code=attempt.status_code,
                error_type=attempt.error_type,
                error_code=attempt.error_code,
                error_message=attempt.error_message,
                execution_id=attempt.execution_id,
                retry_after_seconds=attempt.retry_after_seconds,
                delay_seconds=attempt.delay_seconds,
                next_retry_at=attempt.next_retry_at,
                detail=attempt.detail,
                metadata=json.dumps(attempt.metadata, ensure_ascii=False, default=str),
            )
        return attempt.model_copy(deep=True)

    async def list_attempts(self, operation_id: str) -> list[AttemptRecord]:
        if self._database is None:
            async with self._memory_lock:
                return [
                    attempt.model_copy(deep=True)
                    for attempt in self._memory.get(operation_id, [])
                ]

        try:
            parsed_id = uuid.UUID(str(operation_id))
        except (AttributeError, TypeError, ValueError):
            return []
        async with self._database.connection() as connection:
            rows = await self._repository.list_by_operation(
                connection, operation_id=parsed_id
            )
        return [_row_to_attempt(row) for row in rows]
