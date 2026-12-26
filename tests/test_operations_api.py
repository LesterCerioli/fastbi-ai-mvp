import pytest
from fastapi.testclient import TestClient

from app.main import app, get_client, get_operation_manager
from freellm.models import ChatCompletionResponse
from freellm.operations import OperationManager, OperationState


class SuccessClient:
    async def create_chat_completion(self, request, *, request_id=None):
        return ChatCompletionResponse.model_validate(
            {
                "id": "chat-1",
                "object": "chat.completion",
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            }
        )


class InvalidSuccessClient:
    async def create_chat_completion(self, request, *, request_id=None):
        return ChatCompletionResponse.model_validate(
            {"id": "chat-1", "object": "chat.completion", "model": "m", "choices": []}
        )


@pytest.fixture(autouse=True)
def use_in_memory_operations():
    manager = OperationManager()
    app.dependency_overrides[get_operation_manager] = lambda: manager
    try:
        yield manager
    finally:
        app.dependency_overrides.pop(get_operation_manager, None)


def test_operation_api_lifecycle_and_queries():
    with TestClient(app) as client:
        created = client.post(
            "/ai/operations",
            json={"request_id": "req-api", "metadata": {"kind": "test"}},
        )
        assert created.status_code == 201
        op = created.json()
        operation_id = op["operation_id"]
        assert op["state"] == "QUEUED"
        assert op["request_id"] == "req-api"

        active = client.get("/ai/operations/active")
        assert active.status_code == 200
        assert any(item["operation_id"] == operation_id for item in active.json()["operations"])

        assert client.post(f"/ai/operations/{operation_id}/receive").json()["state"] == "RECEIVED"
        assert (
            client.post(f"/ai/operations/{operation_id}/processing").json()["state"]
            == "PROCESSING"
        )

        invalid = client.post(
            f"/ai/operations/{operation_id}/receive",
            json={"detail": "não permitido"},
        )
        assert invalid.status_code == 409
        assert invalid.json()["error"]["type"] == "invalid_operation_transition"
        assert invalid.json()["error"]["from_state"] == "PROCESSING"

        invalid_result = client.post(
            f"/ai/operations/{operation_id}/complete", json={"result": None}
        )
        assert invalid_result.status_code == 422
        assert client.get(f"/ai/operations/{operation_id}").json()["state"] == "PROCESSING"

        completed = client.post(
            f"/ai/operations/{operation_id}/complete",
            json={"result": {"answer": "ok"}},
        )
        assert completed.status_code == 200
        body = completed.json()
        assert body["state"] == "COMPLETED"
        assert body["result"] == {"answer": "ok"}
        assert body["completed_at"] is not None

        assert (
            client.post(f"/ai/operations/{operation_id}/cancel").status_code == 409
        )
        assert client.get("/ai/operations/missing").status_code == 404

        completed_list = client.get("/ai/operations", params={"state": "COMPLETED"})
        assert completed_list.status_code == 200
        assert any(
            item["operation_id"] == operation_id
            for item in completed_list.json()["operations"]
        )


def test_chat_completion_tracks_operation_and_validates_result():
    app.dependency_overrides[get_client] = lambda: SuccessClient()
    try:
        with TestClient(app) as client:
            response = client.post(
                "/freellm/chat/completions",
                json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            )
            operation_id = response.headers.get("X-Operation-ID")
            operation = client.get(f"/ai/operations/{operation_id}").json()
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert operation_id
    assert operation["state"] == "COMPLETED"
    assert operation["metadata"]["kind"] == "chat_completion"
    assert operation["metadata"]["model"] == "auto"
    assert operation["attempts"] == 1
    assert operation["history"][0]["to_state"] == "RECEIVED"
    assert operation["completed_at"] is not None


def test_chat_completion_invalid_result_marks_operation_failed():
    app.dependency_overrides[get_client] = lambda: InvalidSuccessClient()
    try:
        with TestClient(app) as client:
            response = client.post(
                "/freellm/chat/completions",
                json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            )
            operation_id = response.headers.get("X-Operation-ID")
            operation = client.get(f"/ai/operations/{operation_id}").json()
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 502
    assert operation["state"] == "FAILED"
    assert operation["error"]["type"] == "result_validation_failed"
    assert operation["completed_at"] is not None
