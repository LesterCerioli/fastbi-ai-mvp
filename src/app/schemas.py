from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

from freellm.models import ChatCompletionResponse
from freellm.operations import AIOperation, OperationState
from freellm.recovery import AttemptRecord


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadyResponse(BaseModel):
    status: Literal["ready"] = "ready"


class ReadyUnavailableResponse(BaseModel):
    status: Literal["not_configured", "degraded"]
    reason: str | None = None
    type: str | None = None
    code: str | None = None


class ModelInfo(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    object: str | None = None
    created: int | None = None
    owned_by: str | None = None
    name: str | None = None
    context_window: int | None = None
    context_length: int | None = None
    available: bool | None = None
    unavailable_reason: str | None = None
    supported_parameters: list[str] | None = None


class ModelsListResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    object: str
    data: list[ModelInfo]


class OperationListResponse(BaseModel):
    operations: list[AIOperation]
    count: int


class OperationAttemptListResponse(BaseModel):
    operation_id: str
    attempts: list[AttemptRecord]
    count: int


class FreeLLMErrorDetail(BaseModel):
    message: str
    type: str
    code: str | None = None
    execution_id: str | None = None
    retry_after_seconds: float | None = None
    retry_at_ms: int | None = None
    request_id: str | None = None


class FreeLLMErrorResponse(BaseModel):
    error: FreeLLMErrorDetail


class OperationNotFoundErrorDetail(BaseModel):
    message: str
    type: Literal["operation_not_found"] = "operation_not_found"
    operation_id: str | None = None


class OperationNotFoundErrorResponse(BaseModel):
    error: OperationNotFoundErrorDetail


class OperationAlreadyExistsErrorDetail(BaseModel):
    message: str
    type: Literal["operation_already_exists"] = "operation_already_exists"
    operation_id: str | None = None


class OperationAlreadyExistsErrorResponse(BaseModel):
    error: OperationAlreadyExistsErrorDetail


class InvalidOperationTransitionErrorDetail(BaseModel):
    message: str
    type: Literal["invalid_operation_transition"] = "invalid_operation_transition"
    operation_id: str
    from_state: OperationState
    to_state: OperationState
    allowed_states: list[OperationState]


class InvalidOperationTransitionErrorResponse(BaseModel):
    error: InvalidOperationTransitionErrorDetail


class OperationValidationErrorDetail(BaseModel):
    message: str
    type: Literal["operation_result_validation_failed"] = "operation_result_validation_failed"
    operation_id: str | None = None
    reason: str | None = None


class OperationValidationErrorResponse(BaseModel):
    error: OperationValidationErrorDetail


class OperationConcurrencyLimitErrorDetail(BaseModel):
    message: str
    type: Literal["operation_concurrency_limit_exceeded"] = "operation_concurrency_limit_exceeded"
    limit: int
    active: int


class OperationConcurrencyLimitErrorResponse(BaseModel):
    error: OperationConcurrencyLimitErrorDetail


class HTTPErrorResponse(BaseModel):
    detail: str


class RequestValidationErrorItem(BaseModel):
    loc: list[str | int]
    msg: str
    type: str


class RequestValidationErrorResponse(BaseModel):
    detail: list[RequestValidationErrorItem]


class OperationalProfileSource(BaseModel):
    container_id: str
    commit: str
    base_url: str
    analyzed_at: str
    probed_at: str


class OperationalProfileAdminApi(BaseModel):
    path: str
    auth: str


class OperationalProfileAuthentication(BaseModel):
    inference_endpoint: str
    scheme: str
    header: str
    alternatives: list[str]
    admin_api: OperationalProfileAdminApi


class OperationalProfileStreamTruncationRetry(BaseModel):
    enabled: bool
    streak_limit: int
    bench_ms: int


class OperationalProfileFallback(BaseModel):
    enabled: bool
    mechanism: str
    max_retries: int
    time_budget_ms_default: int
    time_budget_setting: str
    time_budget_disable_value: int
    first_attempt_always_runs: bool
    first_retry_always_runs_even_if_budget_exceeded: bool
    skips_per_request: list[str]
    routing: str
    stream_truncation_retry: OperationalProfileStreamTruncationRetry
    reasoning_hold_max_ms: int
    circuit_breaker: str
    response_cache: str
    idempotency: str


class OperationalProfileFailureIdentification(BaseModel):
    retryable: list[str]
    non_retryable_or_special: list[str]
    classification_signals: list[str]


class OperationalProfileHttpSuccess(BaseModel):
    status: int
    body_fields: list[str]
    streaming: str


class OperationalProfileErrorEnvelopeError(BaseModel):
    message: str
    type: str
    code: str | None = None
    retryAtMs: str | int | None = None


class OperationalProfileErrorEnvelope(BaseModel):
    error: OperationalProfileErrorEnvelopeError
    execution_id: str | None = None


class OperationalProfileErrorCase(BaseModel):
    status: int
    type: str | None = None
    codes: list[str] | None = None
    when: str
    headers: list[str] | None = None
    body_extra: list[str] | None = None


class OperationalProfileHttpErrors(BaseModel):
    envelope: OperationalProfileErrorEnvelope
    cases: list[OperationalProfileErrorCase]


class OperationalProfileHttpBehavior(BaseModel):
    success: OperationalProfileHttpSuccess
    errors: OperationalProfileHttpErrors
    headers: list[str]


class OperationalProfileRateLimit429(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    retry_after_honored: bool
    retry_after_header_set_on_exhaustion: bool
    retry_at_ms_in_body_when_known: bool
    retry_at_ms_body_path: str
    codes_429: list[str] = Field(alias="429_codes")
    daily_quota_exhausted: str
    quota_signal_only_real_429_feeds_exhaustion_heuristic: bool


class OperationalProfileTemporaryUnavailability(BaseModel):
    communicated_as: list[str]
    internal_state: list[str]
    client_does_not_need_provider_details: bool


class OperationalProfileAutomaticRetries(BaseModel):
    gateway_retries_before_failing: bool
    details: str


class OperationalProfileLimitsAndRecovery(BaseModel):
    max_retries: int
    time_budget_ms_default: int
    model_failure_window_ms: int
    model_failure_threshold: int
    model_failure_cooldown_ms: int
    truncation_bench_ms: int
    empty_completion_streak_limit: int
    gateway_rate_limit_observed: str
    cooldown_sources: list[str]
    learns: list[str]


class OperationalProfileResponse(BaseModel):
    source: OperationalProfileSource
    authentication: OperationalProfileAuthentication
    fallback: OperationalProfileFallback
    failure_identification: OperationalProfileFailureIdentification
    http_behavior: OperationalProfileHttpBehavior
    rate_limit_429_retry_after: OperationalProfileRateLimit429
    temporary_unavailability: OperationalProfileTemporaryUnavailability
    automatic_retries: OperationalProfileAutomaticRetries
    limits_and_recovery: OperationalProfileLimitsAndRecovery
    python_integration_guidelines: list[str]


class NarrativeResponse(BaseModel):
    id: uuid.UUID
    organization_name: str
    period_label: str | None = None
    purpose: str
    status: str
    overall_assessment: str | None = None
    analysis_text: str | None = None
    sections: list[dict[str, Any]] = Field(default_factory=list)
    financial_data: dict[str, Any] = Field(default_factory=dict)
    prompt_context: dict[str, Any] = Field(default_factory=dict)
    raw_response: Any | None = None
    model_name: str | None = None
    source: str
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class NarrativeListResponse(BaseModel):
    narratives: list[NarrativeResponse]
    count: int


__all__ = [
    "ChatCompletionResponse",
    "FreeLLMErrorResponse",
    "HealthResponse",
    "HTTPErrorResponse",
    "InvalidOperationTransitionErrorResponse",
    "ModelsListResponse",
    "NarrativeListResponse",
    "NarrativeResponse",
    "OperationAlreadyExistsErrorResponse",
    "OperationAttemptListResponse",
    "OperationConcurrencyLimitErrorResponse",
    "OperationListResponse",
    "OperationNotFoundErrorResponse",
    "OperationValidationErrorResponse",
    "OperationalProfileResponse",
    "ReadyResponse",
    "ReadyUnavailableResponse",
    "RequestValidationErrorResponse",
]
