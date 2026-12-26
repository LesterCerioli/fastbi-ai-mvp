import json
import uuid
from contextlib import asynccontextmanager

import pytest

from app.services.ai_operations_repository import AIOperationsRepository
from app.services.ai_operations_service import AIOperationsService
from freellm.operations import (
    InvalidOperationTransitionError,
    OperationConcurrencyLimitError,
    OperationNotFoundError,
    OperationState,
    OperationValidationError,
)


class RecordingConnection:
    def __init__(self):
        self.calls = []
        self.row = None

    async def execute(self, sql, *args):
        self.calls.append(("execute", sql, args))
        return "SELECT 1"

    async def fetchrow(self, sql, *args):
        self.calls.append(("fetchrow", sql, args))
        return self.row

    async def fetch(self, sql, *args):
        self.calls.append(("fetch", sql, args))
        return []

    async def fetchval(self, sql, *args):
        self.calls.append(("fetchval", sql, args))
        return 0


@pytest.mark.asyncio
async def test_repository_uses_parameterized_sql_without_embedding_values():
    connection = RecordingConnection()
    repository = AIOperationsRepository()
    malicious = "x'); DROP TABLE fastbi_ai.ai_operations; --"

    await repository.create_operation(
        connection,
        request_id=malicious,
        state="QUEUED",
        metadata=json.dumps({"note": malicious}),
        attempts=0,
        created_at="now",
        updated_at="now",
        started_at=None,
        completed_at=None,
    )
    await repository.list_operations(
        connection,
        states=[malicious],
        active_only=True,
        active_states=["QUEUED"],
        limit=10,
        offset=0,
    )

    assert len(connection.calls) == 2
    for _, sql, args in connection.calls:
        assert malicious not in sql
        assert "$1" in sql
        assert any(malicious in str(arg) for arg in args)


class FakeDatabase:
    @asynccontextmanager
    async def connection(self):
        yield object()

    @asynccontextmanager
    async def transaction(self):
        yield object()


class FakeRepository(AIOperationsRepository):
    def __init__(self):
        self.rows = {}
        self.events = {}

    async def advisory_lock(self, connection, lock_key):
        return None

    async def create_operation(
        self,
        connection,
        *,
        request_id,
        state,
        metadata,
        attempts,
        created_at,
        updated_at,
        started_at,
        completed_at,
    ):
        operation_id = uuid.uuid4()
        row = {
            "id": operation_id,
            "request_id": request_id,
            "state": state,
            "metadata": metadata,
            "result": None,
            "error": None,
            "attempts": attempts,
            "revision": 1,
            "created_at": created_at,
            "updated_at": updated_at,
            "started_at": started_at,
            "completed_at": completed_at,
        }
        self.rows[operation_id] = row
        self.events[operation_id] = []
        return dict(row)

    async def create_event(
        self,
        connection,
        *,
        operation_id,
        from_state,
        to_state,
        detail,
        occurred_at,
    ):
        event = {
            "id": uuid.uuid4(),
            "operation_id": operation_id,
            "from_state": from_state,
            "to_state": to_state,
            "detail": detail,
            "occurred_at": occurred_at,
        }
        self.events[operation_id].append(event)
        return dict(event)

    async def get_by_id(self, connection, operation_id):
        row = self.rows.get(operation_id)
        return dict(row) if row else None

    async def lock_by_id(self, connection, operation_id):
        return await self.get_by_id(connection, operation_id)

    async def update_operation(
        self,
        connection,
        *,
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
    ):
        row = self.rows.get(operation_id)
        if row is None or row["revision"] != expected_revision:
            return None
        row = {
            **row,
            "state": state,
            "metadata": metadata,
            "result": result,
            "error": error,
            "attempts": attempts,
            "revision": row["revision"] + 1,
            "updated_at": updated_at,
            "started_at": started_at,
            "completed_at": completed_at,
        }
        self.rows[operation_id] = row
        return dict(row)

    async def count_active(self, connection, *, active_states):
        return sum(1 for row in self.rows.values() if row["state"] in active_states)

    async def list_operations(
        self,
        connection,
        *,
        states,
        active_only,
        active_states,
        limit,
        offset,
    ):
        rows = [
            dict(row)
            for row in self.rows.values()
            if (states is None or row["state"] in states)
            and (not active_only or row["state"] in active_states)
        ]
        return rows[offset : offset + limit]

    async def fetch_events(self, connection, *, operation_ids):
        events = []
        for operation_id in operation_ids:
            events.extend(dict(event) for event in self.events.get(operation_id, []))
        return events


@pytest.mark.asyncio
async def test_persistent_service_lifecycle_queries_and_validation():
    repository = FakeRepository()
    service = AIOperationsService(
        FakeDatabase(), repository=repository, max_concurrent=1
    )

    created = await service.create(
        request_id="req-1", metadata={"kind": "test", "nested": {"ok": True}}
    )
    assert created.state is OperationState.QUEUED
    assert created.metadata["nested"]["ok"] is True
    assert created.history[-1].detail == "created"

    with pytest.raises(OperationConcurrencyLimitError):
        await service.create()

    received = await service.receive(created.operation_id)
    processing = await service.start_processing(received.operation_id)
    assert processing.attempts == 1
    assert processing.started_at is not None

    with pytest.raises(OperationValidationError):
        await service.complete(created.operation_id, None)
    assert (await service.get(created.operation_id)).state is OperationState.PROCESSING

    with pytest.raises(InvalidOperationTransitionError):
        await service.receive(created.operation_id)

    completed = await service.complete(created.operation_id, {"answer": "ok"})
    assert completed.state is OperationState.COMPLETED
    assert completed.result == {"answer": "ok"}
    assert completed.completed_at is not None
    assert [event.to_state.value for event in completed.history] == [
        "QUEUED",
        "RECEIVED",
        "PROCESSING",
        "COMPLETED",
    ]

    active = await service.list_active()
    assert active == []
    listed = await service.list_operations(states=[OperationState.COMPLETED])
    assert [item.operation_id for item in listed] == [completed.operation_id]

    with pytest.raises(OperationNotFoundError):
        await service.get("not-a-uuid")
    with pytest.raises(OperationNotFoundError):
        await service.get(str(uuid.uuid4()))
