from __future__ import annotations

import asyncio
import random
import time
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

import httpx
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .errors import (
    FreeLLMAuthenticationError,
    FreeLLMError,
    FreeLLMRateLimitError,
    FreeLLMRequestError,
    FreeLLMServerError,
    FreeLLMUnavailableError,
)

_RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})


class FailureCategory(str, Enum):
    TEMPORARY = "TEMPORARY"
    PERMANENT = "PERMANENT"


class AttemptOutcome(str, Enum):
    SUCCEEDED = "SUCCEEDED"
    FAILED_TRANSIENT = "FAILED_TRANSIENT"
    FAILED_PERMANENT = "FAILED_PERMANENT"
    EXHAUSTED = "EXHAUSTED"
    CANCELLED = "CANCELLED"


class RetryPolicySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    max_attempts: int = Field(default=3, alias="AI_RECOVERY_MAX_ATTEMPTS", ge=1)
    initial_delay_seconds: float = Field(
        default=0.5, alias="AI_RECOVERY_INITIAL_DELAY_SECONDS", ge=0
    )
    multiplier: float = Field(default=2.0, alias="AI_RECOVERY_MULTIPLIER", ge=1)
    max_delay_seconds: float = Field(default=30.0, alias="AI_RECOVERY_MAX_DELAY_SECONDS", gt=0)
    jitter_ratio: float = Field(
        default=0.25, alias="AI_RECOVERY_JITTER_RATIO", ge=0, le=1
    )
    max_total_seconds: float = Field(default=120.0, alias="AI_RECOVERY_MAX_TOTAL_SECONDS", gt=0)
    max_retry_after_seconds: float = Field(
        default=30.0, alias="AI_RECOVERY_MAX_RETRY_AFTER_SECONDS", gt=0
    )
    respect_retry_after: bool = Field(default=True, alias="AI_RECOVERY_RESPECT_RETRY_AFTER")
    worker_poll_interval_seconds: float = Field(
        default=1.0, alias="AI_RECOVERY_WORKER_POLL_INTERVAL_SECONDS", gt=0
    )
    worker_lease_seconds: float = Field(
        default=30.0, alias="AI_RECOVERY_WORKER_LEASE_SECONDS", gt=0
    )
    worker_max_concurrent: int = Field(
        default=10, alias="AI_RECOVERY_WORKER_MAX_CONCURRENT", ge=1
    )
    request_wait_timeout_seconds: float = Field(
        default=180.0, alias="AI_RECOVERY_REQUEST_WAIT_TIMEOUT_SECONDS", gt=0
    )


class RetryPolicy(BaseModel):
    max_attempts: int = Field(default=3, ge=1)
    initial_delay_seconds: float = Field(default=0.5, ge=0)
    multiplier: float = Field(default=2.0, ge=1)
    max_delay_seconds: float = Field(default=30.0, gt=0)
    jitter_ratio: float = Field(default=0.25, ge=0, le=1)
    max_total_seconds: float = Field(default=120.0, gt=0)
    max_retry_after_seconds: float = Field(default=30.0, gt=0)
    respect_retry_after: bool = True

    @classmethod
    def from_settings(cls, settings: RetryPolicySettings) -> RetryPolicy:
        return cls(
            max_attempts=settings.max_attempts,
            initial_delay_seconds=settings.initial_delay_seconds,
            multiplier=settings.multiplier,
            max_delay_seconds=settings.max_delay_seconds,
            jitter_ratio=settings.jitter_ratio,
            max_total_seconds=settings.max_total_seconds,
            max_retry_after_seconds=settings.max_retry_after_seconds,
            respect_retry_after=settings.respect_retry_after,
        )

    def backoff_seconds(
        self,
        failed_attempt: int,
        *,
        rng: random.Random | None = None,
    ) -> float:
        exponent = max(0, failed_attempt - 1)
        base = min(self.max_delay_seconds, self.initial_delay_seconds * (self.multiplier**exponent))
        if base <= 0:
            return 0.0
        generator = rng or random
        factor = generator.uniform(1.0 - self.jitter_ratio, 1.0 + self.jitter_ratio)
        return min(self.max_delay_seconds, max(0.0, base * factor))

    def decide(
        self,
        attempt_number: int,
        *,
        elapsed_seconds: float,
        failure: FailureInfo,
        rng: random.Random | None = None,
    ) -> RetryDecision:
        if not failure.retryable:
            return RetryDecision(
                should_retry=False,
                exhausted=False,
                reason="non_retryable_error",
                category=FailureCategory.PERMANENT,
            )
        if attempt_number >= self.max_attempts:
            return RetryDecision(
                should_retry=False,
                exhausted=True,
                reason="max_attempts_exhausted",
                category=FailureCategory.TEMPORARY,
            )

        retry_after = failure.retry_after_seconds if self.respect_retry_after else None
        if retry_after is not None:
            retry_after = max(0.0, retry_after)
            if retry_after > self.max_retry_after_seconds:
                return RetryDecision(
                    should_retry=False,
                    exhausted=True,
                    reason="retry_after_exceeded",
                    category=FailureCategory.TEMPORARY,
                    delay_seconds=retry_after,
                )

        backoff = self.backoff_seconds(attempt_number, rng=rng)
        delay = max(backoff, retry_after) if retry_after is not None else backoff
        if elapsed_seconds + delay > self.max_total_seconds:
            return RetryDecision(
                should_retry=False,
                exhausted=True,
                reason="max_total_time_exceeded",
                category=FailureCategory.TEMPORARY,
                delay_seconds=delay,
            )
        return RetryDecision(
            should_retry=True,
            exhausted=False,
            reason="transient_failure",
            category=FailureCategory.TEMPORARY,
            delay_seconds=delay,
        )


class FailureInfo(BaseModel):
    category: FailureCategory
    retryable: bool
    message: str
    error_type: str | None = None
    code: str | None = None
    status_code: int | None = None
    execution_id: str | None = None
    retry_after_seconds: float | None = None
    retry_at_ms: int | None = None

    def to_error_payload(self) -> dict[str, Any]:
        return {
            "type": self.error_type or ("internal_error" if not self.retryable else "transient_error"),
            "code": self.code,
            "message": self.message,
            "status_code": self.status_code,
            "execution_id": self.execution_id,
            "retry_after_seconds": self.retry_after_seconds,
            "retry_at_ms": self.retry_at_ms,
        }


class RetryDecision(BaseModel):
    should_retry: bool
    exhausted: bool
    reason: str
    category: FailureCategory
    delay_seconds: float | None = None


class AttemptRecord(BaseModel):
    attempt_number: int = Field(ge=1)
    outcome: AttemptOutcome
    retryable: bool
    started_at: datetime
    finished_at: datetime
    duration_ms: float = Field(ge=0)
    status_code: int | None = None
    error_type: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    execution_id: str | None = None
    retry_after_seconds: float | None = None
    delay_seconds: float | None = Field(default=None, ge=0)
    next_retry_at: datetime | None = None
    detail: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


def _seconds_from_retry_at(retry_at_ms: int | None) -> float | None:
    if retry_at_ms is None:
        return None
    return max(0.0, (retry_at_ms - int(time.time() * 1000)) / 1000.0)


def classify_failure(exc: BaseException) -> FailureInfo:
    if isinstance(exc, FreeLLMError):
        status = exc.status_code
        retry_after = exc.retry_after_seconds
        if retry_after is None:
            retry_after = _seconds_from_retry_at(exc.retry_at_ms)
        else:
            retry_after = max(0.0, retry_after)
        retryable = _classify_freellm_error(exc)
        return FailureInfo(
            category=FailureCategory.TEMPORARY if retryable else FailureCategory.PERMANENT,
            retryable=retryable,
            message=exc.message,
            error_type=exc.error_type,
            code=exc.code,
            status_code=status,
            execution_id=exc.execution_id,
            retry_after_seconds=retry_after,
            retry_at_ms=exc.retry_at_ms,
        )

    if isinstance(
        exc,
        (
            asyncio.TimeoutError,
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx.TransportError,
        ),
    ):
        return FailureInfo(
            category=FailureCategory.TEMPORARY,
            retryable=True,
            message=str(exc) or exc.__class__.__name__,
            error_type=exc.__class__.__name__,
        )

    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        retryable = status in _RETRYABLE_STATUS_CODES
        if retryable:
            retry_after = getattr(exc, "retry_after_seconds", None)
            return FailureInfo(
                category=FailureCategory.TEMPORARY,
                retryable=True,
                message=str(exc),
                error_type=str(getattr(exc, "error_type", None) or exc.__class__.__name__),
                code=getattr(exc, "code", None),
                status_code=status,
                execution_id=getattr(exc, "execution_id", None),
                retry_after_seconds=retry_after
                if isinstance(retry_after, (int, float))
                else None,
                retry_at_ms=getattr(exc, "retry_at_ms", None),
            )
        return FailureInfo(
            category=FailureCategory.PERMANENT,
            retryable=False,
            message=str(exc),
            error_type=str(getattr(exc, "error_type", None) or exc.__class__.__name__),
            code=getattr(exc, "code", None),
            status_code=status,
            execution_id=getattr(exc, "execution_id", None),
        )

    return FailureInfo(
        category=FailureCategory.PERMANENT,
        retryable=False,
        message=str(exc) or exc.__class__.__name__,
        error_type=exc.__class__.__name__,
    )


def _classify_freellm_error(exc: FreeLLMError) -> bool:
    if isinstance(exc, FreeLLMAuthenticationError):
        return False
    if isinstance(exc, FreeLLMRateLimitError):
        return True
    if isinstance(exc, FreeLLMUnavailableError):
        return True
    if isinstance(exc, FreeLLMServerError):
        status = exc.status_code
        return status is None or status in _RETRYABLE_STATUS_CODES or status >= 500
    if isinstance(exc, FreeLLMRequestError):
        return exc.status_code in _RETRYABLE_STATUS_CODES
    status = exc.status_code
    return status is None or status in _RETRYABLE_STATUS_CODES
from .gateway_fallback import classify_gateway_failure, GatewayFailureLevel


def classify_gateway_failure_level(exc: BaseException) -> GatewayFailureLevel:
    from .gateway_fallback import classify_gateway_failure as _classify

    return _classify(exc)


def retry_at_utc(now: datetime, delay_seconds: float) -> datetime:
    value = now + timedelta(seconds=max(0.0, delay_seconds))
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
