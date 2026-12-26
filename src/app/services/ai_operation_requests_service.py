from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from .ai_operation_requests_repository import AIOperationRequestsRepository
from .database import Database


class QueuedOperationRequest(BaseModel):
    queue_id: str
    operation_id: str
    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)
    next_attempt_at: datetime
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


def _load_payload(value: Any) -> dict[str, Any]:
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


def _row_to_queued_request(row: Any) -> QueuedOperationRequest:
    return QueuedOperationRequest(
        queue_id=str(row["id"]),
        operation_id=str(row["operation_id"]),
        kind=row["kind"],
        payload=_load_payload(row["payload"]),
        next_attempt_at=row["next_attempt_at"],
        lease_owner=row["lease_owner"],
        lease_expires_at=row["lease_expires_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class AIOperationRequestsService:
    def __init__(
        self,
        database: Database,
        *,
        repository: AIOperationRequestsRepository | None = None,
    ) -> None:
        self._database = database
        self._repository = repository or AIOperationRequestsRepository()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    async def enqueue(
        self,
        operation_id: str,
        *,
        kind: str,
        payload: dict[str, Any] | None = None,
        next_attempt_at: datetime | None = None,
    ) -> QueuedOperationRequest:
        parsed_operation_id = uuid.UUID(str(operation_id))
        now = self._now()
        async with self._database.transaction() as connection:
            row = await self._repository.create_request(
                connection,
                operation_id=parsed_operation_id,
                kind=kind,
                payload=json.dumps(payload or {}, ensure_ascii=False, default=str),
                next_attempt_at=next_attempt_at or now,
                now=now,
            )
        return _row_to_queued_request(row)

    async def get_by_operation(self, operation_id: str) -> QueuedOperationRequest | None:
        try:
            parsed_operation_id = uuid.UUID(str(operation_id))
        except (AttributeError, TypeError, ValueError):
            return None
        async with self._database.connection() as connection:
            row = await self._repository.get_by_operation(
                connection, operation_id=parsed_operation_id
            )
        return _row_to_queued_request(row) if row is not None else None

    async def claim_due(
        self,
        *,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> QueuedOperationRequest | None:
        claim_time = now or self._now()
        lease_expires_at = claim_time + timedelta(seconds=max(1.0, lease_seconds))
        async with self._database.transaction() as connection:
            row = await self._repository.claim_due(
                connection,
                now=claim_time,
                worker_id=worker_id,
                lease_expires_at=lease_expires_at,
            )
        return _row_to_queued_request(row) if row is not None else None

    async def renew_lease(
        self,
        request_id: str,
        *,
        worker_id: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> bool:
        renew_time = now or self._now()
        lease_expires_at = renew_time + timedelta(seconds=max(1.0, lease_seconds))
        async with self._database.transaction() as connection:
            return await self._repository.renew_lease(
                connection,
                request_id=uuid.UUID(str(request_id)),
                worker_id=worker_id,
                lease_expires_at=lease_expires_at,
                now=renew_time,
            )

    async def release_lease(
        self,
        request_id: str,
        *,
        worker_id: str,
        next_attempt_at: datetime,
    ) -> bool:
        now = self._now()
        async with self._database.transaction() as connection:
            return await self._repository.release_lease(
                connection,
                request_id=uuid.UUID(str(request_id)),
                worker_id=worker_id,
                next_attempt_at=next_attempt_at,
                now=now,
            )

    async def remove_by_operation(self, operation_id: str) -> None:
        try:
            parsed_operation_id = uuid.UUID(str(operation_id))
        except (AttributeError, TypeError, ValueError):
            return
        async with self._database.transaction() as connection:
            await self._repository.delete_by_operation(
                connection, operation_id=parsed_operation_id
            )
