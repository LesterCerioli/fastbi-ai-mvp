from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class FreeLLMError(Exception):
    message: str
    status_code: int | None = None
    error_type: str | None = None
    code: str | None = None
    execution_id: str | None = None
    retry_after_seconds: float | None = None
    retry_at_ms: int | None = None
    body: dict[str, Any] | None = None

    def __str__(self) -> str:
        base = self.message
        if self.status_code is not None:
            base = f"[{self.status_code}] {base}"
        if self.code:
            base = f"{base} (code={self.code})"
        return base


class FreeLLMAuthenticationError(FreeLLMError):
    pass


class FreeLLMRateLimitError(FreeLLMError):
    pass


class FreeLLMUnavailableError(FreeLLMError):
    pass


class FreeLLMRequestError(FreeLLMError):
    pass


class FreeLLMServerError(FreeLLMError):
    pass


class FreeLLMGatewayExhaustedError(FreeLLMError):
    pass
