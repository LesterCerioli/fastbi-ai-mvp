from __future__ import annotations

import uuid
from typing import Any

_OPERATION_COLUMNS = """
    id,
    request_id,
    state,
    metadata,
    result,
    error,
    attempts,
    revision,
    created_at,
    updated_at,
    started_at,
    completed_at
"""

_EVENT_COLUMNS = """
    id,
    operation_id,
    from_state,
    to_state,
    detail,
    occurred_at
"""


class AIOperationsRepository:
    
    async def advisory_lock(self, connection: Any, lock_key: int) -> None:
        await connection.execute("SELECT pg_advisory_xact_lock($1)", lock_key)

    async def create_operation(
        self,
        connection: Any,
        *,
        request_id: str | None,
        state: str,
        metadata: str,
        attempts: int,
        created_at: Any,
        updated_at: Any,
        started_at: Any,
        completed_at: Any,
    ) -> Any:
        return await connection.fetchrow(
            f"""
            INSERT INTO fastbi_ai.ai_operations (
                request_id,
                state,
                metadata,
                attempts,
                revision,
                created_at,
                updated_at,
                started_at,
                completed_at
            )
            VALUES ($1, $2, $3::jsonb, $4, 1, $5, $6, $7, $8)
            RETURNING {_OPERATION_COLUMNS}
            """,
            request_id,
            state,
            metadata,
            attempts,
            created_at,
            updated_at,
            started_at,
            completed_at,
        )

    async def create_event(
        self,
        connection: Any,
        *,
        operation_id: Any,
        from_state: str | None,
        to_state: str,
        detail: str | None,
        occurred_at: Any,
    ) -> Any:
        return await connection.fetchrow(
            f"""
            INSERT INTO fastbi_ai.ai_operation_events (
                operation_id,
                from_state,
                to_state,
                detail,
                occurred_at
            )
            VALUES ($1, $2, $3, $4, $5)
            RETURNING {_EVENT_COLUMNS}
            """,
            operation_id,
            from_state,
            to_state,
            detail,
            occurred_at,
        )

    async def get_by_id(self, connection: Any, operation_id: uuid.UUID) -> Any:
        return await connection.fetchrow(
            f"""
            SELECT {_OPERATION_COLUMNS}
            FROM fastbi_ai.ai_operations
            WHERE id = $1
            """,
            operation_id,
        )

    async def lock_by_id(self, connection: Any, operation_id: uuid.UUID) -> Any:
        return await connection.fetchrow(
            f"""
            SELECT {_OPERATION_COLUMNS}
            FROM fastbi_ai.ai_operations
            WHERE id = $1
            FOR UPDATE
            """,
            operation_id,
        )

    async def update_operation(
        self,
        connection: Any,
        *,
        operation_id: uuid.UUID,
        expected_revision: int,
        state: str,
        metadata: str,
        result: str | None,
        error: str | None,
        attempts: int,
        updated_at: Any,
        started_at: Any,
        completed_at: Any,
    ) -> Any:
        return await connection.fetchrow(
            f"""
            UPDATE fastbi_ai.ai_operations
            SET
                state = $3,
                metadata = $4::jsonb,
                result = $5::jsonb,
                error = $6::jsonb,
                attempts = $7,
                revision = revision + 1,
                updated_at = $8,
                started_at = $9,
                completed_at = $10
            WHERE id = $1 AND revision = $2
            RETURNING {_OPERATION_COLUMNS}
            """,
            operation_id,
            expected_revision,
            state,
            metadata,
            result,
            error,
            attempts,
            updated_at,
            started_at,
            completed_at,
        )

    async def count_active(self, connection: Any, *, active_states: list[str]) -> int:
        value = await connection.fetchval(
            """
            SELECT count(*)
            FROM fastbi_ai.ai_operations
            WHERE state = ANY($1::varchar[])
            """,
            active_states,
        )
        return int(value or 0)

    async def list_operations(
        self,
        connection: Any,
        *,
        states: list[str] | None,
        active_only: bool,
        active_states: list[str],
        limit: int,
        offset: int,
    ) -> list[Any]:
        rows = await connection.fetch(
            f"""
            SELECT {_OPERATION_COLUMNS}
            FROM fastbi_ai.ai_operations
            WHERE ($1::varchar[] IS NULL OR state = ANY($1::varchar[]))
              AND (NOT $2::boolean OR state = ANY($3::varchar[]))
            ORDER BY created_at ASC, id ASC
            LIMIT $4 OFFSET $5
            """,
            states,
            active_only,
            active_states,
            limit,
            offset,
        )
        return list(rows)

    async def fetch_events(self, connection: Any, *, operation_ids: list[uuid.UUID]) -> list[Any]:
        if not operation_ids:
            return []
        rows = await connection.fetch(
            f"""
            SELECT {_EVENT_COLUMNS}
            FROM fastbi_ai.ai_operation_events
            WHERE operation_id = ANY($1::uuid[])
            ORDER BY occurred_at ASC, id ASC
            """,
            operation_ids,
        )
        return list(rows)
