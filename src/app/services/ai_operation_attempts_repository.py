from __future__ import annotations

import uuid
from typing import Any

_ATTEMPT_COLUMNS = """
    id,
    operation_id,
    attempt_number,
    outcome,
    retryable,
    started_at,
    finished_at,
    duration_ms,
    status_code,
    error_type,
    error_code,
    error_message,
    execution_id,
    retry_after_seconds,
    delay_seconds,
    next_retry_at,
    detail,
    metadata
"""


class AIOperationAttemptsRepository:
    async def insert_attempt(
        self,
        connection: Any,
        *,
        operation_id: uuid.UUID,
        attempt_number: int,
        outcome: str,
        retryable: bool,
        started_at: Any,
        finished_at: Any,
        duration_ms: float,
        status_code: int | None,
        error_type: str | None,
        error_code: str | None,
        error_message: str | None,
        execution_id: str | None,
        retry_after_seconds: float | None,
        delay_seconds: float | None,
        next_retry_at: Any,
        detail: str | None,
        metadata: str,
    ) -> Any:
        return await connection.fetchrow(
            f"""
            INSERT INTO fastbi_ai.ai_operation_attempts (
                operation_id,
                attempt_number,
                outcome,
                retryable,
                started_at,
                finished_at,
                duration_ms,
                status_code,
                error_type,
                error_code,
                error_message,
                execution_id,
                retry_after_seconds,
                delay_seconds,
                next_retry_at,
                detail,
                metadata
            )
            VALUES (
                $1, $2, $3, $4, $5, $6, $7, $8, $9, $10,
                $11, $12, $13, $14, $15, $16, $17::jsonb
            )
            RETURNING {_ATTEMPT_COLUMNS}
            """,
            operation_id,
            attempt_number,
            outcome,
            retryable,
            started_at,
            finished_at,
            duration_ms,
            status_code,
            error_type,
            error_code,
            error_message,
            execution_id,
            retry_after_seconds,
            delay_seconds,
            next_retry_at,
            detail,
            metadata,
        )

    async def list_by_operation(
        self,
        connection: Any,
        *,
        operation_id: uuid.UUID,
    ) -> list[Any]:
        rows = await connection.fetch(
            f"""
            SELECT {_ATTEMPT_COLUMNS}
            FROM fastbi_ai.ai_operation_attempts
            WHERE operation_id = $1
            ORDER BY attempt_number ASC, started_at ASC, id ASC
            """,
            operation_id,
        )
        return list(rows)

    async def list_due_retries(
        self,
        connection: Any,
        *,
        now: Any,
        limit: int = 100,
    ) -> list[Any]:
        rows = await connection.fetch(
            f"""
            SELECT {_ATTEMPT_COLUMNS}
            FROM fastbi_ai.ai_operation_attempts
            WHERE outcome = 'FAILED_TRANSIENT'
              AND next_retry_at IS NOT NULL
              AND next_retry_at <= $1
            ORDER BY next_retry_at ASC, attempt_number ASC
            LIMIT $2
            """,
            now,
            limit,
        )
        return list(rows)
