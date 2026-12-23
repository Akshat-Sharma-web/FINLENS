
-- FINLENS
-- Migration: 006_normalize_financial_lineage
-- Purpose: Enforce relational source lineage.

BEGIN;


-- Ensure that no existing lineage data is lost.

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM standardized.quarterly_financials
    ) THEN
        RAISE EXCEPTION
            'Migration requires an empty quarterly_financials table';
    END IF;
END;
$$;


-- 1. Create normalized source lineage table

CREATE TABLE standardized.financial_lineage (
    financial_id BIGINT NOT NULL,
    fact_id BIGINT NOT NULL,

    source_role VARCHAR(30) NOT NULL,

    contribution_multiplier NUMERIC,

    source_notes TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_financial_lineage
        PRIMARY KEY (financial_id, fact_id),

    CONSTRAINT fk_lineage_financial
        FOREIGN KEY (financial_id)
        REFERENCES standardized.quarterly_financials(financial_id)
        ON DELETE CASCADE,

    CONSTRAINT fk_lineage_fact
        FOREIGN KEY (fact_id)
        REFERENCES raw.raw_financial_facts(fact_id)
        ON DELETE RESTRICT,

    CONSTRAINT chk_lineage_source_role
        CHECK (
            source_role IN (
                'direct',
                'cumulative_current',
                'cumulative_prior',
                'annual_total',
                'quarter_component',
                'derived_input'
            )
        )
);


-- 2. Create reverse lineage lookup index

CREATE INDEX idx_lineage_fact
    ON standardized.financial_lineage(fact_id);


-- 3. Remove redundant array-based lineage

DROP INDEX standardized.idx_financials_source_facts;

ALTER TABLE standardized.quarterly_financials
    DROP CONSTRAINT chk_source_fact_ids;

ALTER TABLE standardized.quarterly_financials
    DROP COLUMN source_fact_ids;


-- 4. Ensure the primary source is included in lineage

ALTER TABLE standardized.quarterly_financials
    ADD CONSTRAINT fk_primary_source_lineage
    FOREIGN KEY (financial_id, primary_source_fact_id)
    REFERENCES standardized.financial_lineage(
        financial_id,
        fact_id
    )
    DEFERRABLE INITIALLY DEFERRED;

COMMIT;
