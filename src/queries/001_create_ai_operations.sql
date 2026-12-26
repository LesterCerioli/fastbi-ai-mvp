CREATE SCHEMA IF NOT EXISTS fastbi_ai;

CREATE TABLE IF NOT EXISTS fastbi_ai.ai_operations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id varchar(128),
    state varchar(32) NOT NULL DEFAULT 'QUEUED',
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    result jsonb,
    error jsonb,
    attempts integer NOT NULL DEFAULT 0,
    revision integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    completed_at timestamptz,
    CONSTRAINT ai_operations_state_check CHECK (
        state IN (
            'QUEUED',
            'RECEIVED',
            'PROCESSING',
            'RETRYING',
            'COMPLETED',
            'FAILED',
            'CANCELLED'
        )
    ),
    CONSTRAINT ai_operations_attempts_check CHECK (attempts >= 0),
    CONSTRAINT ai_operations_revision_check CHECK (revision >= 1),
    CONSTRAINT ai_operations_terminal_timestamp_check CHECK (
        (
            state IN ('COMPLETED', 'FAILED', 'CANCELLED')
            AND completed_at IS NOT NULL
        )
        OR (
            state NOT IN ('COMPLETED', 'FAILED', 'CANCELLED')
            AND completed_at IS NULL
        )
    )
);

CREATE INDEX IF NOT EXISTS idx_ai_operations_state
    ON fastbi_ai.ai_operations (state);

CREATE INDEX IF NOT EXISTS idx_ai_operations_created_at
    ON fastbi_ai.ai_operations (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ai_operations_request_id
    ON fastbi_ai.ai_operations (request_id)
    WHERE request_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ai_operations_active
    ON fastbi_ai.ai_operations (state, created_at)
    WHERE state NOT IN ('COMPLETED', 'FAILED', 'CANCELLED');
