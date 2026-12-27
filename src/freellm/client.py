from __future__ import annotations

import asyncio
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from .config import FreeLLMSettings
from .errors import (
    FreeLLMAuthenticationError,
    FreeLLMError,
    FreeLLMRateLimitError,
    FreeLLMRequestError,
    FreeLLMServerError,
    FreeLLMUnavailableError,
)
from .models import ChatCompletionRequest, ChatCompletionResponse
from .transport import AsyncHTTPTransport, HttpxTransport

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
_MAX_BACKOFF_SECONDS = 30.0


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        seconds = (parsed - datetime.now(UTC)).total_seconds()
    return seconds if seconds >= 0 else None


def _coerce_retry_at_ms(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _error_from_response(response: httpx.Response) -> FreeLLMError:
    body: dict[str, Any] | None = None
    message = response.text.strip() or f"HTTP {response.status_code}"
    error_type: str | None = None
    code: str | None = None
    execution_id: str | None = None
    retry_at_ms: int | None = None
    try:
        payload = response.json()
        if isinstance(payload, dict):
            body = payload
            err = payload.get("error")
            if isinstance(err, dict):
                message = str(err.get("message") or message)
                error_type = err.get("type") if isinstance(err.get("type"), str) else None
                code = err.get("code") if isinstance(err.get("code"), str) else None
                retry_at_ms = _coerce_retry_at_ms(err.get("retryAtMs"))
            if retry_at_ms is None:
                retry_at_ms = _coerce_retry_at_ms(payload.get("retryAtMs"))
            execution_id = payload.get("execution_id") if isinstance(payload.get("execution_id"), str) else None
    except ValueError:
        body = None

    retry_after = _parse_retry_after(response.headers.get("Retry-After"))
    if retry_after is None and retry_at_ms is not None:
        retry_after = max(0.0, (retry_at_ms - int(time.time() * 1000)) / 1000)

    kwargs = dict(
        message=message,
        status_code=response.status_code,
        error_type=error_type,
        code=code,
        execution_id=execution_id,
        retry_after_seconds=retry_after,
        retry_at_ms=retry_at_ms,
        body=body,
    )
    if response.status_code in (401, 403):
        return FreeLLMAuthenticationError(**kwargs)
    if response.status_code == 429:
        return FreeLLMRateLimitError(**kwargs)
    if response.status_code in (502, 503, 504):
        return FreeLLMUnavailableError(**kwargs)
    if 400 <= response.status_code < 500:
        return FreeLLMRequestError(**kwargs)
    return FreeLLMServerError(**kwargs)


class FreeLLMClient:
    """Cliente async para o gateway FreeLLM (OpenAI-compatible /v1)."""

    def __init__(self, settings: FreeLLMSettings, transport: AsyncHTTPTransport | None = None) -> None:
        self._settings = settings
        self._transport = transport or HttpxTransport(settings=settings)
        self._base_url = settings.base_url.rstrip("/")

    @property
    def settings(self) -> FreeLLMSettings:
        return self._settings

    def _headers(
        self,
        request_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._settings.api_key.get_secret_value()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Request-ID": request_id or str(uuid.uuid4()),
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _timeout(self) -> httpx.Timeout:
        s = self._settings.timeout_seconds
        return httpx.Timeout(timeout=s, connect=min(10.0, s), read=s, write=min(30.0, s), pool=min(10.0, s))

    def _backoff_seconds(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, _MAX_BACKOFF_SECONDS)
        base = min(float(2 ** attempt), _MAX_BACKOFF_SECONDS)
        return random.uniform(0, base)

    def _extract_json(self, response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise FreeLLMServerError(
                message="Resposta JSON inválida do FreeLLM",
                status_code=response.status_code,
            ) from exc
        if not isinstance(data, dict):
            raise FreeLLMServerError(
                message="Resposta JSON inválida do FreeLLM (esperado objeto)",
                status_code=response.status_code,
            )
        return data

    async def _request_with_retries(
        self,
        send: Callable[[], Awaitable[httpx.Response]],
        *,
        operation: str,
        max_retries: int | None = None,
    ) -> httpx.Response:
        retries = self._settings.max_retries if max_retries is None else max(0, max_retries)
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                response = await send()
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt >= retries:
                    raise FreeLLMUnavailableError(
                        message=f"Erro de transporte ao chamar FreeLLM: {exc}"
                    ) from exc
                await asyncio.sleep(self._backoff_seconds(attempt, None))
                continue

            if response.status_code < 400:
                return response

            err = _error_from_response(response)
            last_error = err
            if response.status_code not in _RETRYABLE_STATUS or attempt >= retries:
                raise err
            if (
                err.retry_after_seconds is not None
                and err.retry_after_seconds > self._settings.max_retry_after_seconds
            ):
                raise err
            await asyncio.sleep(self._backoff_seconds(attempt, err.retry_after_seconds))

        raise FreeLLMUnavailableError(message=f"Falha ao {operation} após tentativas") from last_error

    async def close(self) -> None:
        await self._transport.aclose()

    async def __aenter__(self) -> "FreeLLMClient":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def list_models(self) -> dict[str, Any]:
        headers = self._headers()
        timeout = self._timeout()
        response = await self._request_with_retries(
            lambda: self._transport.get(
                f"{self._base_url}/v1/models",
                headers=headers,
                timeout=timeout,
            ),
            operation="listar modelos",
        )
        return self._extract_json(response)

    async def create_chat_completion(
        self,
        request: ChatCompletionRequest,
        *,
        request_id: str | None = None,
        internal_retries: bool = True,
        idempotency_key: str | None = None,
    ) -> ChatCompletionResponse:
        if request.stream:
            raise FreeLLMRequestError(
                message="Streaming SSE não é suportado por este cliente; envie stream=false.",
                status_code=400,
                error_type="invalid_request_error",
                code="streaming_unsupported",
            )
        payload = request.model_dump(exclude_none=True)
        resolved_request_id = request_id or str(uuid.uuid4())
        headers = self._headers(resolved_request_id, idempotency_key)
        timeout = self._timeout()
        response = await self._request_with_retries(
            lambda: self._transport.post(
                f"{self._base_url}/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=timeout,
            ),
            operation="completar requisição",
            max_retries=None if internal_retries else 0,
        )
        return ChatCompletionResponse.model_validate(self._extract_json(response))
