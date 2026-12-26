CREATE TABLE IF NOT EXISTS fastbi_ai.ai_operation_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    operation_id uuid NOT NULL UNIQUE REFERENCES fastbi_ai.ai_operations (id) ON DELETE CASCADE,
    kind varchar(64) NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    lease_owner varchar(128),
    lease_expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ai_operation_requests_kind_check CHECK (length(kind) > 0)
);

CREATE INDEX IF NOT EXISTS idx_ai_operation_requests_due
    ON fastbi_ai.ai_operation_requests (next_attempt_at, created_at)
    WHERE lease_expires_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_ai_operation_requests_lease
    ON fastbi_ai.ai_operation_requests (lease_expires_at)
    WHERE lease_expires_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ai_operation_requests_operation_id
    ON fastbi_ai.ai_operation_requests (operation_id);
