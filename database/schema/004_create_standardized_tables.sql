
-- FINLENS
-- Migration: 004_create_standardized_tables
-- Purpose: Store standardized fiscal periods and
-- versioned quarterly financial observations.

BEGIN;


-- 1. Company-specific fiscal reporting periods

CREATE TABLE IF NOT EXISTS standardized.fiscal_periods (
    period_id BIGINT GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    company_id BIGINT NOT NULL,

    fiscal_year INTEGER NOT NULL,
    fiscal_quarter SMALLINT NOT NULL,

    period_start DATE NOT NULL,
    period_end DATE NOT NULL,

    fiscal_year_end DATE,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT fk_period_company
        FOREIGN KEY (company_id)
        REFERENCES reference.companies(company_id)
        ON DELETE RESTRICT,

    CONSTRAINT uq_company_fiscal_period
        UNIQUE (
            company_id,
            fiscal_year,
            fiscal_quarter
        ),

    CONSTRAINT chk_fiscal_year
        CHECK (fiscal_year BETWEEN 1900 AND 2100),

    CONSTRAINT chk_fiscal_quarter
        CHECK (fiscal_quarter BETWEEN 1 AND 4),

    CONSTRAINT chk_period_dates
        CHECK (period_start <= period_end),

    CONSTRAINT chk_fiscal_year_end
        CHECK (
            fiscal_year_end IS NULL
            OR period_end <= fiscal_year_end
        )
);


-- 2. Standardized quarterly financial observations

CREATE TABLE IF NOT EXISTS standardized.quarterly_financials (
    financial_id BIGINT GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    period_id BIGINT NOT NULL,
    concept_id BIGINT NOT NULL,

    standardized_value NUMERIC NOT NULL,
    unit VARCHAR(100) NOT NULL,

    available_from DATE NOT NULL,

    version_number INTEGER NOT NULL DEFAULT 1,

    calculation_method VARCHAR(30) NOT NULL,

    primary_source_fact_id BIGINT NOT NULL,

    source_fact_ids BIGINT[] NOT NULL,

    transformation_details JSONB NOT NULL
        DEFAULT '{}'::JSONB,

    quality_status VARCHAR(20) NOT NULL
        DEFAULT 'unverified',

    methodology_version VARCHAR(30) NOT NULL
        DEFAULT '1.0',

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT fk_financial_period
        FOREIGN KEY (period_id)
        REFERENCES standardized.fiscal_periods(period_id)
        ON DELETE RESTRICT,

    CONSTRAINT fk_financial_concept
        FOREIGN KEY (concept_id)
        REFERENCES reference.financial_concepts(concept_id)
        ON DELETE RESTRICT,

    CONSTRAINT fk_financial_primary_source
        FOREIGN KEY (primary_source_fact_id)
        REFERENCES raw.raw_financial_facts(fact_id)
        ON DELETE RESTRICT,

    CONSTRAINT uq_financial_version
        UNIQUE (
            period_id,
            concept_id,
            methodology_version,
            version_number
        ),

    CONSTRAINT chk_financial_version
        CHECK (version_number >= 1),

    CONSTRAINT chk_calculation_method
        CHECK (
            calculation_method IN (
                'direct',
                'ytd_difference',
                'annual_difference',
                'derived'
            )
        ),

    CONSTRAINT chk_quality_status
        CHECK (
            quality_status IN (
                'unverified',
                'validated',
                'flagged'
            )
        ),

    CONSTRAINT chk_source_fact_ids
        CHECK (
            CARDINALITY(source_fact_ids) >= 1
            AND ARRAY_POSITION(
                source_fact_ids, NULL
            ) IS NULL
            AND primary_source_fact_id = ANY(source_fact_ids)
        ),

    CONSTRAINT chk_transformation_details
        CHECK (
            jsonb_typeof(transformation_details) = 'object'
        )
);


-- 3. Fiscal period lookup indexes

CREATE INDEX IF NOT EXISTS idx_fiscal_period_end
    ON standardized.fiscal_periods(period_end);


-- 4. Standardized financial lookup indexes

CREATE INDEX IF NOT EXISTS idx_financials_concept
    ON standardized.quarterly_financials(concept_id);

CREATE INDEX IF NOT EXISTS idx_financials_availability
    ON standardized.quarterly_financials(
        period_id,
        concept_id,
        available_from DESC
    );

CREATE INDEX IF NOT EXISTS idx_financials_primary_source
    ON standardized.quarterly_financials(
        primary_source_fact_id
    );

CREATE INDEX IF NOT EXISTS idx_financials_quality
    ON standardized.quarterly_financials(quality_status);

CREATE INDEX IF NOT EXISTS idx_financials_source_facts
    ON standardized.quarterly_financials
    USING GIN(source_fact_ids);

COMMIT;
