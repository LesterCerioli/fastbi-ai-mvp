CREATE TABLE IF NOT EXISTS fastbi_ai.ai_operation_attempts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    operation_id uuid NOT NULL REFERENCES fastbi_ai.ai_operations (id) ON DELETE CASCADE,
    attempt_number integer NOT NULL,
    outcome varchar(32) NOT NULL,
    retryable boolean NOT NULL,
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    duration_ms double precision NOT NULL DEFAULT 0,
    status_code integer,
    error_type varchar(128),
    error_code varchar(128),
    error_message text,
    execution_id varchar(128),
    retry_after_seconds double precision,
    delay_seconds double precision,
    next_retry_at timestamptz,
    detail text,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT ai_operation_attempts_number_check CHECK (attempt_number >= 1),
    CONSTRAINT ai_operation_attempts_outcome_check CHECK (
        outcome IN (
            'SUCCEEDED',
            'FAILED_TRANSIENT',
            'FAILED_PERMANENT',
            'EXHAUSTED',
            'CANCELLED'
        )
    ),
    CONSTRAINT ai_operation_attempts_duration_check CHECK (duration_ms >= 0),
    CONSTRAINT ai_operation_attempts_retry_after_check CHECK (
        retry_after_seconds IS NULL OR retry_after_seconds >= 0
    ),
    CONSTRAINT ai_operation_attempts_delay_check CHECK (
        delay_seconds IS NULL OR delay_seconds >= 0
    ),
    CONSTRAINT ai_operation_attempts_operation_number_unique
        UNIQUE (operation_id, attempt_number)
);

CREATE INDEX IF NOT EXISTS idx_ai_operation_attempts_operation_id
    ON fastbi_ai.ai_operation_attempts (operation_id, attempt_number);

CREATE INDEX IF NOT EXISTS idx_ai_operation_attempts_outcome
    ON fastbi_ai.ai_operation_attempts (outcome, started_at DESC);

CREATE INDEX IF NOT EXISTS idx_ai_operation_attempts_next_retry_at
    ON fastbi_ai.ai_operation_attempts (next_retry_at)
    WHERE next_retry_at IS NOT NULL;
