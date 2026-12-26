from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: Literal["system", "user", "assistant", "tool", "developer"]
    content: Any


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = "auto"
    messages: list[ChatMessage] = Field(min_length=1)
    temperature: float | None = None
    max_tokens: int | None = None
    stream: bool = False


class RoutedVia(BaseModel):
    model_config = ConfigDict(extra="allow")

    platform: str | None = None
    model: str | None = None


class ChatChoiceMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: str | None = None
    content: Any = None
    reasoning: str | None = None


class ChatChoice(BaseModel):
    model_config = ConfigDict(extra="allow")

    index: int | None = None
    message: ChatChoiceMessage | None = None
    finish_reason: str | None = None


class ChatCompletionResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = None
    object: str | None = None
    created: int | None = None
    model: str | None = None
    choices: list[ChatChoice] = Field(default_factory=list)
    usage: dict[str, Any] | None = None
    execution_id: str | None = None
    routed_via: RoutedVia | None = Field(default=None, alias="_routed_via")
