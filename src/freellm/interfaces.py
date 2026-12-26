from __future__ import annotations

from typing import Any, Protocol

from .models import ChatCompletionRequest, ChatCompletionResponse


class ChatCompletionGateway(Protocol):
    async def create_chat_completion(
        self, request: ChatCompletionRequest, *, request_id: str | None = None
    ) -> ChatCompletionResponse: ...

    async def list_models(self) -> dict[str, Any]: ...

    async def close(self) -> None: ...
