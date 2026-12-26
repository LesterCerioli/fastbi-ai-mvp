from __future__ import annotations

import uuid
from typing import Any

_REQUEST_COLUMNS = """
    id,
    operation_id,
    kind,
    payload,
    next_attempt_at,
    lease_owner,
    lease_expires_at,
    created_at,
    updated_at
"""


class AIOperationRequestsRepository:
    async def create_request(
        self,
        connection: Any,
        *,
        operation_id: uuid.UUID,
        kind: str,
        payload: str,
        next_attempt_at: Any,
        now: Any,
    ) -> Any:
        return await connection.fetchrow(
            f"""
            INSERT INTO fastbi_ai.ai_operation_requests (
                operation_id,
                kind,
                payload,
                next_attempt_at,
                created_at,
                updated_at
            )
            VALUES ($1, $2, $3::jsonb, $4, $5, $5)
            RETURNING {_REQUEST_COLUMNS}
            """,
            operation_id,
            kind,
            payload,
            next_attempt_at,
            now,
        )

    async def get_by_operation(self, connection: Any, operation_id: uuid.UUID) -> Any:
        return await connection.fetchrow(
            f"""
            SELECT {_REQUEST_COLUMNS}
            FROM fastbi_ai.ai_operation_requests
            WHERE operation_id = $1
            """,
            operation_id,
        )

    async def claim_due(
        self,
        connection: Any,
        *,
        now: Any,
        worker_id: str,
        lease_expires_at: Any,
    ) -> Any:
        return await connection.fetchrow(
            f"""
            WITH candidate AS (
                SELECT r.id
                FROM fastbi_ai.ai_operation_requests r
                JOIN fastbi_ai.ai_operations o ON o.id = r.operation_id
                WHERE o.state IN ('QUEUED', 'RECEIVED', 'PROCESSING', 'RETRYING')
                  AND r.next_attempt_at <= $1
                  AND (r.lease_expires_at IS NULL OR r.lease_expires_at <= $1)
                ORDER BY r.next_attempt_at ASC, r.created_at ASC
                FOR UPDATE OF r SKIP LOCKED
                LIMIT 1
            )
            UPDATE fastbi_ai.ai_operation_requests r
            SET lease_owner = $2,
                lease_expires_at = $3,
                updated_at = $1
            FROM candidate c
            WHERE r.id = c.id
            RETURNING
                r.id,
                r.operation_id,
                r.kind,
                r.payload,
                r.next_attempt_at,
                r.lease_owner,
                r.lease_expires_at,
                r.created_at,
                r.updated_at
            """,
            now,
            worker_id,
            lease_expires_at,
        )

    async def renew_lease(
        self,
        connection: Any,
        *,
        request_id: uuid.UUID,
        worker_id: str,
        lease_expires_at: Any,
        now: Any,
    ) -> bool:
        value = await connection.fetchval(
            """
            UPDATE fastbi_ai.ai_operation_requests
            SET lease_expires_at = $3,
                updated_at = $4
            WHERE id = $1 AND lease_owner = $2
            RETURNING 1
            """,
            request_id,
            worker_id,
            lease_expires_at,
            now,
        )
        return value is not None

    async def release_lease(
        self,
        connection: Any,
        *,
        request_id: uuid.UUID,
        worker_id: str,
        next_attempt_at: Any,
        now: Any,
    ) -> bool:
        value = await connection.fetchval(
            """
            UPDATE fastbi_ai.ai_operation_requests
            SET lease_owner = NULL,
                lease_expires_at = NULL,
                next_attempt_at = $3,
                updated_at = $4
            WHERE id = $1 AND lease_owner = $2
            RETURNING 1
            """,
            request_id,
            worker_id,
            next_attempt_at,
            now,
        )
        return value is not None

    async def delete_by_operation(self, connection: Any, operation_id: uuid.UUID) -> None:
        await connection.execute(
            """
            DELETE FROM fastbi_ai.ai_operation_requests
            WHERE operation_id = $1
            """,
            operation_id,
        )
