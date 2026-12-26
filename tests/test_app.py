from fastapi.testclient import TestClient

from app.main import app, get_client
from freellm.errors import FreeLLMRateLimitError


class RaisingClient:
    async def create_chat_completion(self, request, *, request_id=None):
        raise FreeLLMRateLimitError(
            message="rate limited",
            status_code=429,
            error_type="rate_limit_error",
            code="rate_limit_exceeded",
            execution_id="exec-1",
            retry_after_seconds=7.0,
            retry_at_ms=1_900_000_000_000,
        )


def test_operational_profile_endpoint():
    with TestClient(app) as client:
        response = client.get("/freellm/operational-profile")
    assert response.status_code == 200
    body = response.json()
    assert "fallback" in body
    assert "python_integration_guidelines" in body


def test_freellm_error_handler_exposes_retry_metadata():
    app.dependency_overrides[get_client] = lambda: RaisingClient()
    try:
        with TestClient(app) as client:
            response = client.post(
                "/freellm/chat/completions",
                json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "7"
    error = response.json()["error"]
    assert error["type"] == "rate_limit_error"
    assert error["code"] == "rate_limit_exceeded"
    assert error["execution_id"] == "exec-1"
    assert error["retry_at_ms"] == 1_900_000_000_000
