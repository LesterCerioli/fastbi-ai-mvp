CREATE TABLE IF NOT EXISTS fastbi_ai.ai_operation_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    operation_id uuid NOT NULL REFERENCES fastbi_ai.ai_operations (id) ON DELETE CASCADE,
    from_state varchar(32),
    to_state varchar(32) NOT NULL,
    detail text,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ai_operation_events_from_state_check CHECK (
        from_state IS NULL
        OR from_state IN (
            'QUEUED',
            'RECEIVED',
            'PROCESSING',
            'RETRYING',
            'COMPLETED',
            'FAILED',
            'CANCELLED'
        )
    ),
    CONSTRAINT ai_operation_events_to_state_check CHECK (
        to_state IN (
            'QUEUED',
            'RECEIVED',
            'PROCESSING',
            'RETRYING',
            'COMPLETED',
            'FAILED',
            'CANCELLED'
        )
    )
);

CREATE INDEX IF NOT EXISTS idx_ai_operation_events_operation_id
    ON fastbi_ai.ai_operation_events (operation_id, occurred_at);
