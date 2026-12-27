CREATE SCHEMA IF NOT EXISTS fastbi_ai;

CREATE TABLE IF NOT EXISTS fastbi_ai.ai_finance_narratives (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_name varchar(255) NOT NULL,
    period_label varchar(128),
    purpose varchar(64) NOT NULL DEFAULT 'performance_position',
    status varchar(32) NOT NULL DEFAULT 'COMPLETED',
    overall_assessment text,
    analysis_text text,
    sections jsonb NOT NULL DEFAULT '[]'::jsonb,
    financial_data jsonb NOT NULL DEFAULT '{}'::jsonb,
    prompt_context jsonb NOT NULL DEFAULT '{}'::jsonb,
    raw_response jsonb,
    model_name varchar(128),
    source varchar(64) NOT NULL DEFAULT 'finance_pipeline',
    error_message text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ai_finance_narratives_status_check CHECK (
        status IN (
            'PENDING',
            'PROCESSING',
            'COMPLETED',
            'FAILED'
        )
    )
);

CREATE INDEX IF NOT EXISTS idx_ai_finance_narratives_organization_name
    ON fastbi_ai.ai_finance_narratives (organization_name, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ai_finance_narratives_created_at
    ON fastbi_ai.ai_finance_narratives (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ai_finance_narratives_status
    ON fastbi_ai.ai_finance_narratives (status, created_at DESC);
