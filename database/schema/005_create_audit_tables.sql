
-- FINLENS
-- Migration: 005_create_audit_tables
-- Purpose: Track pipeline execution and processing history.

BEGIN;

CREATE TABLE IF NOT EXISTS audit.pipeline_runs (
    run_id BIGINT GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    pipeline_name VARCHAR(100) NOT NULL,
    pipeline_stage VARCHAR(50) NOT NULL,

    status VARCHAR(20) NOT NULL DEFAULT 'running',

    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,

    records_read BIGINT NOT NULL DEFAULT 0,
    records_inserted BIGINT NOT NULL DEFAULT 0,
    records_updated BIGINT NOT NULL DEFAULT 0,
    records_skipped BIGINT NOT NULL DEFAULT 0,
    records_rejected BIGINT NOT NULL DEFAULT 0,

    warning_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,

    methodology_version VARCHAR(30),

    configuration JSONB NOT NULL DEFAULT '{}'::JSONB,
    execution_details JSONB NOT NULL DEFAULT '{}'::JSONB,

    error_message TEXT,

    CONSTRAINT chk_pipeline_status
        CHECK (
            status IN (
                'running',
                'completed',
                'failed',
                'partial'
            )
        ),

    CONSTRAINT chk_pipeline_stage
        CHECK (
            pipeline_stage IN (
                'ingestion',
                'preprocessing',
                'standardization',
                'financial_metrics',
                'benchmarking',
                'risk_scoring',
                'stress_testing',
                'validation',
                'forecasting',
                'reporting'
            )
        ),

    CONSTRAINT chk_pipeline_counts
        CHECK (
            records_read >= 0
            AND records_inserted >= 0
            AND records_updated >= 0
            AND records_skipped >= 0
            AND records_rejected >= 0
            AND warning_count >= 0
            AND error_count >= 0
        ),

    CONSTRAINT chk_pipeline_dates
        CHECK (
            completed_at IS NULL
            OR completed_at >= started_at
        ),

    CONSTRAINT chk_pipeline_completion
        CHECK (
            (status = 'running' AND completed_at IS NULL)
            OR
            (status <> 'running' AND completed_at IS NOT NULL)
        ),

    CONSTRAINT chk_pipeline_configuration
        CHECK (
            jsonb_typeof(configuration) = 'object'
        ),

    CONSTRAINT chk_pipeline_details
        CHECK (
            jsonb_typeof(execution_details) = 'object'
        )
);


-- Pipeline monitoring indexes

CREATE INDEX IF NOT EXISTS idx_pipeline_name_started
    ON audit.pipeline_runs(
        pipeline_name,
        started_at DESC
    );

CREATE INDEX IF NOT EXISTS idx_pipeline_stage
    ON audit.pipeline_runs(pipeline_stage);

CREATE INDEX IF NOT EXISTS idx_pipeline_status
    ON audit.pipeline_runs(status);

COMMIT;
