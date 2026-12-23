CREATE SCHEMA IF NOT EXISTS analytics;


-- Extend fiscal calendar metadata.

ALTER TABLE standardized.fiscal_periods
    ADD COLUMN fiscal_year_start DATE NOT NULL,
    ADD COLUMN boundary_available_from DATE NOT NULL,
    ADD COLUMN annual_calendar_available_from DATE NOT NULL,
    ADD COLUMN calendar_status TEXT NOT NULL;


-- Extend historical financial version management.

ALTER TABLE standardized.quarterly_financials
    ADD COLUMN dataset_mode VARCHAR(20) NOT NULL,
    ADD COLUMN available_until DATE,
    ADD COLUMN mapping_status TEXT NOT NULL,
    ADD COLUMN evidence_level TEXT NOT NULL,
    ADD COLUMN contains_provisional_inputs BOOLEAN NOT NULL;


ALTER TABLE standardized.quarterly_financials
    DROP CONSTRAINT uq_financial_version;


ALTER TABLE standardized.quarterly_financials

    ADD CONSTRAINT uq_financial_version
        UNIQUE (
            period_id,
            concept_id,
            dataset_mode,
            methodology_version,
            version_number
        ),

    ADD CONSTRAINT uq_financial_id_mode
        UNIQUE (financial_id, dataset_mode),

    ADD CONSTRAINT chk_financial_dataset_mode
        CHECK (
            dataset_mode IN ('strict', 'provisional')
        ),

    ADD CONSTRAINT chk_financial_availability_interval
        CHECK (
            available_until IS NULL
            OR available_until >= available_from
        ),

    ADD CONSTRAINT chk_strict_financial_evidence
        CHECK (
            dataset_mode <> 'strict'
            OR contains_provisional_inputs = FALSE
        );


-- Metric reference definitions.

CREATE TABLE analytics.metric_definitions (

    metric_definition_id BIGINT
        GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    metric_code VARCHAR(100) NOT NULL,

    category VARCHAR(50) NOT NULL,

    metric_unit VARCHAR(20) NOT NULL,

    required_inputs JSONB NOT NULL,

    methodology_note TEXT,

    methodology_version VARCHAR(30) NOT NULL,

    enabled BOOLEAN NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_metric_definition
        UNIQUE (metric_code, methodology_version),

    CONSTRAINT chk_metric_required_inputs
        CHECK (
            JSONB_TYPEOF(required_inputs) = 'array'
        ),

    CONSTRAINT chk_metric_measurement_unit
        CHECK (
            metric_unit IN ('ratio', 'USD', 'days')
        )

);


-- Point-in-time financial metric values.

CREATE TABLE analytics.financial_metric_versions (

    metric_value_id BIGINT
        GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    period_id BIGINT NOT NULL,

    metric_definition_id BIGINT NOT NULL,

    dataset_mode VARCHAR(20) NOT NULL,

    metric_value NUMERIC NOT NULL,

    version_number INTEGER NOT NULL,

    available_from DATE NOT NULL,

    available_until DATE,

    quality_status VARCHAR(20) NOT NULL,

    quality_reasons JSONB NOT NULL DEFAULT '[]'::JSONB,

    contains_provisional_inputs BOOLEAN NOT NULL,

    source_count INTEGER NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT fk_metric_period
        FOREIGN KEY (period_id)
        REFERENCES standardized.fiscal_periods(period_id)
        ON DELETE RESTRICT,

    CONSTRAINT fk_metric_definition
        FOREIGN KEY (metric_definition_id)
        REFERENCES analytics.metric_definitions(
            metric_definition_id
        )
        ON DELETE RESTRICT,

    CONSTRAINT uq_metric_version
        UNIQUE (
            period_id,
            metric_definition_id,
            dataset_mode,
            version_number
        ),

    CONSTRAINT uq_metric_value_mode
        UNIQUE (metric_value_id, dataset_mode),

    CONSTRAINT chk_metric_dataset_mode
        CHECK (
            dataset_mode IN ('strict', 'provisional')
        ),

    CONSTRAINT chk_metric_version_number
        CHECK (version_number >= 1),

    CONSTRAINT chk_metric_source_count
        CHECK (source_count >= 1),

    CONSTRAINT chk_metric_quality_status
        CHECK (
            quality_status IN ('clean', 'flagged')
        ),

    CONSTRAINT chk_metric_quality_reasons
        CHECK (
            JSONB_TYPEOF(quality_reasons) = 'array'
        ),

    CONSTRAINT chk_metric_availability_interval
        CHECK (
            available_until IS NULL
            OR available_until >= available_from
        ),

    CONSTRAINT chk_strict_metric_evidence
        CHECK (
            dataset_mode <> 'strict'
            OR contains_provisional_inputs = FALSE
        )

);


-- Normalized links from calculated ratios
-- to standardized financial input versions.

CREATE TABLE analytics.metric_lineage (

    metric_value_id BIGINT NOT NULL,

    financial_id BIGINT NOT NULL,

    dataset_mode VARCHAR(20) NOT NULL,

    input_name VARCHAR(150) NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_metric_lineage
        PRIMARY KEY (
            metric_value_id,
            input_name
        ),

    CONSTRAINT fk_metric_lineage_value
        FOREIGN KEY (
            metric_value_id,
            dataset_mode
        )
        REFERENCES analytics.financial_metric_versions(
            metric_value_id,
            dataset_mode
        )
        ON DELETE CASCADE,

    CONSTRAINT fk_metric_lineage_financial
        FOREIGN KEY (
            financial_id,
            dataset_mode
        )
        REFERENCES standardized.quarterly_financials(
            financial_id,
            dataset_mode
        )
        ON DELETE RESTRICT

);


-- Preserve missing metric observations and their reasons.

CREATE TABLE analytics.metric_readiness (

    period_id BIGINT NOT NULL,

    metric_definition_id BIGINT NOT NULL,

    dataset_mode VARCHAR(20) NOT NULL,

    status TEXT NOT NULL,

    historical_versions INTEGER NOT NULL,

    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_metric_readiness
        PRIMARY KEY (
            period_id,
            metric_definition_id,
            dataset_mode
        ),

    CONSTRAINT fk_readiness_period
        FOREIGN KEY (period_id)
        REFERENCES standardized.fiscal_periods(period_id)
        ON DELETE RESTRICT,

    CONSTRAINT fk_readiness_definition
        FOREIGN KEY (metric_definition_id)
        REFERENCES analytics.metric_definitions(
            metric_definition_id
        )
        ON DELETE RESTRICT,

    CONSTRAINT chk_readiness_dataset_mode
        CHECK (
            dataset_mode IN ('strict', 'provisional')
        ),

    CONSTRAINT chk_readiness_version_count
        CHECK (historical_versions >= 0)

);


-- Point-in-time query indexes.

CREATE INDEX idx_financial_point_in_time
    ON standardized.quarterly_financials (
        dataset_mode,
        period_id,
        concept_id,
        available_from,
        available_until
    );


CREATE INDEX idx_metric_point_in_time
    ON analytics.financial_metric_versions (
        dataset_mode,
        period_id,
        metric_definition_id,
        available_from,
        available_until
    );


CREATE INDEX idx_metric_lineage_financial
    ON analytics.metric_lineage (
        financial_id
    );


CREATE INDEX idx_metric_readiness_status
    ON analytics.metric_readiness (
        dataset_mode,
        status
    );