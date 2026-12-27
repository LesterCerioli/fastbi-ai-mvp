import pytest
from fastapi.testclient import TestClient

from app.main import app, get_client, get_operation_manager
from freellm.errors import FreeLLMRequestError, FreeLLMUnavailableError
from freellm.models import ChatCompletionResponse
from freellm.operations import OperationManager


class FlakyClient:
    def __init__(self):
        self.calls = 0

    async def create_chat_completion(self, request, *, request_id=None):
        self.calls += 1
        if self.calls == 1:
            raise FreeLLMUnavailableError(
                message="temporarily unavailable",
                status_code=503,
                error_type="service_unavailable",
                code="provider_degraded",
            )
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


class PermanentErrorClient:
    def __init__(self):
        self.calls = 0

    async def create_chat_completion(self, request, *, request_id=None):
        self.calls += 1
        raise FreeLLMRequestError(
            message="bad request",
            status_code=400,
            error_type="invalid_request_error",
            code="provider_rejected_request",
        )


@pytest.fixture(autouse=True)
def in_memory_operations():
    manager = OperationManager()
    app.dependency_overrides[get_operation_manager] = lambda: manager
    try:
        yield manager
    finally:
        app.dependency_overrides.pop(get_operation_manager, None)
        app.dependency_overrides.pop(get_client, None)
        app.dependency_overrides.pop(get_operation_manager, None)


def test_chat_completion_recovers_from_transient_failure(monkeypatch):
    sleeps = []

    async def fake_sleep(value):
        sleeps.append(value)

    monkeypatch.setattr(
        "app.services.ai_operation_recovery_service.asyncio.sleep", fake_sleep
    )
    flaky = FlakyClient()
    app.dependency_overrides[get_client] = lambda: flaky
    with TestClient(app) as client:
        response = client.post(
            "/freellm/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        operation_id = response.headers["X-Operation-ID"]
        operation = client.get(f"/ai/operations/{operation_id}").json()
        attempts_response = client.get(f"/ai/operations/{operation_id}/attempts")

    assert response.status_code == 200
    assert flaky.calls == 2
    assert len(sleeps) == 1
    assert sleeps[0] >= 0
    assert operation["state"] == "COMPLETED"
    assert operation["attempts"] == 2
    assert [event["to_state"] for event in operation["history"]] == [
        "RECEIVED",
        "PROCESSING",
        "RETRYING",
        "PROCESSING",
        "COMPLETED",
    ]
    assert attempts_response.status_code == 200
    body = attempts_response.json()
    assert body["count"] == 2
    assert [attempt["outcome"] for attempt in body["attempts"]] == [
        "FAILED_TRANSIENT",
        "SUCCEEDED",
    ]


def test_chat_completion_does_not_retry_permanent_failure(monkeypatch):
    sleeps = []

    async def fake_sleep(value):
        sleeps.append(value)

    monkeypatch.setattr(
        "app.services.ai_operation_recovery_service.asyncio.sleep", fake_sleep
    )
    failing = PermanentErrorClient()
    app.dependency_overrides[get_client] = lambda: failing
    with TestClient(app) as client:
        response = client.post(
            "/freellm/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        operation_id = response.headers["X-Operation-ID"]
        operation = client.get(f"/ai/operations/{operation_id}").json()
        attempts = client.get(f"/ai/operations/{operation_id}/attempts").json()

    assert response.status_code == 400
    assert failing.calls == 1
    assert sleeps == []
    assert operation["state"] == "FAILED"
    assert operation["error"]["type"] == "non_retryable_error"
    assert attempts["count"] == 1
    assert attempts["attempts"][0]["outcome"] == "FAILED_PERMANENT"


def test_attempts_endpoint_returns_404_for_unknown_operation():
    with TestClient(app) as client:
        response = client.get("/ai/operations/missing/attempts")
    assert response.status_code == 404
