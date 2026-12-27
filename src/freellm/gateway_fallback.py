from __future__ import annotations

from enum import Enum
from typing import Any

from .errors import FreeLLMError, FreeLLMRateLimitError, FreeLLMServerError, FreeLLMUnavailableError


class GatewayFailureLevel(str, Enum):
    MODEL_LEVEL = "model_level"
    GATEWAY_LEVEL = "gateway_level"


_GATEWAY_EXHAUSTED_CODES = frozenset({"routing_exhausted"})
_GATEWAY_EXHAUSTED_TYPES = frozenset({"rate_limit_error"})


def is_gateway_exhausted(exc: FreeLLMError) -> bool:
    if isinstance(exc, FreeLLMRateLimitError):
        if exc.code in _GATEWAY_EXHAUSTED_CODES:
            return True
    if isinstance(exc, FreeLLMUnavailableError):
        if exc.code in ("upstream_unhealthy", "no_providers_configured", "provider_degraded"):
            return True
    if isinstance(exc, FreeLLMServerError):
        if exc.code in ("upstream_failed", "provider_authentication_failed"):
            return True
    return False


def classify_gateway_failure(exc: BaseException) -> GatewayFailureLevel:
    if not isinstance(exc, FreeLLMError):
        return GatewayFailureLevel.MODEL_LEVEL

    if is_gateway_exhausted(exc):
        return GatewayFailureLevel.GATEWAY_LEVEL

    if isinstance(exc, FreeLLMUnavailableError):
        return GatewayFailureLevel.GATEWAY_LEVEL

    if isinstance(exc, FreeLLMServerError):
        status = exc.status_code
        if status is not None and status >= 500:
            return GatewayFailureLevel.GATEWAY_LEVEL

    return GatewayFailureLevel.MODEL_LEVEL


def should_retry_gateway_failure(exc: FreeLLMError) -> bool:
    level = classify_gateway_failure(exc)
    if level is GatewayFailureLevel.GATEWAY_LEVEL:
        return False
    return True


def gateway_failure_metadata(exc: FreeLLMError) -> dict[str, Any]:
    return {
        "gateway_failure_level": classify_gateway_failure(exc).value,
        "gateway_exhausted": is_gateway_exhausted(exc),
        "status_code": exc.status_code,
        "error_type": exc.error_type,
        "error_code": exc.code,
        "execution_id": exc.execution_id,
    }
