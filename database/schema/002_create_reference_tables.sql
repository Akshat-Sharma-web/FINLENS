
-- FINLENS
-- Migration: 002_create_reference_tables
-- Purpose: Create foundational reference tables.

BEGIN;

-- 1. Company registry

CREATE TABLE IF NOT EXISTS reference.companies (
    company_id BIGINT GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    cik VARCHAR(10) NOT NULL UNIQUE,
    ticker VARCHAR(20) NOT NULL,
    company_name TEXT NOT NULL,
    sector VARCHAR(100) NOT NULL,

    industry VARCHAR(150),
    exchange VARCHAR(50),

    is_active BOOLEAN NOT NULL DEFAULT TRUE,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_company_cik
        CHECK (
            cik ~ '^[0-9]{10}$'
            AND cik <> '0000000000'
        ),

    CONSTRAINT chk_company_ticker
        CHECK (LENGTH(TRIM(ticker)) > 0),

    CONSTRAINT chk_company_name
        CHECK (LENGTH(TRIM(company_name)) > 0)
);


-- 2. Standardized financial concepts

CREATE TABLE IF NOT EXISTS reference.financial_concepts (
    concept_id BIGINT GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    concept_code VARCHAR(100) NOT NULL UNIQUE,
    concept_name VARCHAR(200) NOT NULL,
    description TEXT,

    statement_type VARCHAR(30) NOT NULL,
    period_type VARCHAR(20) NOT NULL,
    expected_unit VARCHAR(50) NOT NULL,

    is_active BOOLEAN NOT NULL DEFAULT TRUE,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_statement_type
        CHECK (
            statement_type IN (
                'income_statement',
                'balance_sheet',
                'cash_flow',
                'supplementary'
            )
        ),

    CONSTRAINT chk_period_type
        CHECK (
            period_type IN (
                'instant',
                'duration'
            )
        )
);


-- 3. SEC XBRL concept mappings

CREATE TABLE IF NOT EXISTS reference.concept_mappings (
    mapping_id BIGINT GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    concept_id BIGINT NOT NULL,

    taxonomy VARCHAR(50) NOT NULL DEFAULT 'us-gaap',
    xbrl_tag VARCHAR(255) NOT NULL,

    priority INTEGER NOT NULL DEFAULT 1,
    sign_multiplier SMALLINT NOT NULL DEFAULT 1,

    mapping_notes TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT fk_mapping_concept
        FOREIGN KEY (concept_id)
        REFERENCES reference.financial_concepts(concept_id)
        ON DELETE RESTRICT,

    CONSTRAINT uq_concept_mapping
        UNIQUE (concept_id, taxonomy, xbrl_tag),

    CONSTRAINT chk_mapping_priority
        CHECK (priority >= 1),

    CONSTRAINT chk_sign_multiplier
        CHECK (sign_multiplier IN (-1, 1))
);


-- Reference lookup indexes

CREATE INDEX IF NOT EXISTS idx_companies_ticker
    ON reference.companies(ticker);

CREATE INDEX IF NOT EXISTS idx_companies_sector
    ON reference.companies(sector);

CREATE INDEX IF NOT EXISTS idx_mappings_xbrl
    ON reference.concept_mappings(taxonomy, xbrl_tag);

CREATE INDEX IF NOT EXISTS idx_mappings_priority
    ON reference.concept_mappings(concept_id, priority);

COMMIT;
