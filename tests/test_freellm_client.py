import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from freellm.client import FreeLLMClient, _error_from_response
from freellm.config import FreeLLMSettings
from freellm.errors import (
    FreeLLMAuthenticationError,
    FreeLLMRateLimitError,
    FreeLLMRequestError,
    FreeLLMServerError,
    FreeLLMUnavailableError,
)
from freellm.models import ChatCompletionRequest, ChatMessage


class FakeTransport:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def post(self, url, *, headers, json, timeout):
        self.calls += 1
        return self._responses.pop(0)

    async def get(self, url, *, headers, timeout):
        self.calls += 1
        return self._responses.pop(0)

    async def aclose(self):
        return None


def make_settings():
    return FreeLLMSettings(FREELLM_BASE_URL="http://local.test", FREELLM_API_KEY="k", FREELLM_TIMEOUT_SECONDS=5, FREELLM_MAX_RETRIES=2)


def test_error_mapping_auth():
    resp = httpx.Response(401, json={"error": {"message": "Invalid API key", "type": "authentication_error"}})
    err = _error_from_response(resp)
    assert isinstance(err, FreeLLMAuthenticationError)
    assert err.error_type == "authentication_error"


def test_error_mapping_429_retry_after():
    resp = httpx.Response(429, headers={"Retry-After": "7"}, json={"error": {"message": "rate limited", "type": "rate_limit_error", "code": "x"}})
    err = _error_from_response(resp)
    assert isinstance(err, FreeLLMRateLimitError)
    assert err.retry_after_seconds == 7.0
    assert err.code == "x"


def test_error_mapping_404_model():
    resp = httpx.Response(404, json={"error": {"message": "not found", "type": "invalid_request_error", "code": "model_not_found"}, "execution_id": "e1"})
    err = _error_from_response(resp)
    assert isinstance(err, FreeLLMRequestError)
    assert err.code == "model_not_found"
    assert err.execution_id == "e1"


@pytest.mark.asyncio
async def test_retries_on_429_then_succeeds(monkeypatch):
    sleeps = []

    async def fake_sleep(v):
        sleeps.append(v)

    monkeypatch.setattr("freellm.client.asyncio.sleep", fake_sleep)
    transport = FakeTransport([
        httpx.Response(429, headers={"Retry-After": "1"}, json={"error": {"message": "rl", "type": "rate_limit_error"}}),
        httpx.Response(200, json={"id": "1", "object": "chat.completion", "model": "m", "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}),
    ])
    client = FreeLLMClient(make_settings(), transport=transport)
    out = await client.create_chat_completion(ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")]))
    assert out.model == "m"
    assert transport.calls == 2
    assert sleeps == [1.0]


@pytest.mark.asyncio
async def test_no_retry_on_400():
    transport = FakeTransport([
        httpx.Response(400, json={"error": {"message": "bad", "type": "invalid_request_error"}}),
    ])
    client = FreeLLMClient(make_settings(), transport=transport)
    with pytest.raises(FreeLLMRequestError):
        await client.create_chat_completion(ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")]))
    assert transport.calls == 1


def test_error_mapping_502_provider_error():
    resp = httpx.Response(
        502,
        json={
            "error": {
                "message": "All routed attempts failed",
                "type": "provider_error",
                "code": "upstream_failed",
            },
            "execution_id": "e2",
        },
    )
    err = _error_from_response(resp)
    assert isinstance(err, FreeLLMUnavailableError)
    assert err.error_type == "provider_error"
    assert err.code == "upstream_failed"
    assert err.execution_id == "e2"


def test_error_mapping_429_retry_at_ms_without_header():
    retry_at = int(time.time() * 1000) + 5000
    resp = httpx.Response(
        429,
        json={
            "error": {
                "message": "rate limited",
                "type": "rate_limit_error",
                "code": "rate_limit_exceeded",
                "retryAtMs": retry_at,
            },
            "execution_id": "e3",
        },
    )
    err = _error_from_response(resp)
    assert isinstance(err, FreeLLMRateLimitError)
    assert err.retry_at_ms == retry_at
    assert err.retry_after_seconds is not None
    assert 0 < err.retry_after_seconds <= 5.1


def test_error_mapping_retry_after_http_date():
    reset = datetime.now(UTC) + timedelta(seconds=10)
    resp = httpx.Response(
        429,
        headers={"Retry-After": format_datetime(reset, usegmt=True)},
        json={"error": {"message": "rl", "type": "rate_limit_error"}},
    )
    err = _error_from_response(resp)
    assert isinstance(err, FreeLLMRateLimitError)
    assert err.retry_after_seconds is not None
    assert 0 < err.retry_after_seconds <= 10.5


@pytest.mark.asyncio
async def test_retries_on_503_then_succeeds(monkeypatch):
    sleeps = []

    async def fake_sleep(v):
        sleeps.append(v)

    monkeypatch.setattr("freellm.client.asyncio.sleep", fake_sleep)
    transport = FakeTransport([
        httpx.Response(
            503,
            json={
                "error": {
                    "message": "degraded",
                    "type": "service_unavailable",
                    "code": "provider_degraded",
                }
            },
        ),
        httpx.Response(
            200,
            json={
                "id": "1",
                "object": "chat.completion",
                "model": "m",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
                ],
            },
        ),
    ])
    client = FreeLLMClient(make_settings(), transport=transport)
    out = await client.create_chat_completion(
        ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")])
    )
    assert out.model == "m"
    assert transport.calls == 2
    assert len(sleeps) == 1 and sleeps[0] >= 0


@pytest.mark.asyncio
async def test_long_retry_after_returns_without_waiting():
    transport = FakeTransport([
        httpx.Response(
            429,
            headers={"Retry-After": "600"},
            json={
                "error": {
                    "message": "quota",
                    "type": "rate_limit_error",
                    "code": "rate_limit_exceeded",
                }
            },
        ),
    ])
    client = FreeLLMClient(make_settings(), transport=transport)
    with pytest.raises(FreeLLMRateLimitError) as excinfo:
        await client.create_chat_completion(
            ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")])
        )
    assert excinfo.value.retry_after_seconds == 600.0
    assert transport.calls == 1


@pytest.mark.asyncio
async def test_no_retry_on_409_idempotency_conflict():
    transport = FakeTransport([
        httpx.Response(
            409,
            json={
                "error": {"message": "idempotency_key_conflict", "type": "invalid_request_error"},
                "execution_id": "e4",
            },
        ),
    ])
    client = FreeLLMClient(make_settings(), transport=transport)
    with pytest.raises(FreeLLMRequestError):
        await client.create_chat_completion(
            ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")])
        )
    assert transport.calls == 1


@pytest.mark.asyncio
async def test_malformed_success_json_raises_server_error():
    transport = FakeTransport([httpx.Response(200, text="not-json")])
    client = FreeLLMClient(make_settings(), transport=transport)
    with pytest.raises(FreeLLMServerError):
        await client.create_chat_completion(
            ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")])
        )
    assert transport.calls == 1


@pytest.mark.asyncio
async def test_streaming_rejected_without_calling_transport():
    transport = FakeTransport([])
    client = FreeLLMClient(make_settings(), transport=transport)
    with pytest.raises(FreeLLMRequestError) as excinfo:
        await client.create_chat_completion(
            ChatCompletionRequest(
                model="auto",
                messages=[ChatMessage(role="user", content="hi")],
                stream=True,
            )
        )
    assert excinfo.value.code == "streaming_unsupported"
    assert transport.calls == 0


@pytest.mark.asyncio
async def test_internal_retries_can_be_disabled_for_operation_recovery():
    transport = FakeTransport(
        [
            httpx.Response(
                503,
                json={
                    "error": {
                        "message": "degraded",
                        "type": "service_unavailable",
                        "code": "provider_degraded",
                    }
                },
            )
        ]
    )
    client = FreeLLMClient(make_settings(), transport=transport)
    with pytest.raises(FreeLLMUnavailableError):
        await client.create_chat_completion(
            ChatCompletionRequest(
                model="auto", messages=[ChatMessage(role="user", content="hi")]
            ),
            internal_retries=False,
        )
    assert transport.calls == 1
