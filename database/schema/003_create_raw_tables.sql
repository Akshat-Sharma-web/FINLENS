
-- FINLENS
-- Migration: 003_create_raw_tables
-- Purpose: Preserve SEC filing metadata and raw XBRL facts.

BEGIN;


-- 1. SEC filing metadata

CREATE TABLE IF NOT EXISTS raw.filings (
    filing_id BIGINT GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    company_id BIGINT NOT NULL,

    accession_number VARCHAR(30) NOT NULL,
    form_type VARCHAR(20) NOT NULL,
    filing_date DATE NOT NULL,

    report_date DATE,
    acceptance_datetime TIMESTAMPTZ,

    is_amendment BOOLEAN GENERATED ALWAYS AS (
        RIGHT(form_type, 2) = '/A'
    ) STORED,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT fk_filing_company
        FOREIGN KEY (company_id)
        REFERENCES reference.companies(company_id)
        ON DELETE RESTRICT,

    CONSTRAINT uq_company_accession
        UNIQUE (company_id, accession_number),

    CONSTRAINT chk_accession_number
        CHECK (
            accession_number ~
            '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'
        )
);


-- 2. Original financial observations

CREATE TABLE IF NOT EXISTS raw.raw_financial_facts (
    fact_id BIGINT GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    filing_id BIGINT NOT NULL,

    taxonomy VARCHAR(50) NOT NULL,
    xbrl_tag VARCHAR(255) NOT NULL,

    unit VARCHAR(100) NOT NULL,
    reported_value NUMERIC NOT NULL,

    period_start DATE,
    period_end DATE NOT NULL,

    reported_fiscal_year INTEGER,
    reported_fiscal_period VARCHAR(20),

    frame VARCHAR(50),

    source_record JSONB NOT NULL,
    source_record_hash VARCHAR(64) NOT NULL,
    source_file_hash VARCHAR(64) NOT NULL,

    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT fk_fact_filing
        FOREIGN KEY (filing_id)
        REFERENCES raw.filings(filing_id)
        ON DELETE RESTRICT,

    CONSTRAINT uq_raw_observation
        UNIQUE (
            filing_id,
            taxonomy,
            xbrl_tag,
            unit,
            source_record_hash,
            source_file_hash
        ),

    CONSTRAINT chk_source_record
        CHECK (jsonb_typeof(source_record) = 'object'),

    CONSTRAINT chk_record_hash
        CHECK (
            source_record_hash ~ '^[0-9a-f]{64}$'
        ),

    CONSTRAINT chk_file_hash
        CHECK (
            source_file_hash ~ '^[0-9a-f]{64}$'
        )
);


-- 3. Filing lookup indexes

CREATE INDEX IF NOT EXISTS idx_filings_company_date
    ON raw.filings(company_id, filing_date);

CREATE INDEX IF NOT EXISTS idx_filings_form_type
    ON raw.filings(form_type);


-- 4. Financial observation lookup indexes

CREATE INDEX IF NOT EXISTS idx_raw_facts_filing
    ON raw.raw_financial_facts(filing_id);

CREATE INDEX IF NOT EXISTS idx_raw_facts_concept
    ON raw.raw_financial_facts(taxonomy, xbrl_tag);

CREATE INDEX IF NOT EXISTS idx_raw_facts_period
    ON raw.raw_financial_facts(period_end, period_start);

CREATE INDEX IF NOT EXISTS idx_raw_facts_source
    ON raw.raw_financial_facts(source_file_hash);

COMMIT;
