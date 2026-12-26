import asyncio
import random

import pytest

from freellm.errors import (
    FreeLLMAuthenticationError,
    FreeLLMRateLimitError,
    FreeLLMRequestError,
    FreeLLMServerError,
    FreeLLMUnavailableError,
)
from freellm.recovery import (
    FailureCategory,
    RetryPolicy,
    RetryPolicySettings,
    classify_failure,
)


def test_classify_failures_temporary_and_permanent():
    rate_limit = classify_failure(
        FreeLLMRateLimitError(
            message="rate limited",
            status_code=429,
            error_type="rate_limit_error",
            retry_after_seconds=7.0,
        )
    )
    assert rate_limit.retryable
    assert rate_limit.category is FailureCategory.TEMPORARY
    assert rate_limit.retry_after_seconds == 7.0

    unavailable = classify_failure(
        FreeLLMUnavailableError(message="degraded", status_code=503)
    )
    assert unavailable.retryable
    assert unavailable.category is FailureCategory.TEMPORARY

    server = classify_failure(FreeLLMServerError(message="boom", status_code=500))
    assert server.retryable

    timeout = classify_failure(asyncio.TimeoutError())
    assert timeout.retryable
    assert timeout.category is FailureCategory.TEMPORARY

    permanent_cases = [
        FreeLLMAuthenticationError(message="bad key", status_code=401),
        FreeLLMRequestError(message="bad", status_code=400),
        FreeLLMRequestError(message="conflict", status_code=409),
        FreeLLMRequestError(message="closed", status_code=413),
        FreeLLMRequestError(message="missing", status_code=404),
        ValueError("unexpected"),
    ]
    for exc in permanent_cases:
        info = classify_failure(exc)
        assert not info.retryable, exc
        assert info.category is FailureCategory.PERMANENT


def test_backoff_is_exponential_capped_and_has_jitter():
    policy = RetryPolicy(
        max_attempts=6,
        initial_delay_seconds=1.0,
        multiplier=2.0,
        max_delay_seconds=5.0,
        jitter_ratio=0.0,
    )
    assert policy.backoff_seconds(1) == 1.0
    assert policy.backoff_seconds(2) == 2.0
    assert policy.backoff_seconds(3) == 4.0
    assert policy.backoff_seconds(4) == 5.0
    assert policy.backoff_seconds(5) == 5.0

    jittered_policy = RetryPolicy(
        max_attempts=3,
        initial_delay_seconds=2.0,
        multiplier=2.0,
        max_delay_seconds=10.0,
        jitter_ratio=0.5,
    )
    values = {
        round(jittered_policy.backoff_seconds(1, rng=random.Random(seed)), 6)
        for seed in range(20)
    }
    assert len(values) > 1
    assert all(1.0 <= value <= 3.0 for value in values)


def test_policy_respects_retry_after_and_limits_attempts_and_total_time():
    policy = RetryPolicy(
        max_attempts=3,
        initial_delay_seconds=0.1,
        multiplier=2.0,
        max_delay_seconds=1.0,
        jitter_ratio=0.0,
        max_total_seconds=5.0,
        max_retry_after_seconds=10.0,
    )
    failure = classify_failure(
        FreeLLMRateLimitError(message="rl", status_code=429, retry_after_seconds=3.0)
    )
    decision = policy.decide(1, elapsed_seconds=0.0, failure=failure)
    assert decision.should_retry
    assert not decision.exhausted
    assert decision.delay_seconds == 3.0

    exhausted_attempts = policy.decide(3, elapsed_seconds=0.0, failure=failure)
    assert not exhausted_attempts.should_retry
    assert exhausted_attempts.exhausted
    assert exhausted_attempts.reason == "max_attempts_exhausted"

    excess_eta = classify_failure(
        FreeLLMRateLimitError(message="rl", status_code=429, retry_after_seconds=11.0)
    )
    decision_eta = policy.decide(1, elapsed_seconds=0.0, failure=excess_eta)
    assert not decision_eta.should_retry
    assert decision_eta.reason == "retry_after_exceeded"

    tiny_budget = policy.model_copy(update={"max_total_seconds": 0.5})
    decision_budget = tiny_budget.decide(1, elapsed_seconds=0.0, failure=failure)
    assert not decision_budget.should_retry
    assert decision_budget.reason == "max_total_time_exceeded"


def test_policy_never_retries_permanent_failures():
    policy = RetryPolicy(max_attempts=10, jitter_ratio=0.0)
    failure = classify_failure(FreeLLMRequestError(message="bad", status_code=400))
    decision = policy.decide(1, elapsed_seconds=0.0, failure=failure)
    assert not decision.should_retry
    assert not decision.exhausted
    assert decision.reason == "non_retryable_error"


def test_retry_policy_settings_load_from_environment():
    configured = RetryPolicySettings(
        AI_RECOVERY_MAX_ATTEMPTS=5,
        AI_RECOVERY_INITIAL_DELAY_SECONDS=0.25,
        AI_RECOVERY_MULTIPLIER=3.0,
        AI_RECOVERY_MAX_DELAY_SECONDS=7.0,
        AI_RECOVERY_JITTER_RATIO=0.1,
        AI_RECOVERY_MAX_TOTAL_SECONDS=42.0,
        AI_RECOVERY_MAX_RETRY_AFTER_SECONDS=12.0,
        AI_RECOVERY_RESPECT_RETRY_AFTER=False,
    )
    policy = RetryPolicy.from_settings(configured)
    assert policy.max_attempts == 5
    assert policy.initial_delay_seconds == 0.25
    assert policy.multiplier == 3.0
    assert policy.max_delay_seconds == 7.0
    assert policy.jitter_ratio == 0.1
    assert policy.max_total_seconds == 42.0
    assert policy.max_retry_after_seconds == 12.0
    assert policy.respect_retry_after is False


def test_classification_uses_retry_at_ms_and_custom_http_statuses():
    retry_at_ms = int(__import__("time").time() * 1000) + 2500
    info = classify_failure(
        FreeLLMRateLimitError(
            message="rate limited",
            status_code=429,
            retry_at_ms=retry_at_ms,
        )
    )
    assert info.retryable
    assert info.retry_at_ms == retry_at_ms
    assert info.retry_after_seconds is not None
    assert 0 <= info.retry_after_seconds <= 2.6

    class CustomTransient(Exception):
        status_code = 408

    class CustomPermanent(Exception):
        status_code = 422

    assert classify_failure(CustomTransient("timeout")).retryable
    assert not classify_failure(CustomPermanent("invalid")).retryable
    assert classify_failure(
        FreeLLMRequestError(message="timeout", status_code=408)
    ).retryable


def test_policy_can_ignore_retry_after_and_uses_larger_delay():
    failure = classify_failure(
        FreeLLMRateLimitError(message="rl", status_code=429, retry_after_seconds=2.0)
    )
    ignoring = RetryPolicy(
        max_attempts=3,
        initial_delay_seconds=0.5,
        multiplier=2.0,
        jitter_ratio=0.0,
        respect_retry_after=False,
    )
    decision = ignoring.decide(1, elapsed_seconds=0.0, failure=failure)
    assert decision.should_retry
    assert decision.delay_seconds == 0.5

    honoring = RetryPolicy(
        max_attempts=3,
        initial_delay_seconds=5.0,
        multiplier=2.0,
        jitter_ratio=0.0,
        max_delay_seconds=10.0,
        max_retry_after_seconds=10.0,
    )
    delayed = honoring.decide(1, elapsed_seconds=0.0, failure=failure)
    assert delayed.should_retry
    assert delayed.delay_seconds == 5.0
