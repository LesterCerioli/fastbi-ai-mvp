from __future__ import annotations

from typing import Any, Protocol

import httpx

from .config import FreeLLMSettings


class AsyncHTTPTransport(Protocol):
    async def post(
        self, url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: httpx.Timeout
    ) -> httpx.Response: ...

    async def get(self, url: str, *, headers: dict[str, str], timeout: httpx.Timeout) -> httpx.Response: ...

    async def aclose(self) -> None: ...


class HttpxTransport:
    def __init__(self, client: httpx.AsyncClient | None = None, settings: FreeLLMSettings | None = None) -> None:
        limits = httpx.Limits(
            max_connections=settings.max_connections if settings else 100,
            max_keepalive_connections=settings.max_keepalive_connections if settings else 20,
        )
        timeout = httpx.Timeout(settings.timeout_seconds if settings else 60.0)
        self._client = client or httpx.AsyncClient(timeout=timeout, limits=limits)
        self._owns_client = client is None

    async def post(
        self, url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: httpx.Timeout
    ) -> httpx.Response:
        return await self._client.post(url, headers=headers, json=json, timeout=timeout)

    async def get(self, url: str, *, headers: dict[str, str], timeout: httpx.Timeout) -> httpx.Response:
        return await self._client.get(url, headers=headers, timeout=timeout)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
