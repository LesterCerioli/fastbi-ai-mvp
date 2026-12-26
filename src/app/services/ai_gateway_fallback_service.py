from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from freellm.errors import FreeLLMError, FreeLLMGatewayExhaustedError
from freellm.gateway_fallback import (
    GatewayFailureLevel,
    classify_gateway_failure,
    gateway_failure_metadata,
    should_retry_gateway_failure,
)
from freellm.recovery import AttemptOutcome

from .ai_operation_recovery_service import AIOperationRecoveryService

T = TypeVar("T")


class AIGatewayFallbackRecoveryService(AIOperationRecoveryService):
    def classify_gateway_failure(self, exc: BaseException) -> GatewayFailureLevel:
        return classify_gateway_failure(exc)

    def should_retry_gateway_failure(self, exc: BaseException) -> bool:
        if isinstance(exc, FreeLLMError):
            return should_retry_gateway_failure(exc)
        return True

    def gateway_failure_metadata(self, exc: BaseException) -> dict[str, Any]:
        if isinstance(exc, FreeLLMError):
            return gateway_failure_metadata(exc)
        return {
            "gateway_failure_level": GatewayFailureLevel.MODEL_LEVEL.value,
            "gateway_exhausted": False,
        }

    async def execute(
        self,
        operation_id: str,
        action: Callable[[], Awaitable[T]],
        *,
        validator: Any = None,
        serialize: Callable[[Any], Any] | None = None,
        detail: str | None = None,
    ) -> Any:
        async def wrapped_action() -> T:
            try:
                return await action()
            except FreeLLMError as exc:
                if not should_retry_gateway_failure(exc):
                    raise FreeLLMGatewayExhaustedError(
                        message=exc.message,
                        status_code=exc.status_code,
                        error_type=exc.error_type,
                        code=exc.code,
                        execution_id=exc.execution_id,
                        retry_after_seconds=exc.retry_after_seconds,
                        retry_at_ms=exc.retry_at_ms,
                        body=exc.body,
                    ) from exc
                raise

        return await super().execute(
            operation_id,
            wrapped_action,
            validator=validator,
            serialize=serialize,
            detail=detail,
        )
