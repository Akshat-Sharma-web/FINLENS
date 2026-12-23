-- FINLENS analytical views and exploratory vulnerability screening, v1.0.
-- Views are read-only; no financial observations are modified.
-- 90-day evaluation cutoff is a consistent research convention,
-- not a statement that every company reports within 90 days.

CREATE OR REPLACE VIEW analytics.v_financial_history AS
SELECT
    q.financial_id,
    q.period_id,
    p.company_id,
    c.cik,
    c.ticker,
    c.company_name,
    c.sector,
    p.fiscal_year,
    p.fiscal_quarter,
    p.period_start,
    p.period_end,
    p.calendar_status,
    p.boundary_available_from,
    fc.concept_code,
    fc.concept_name,
    fc.statement_type,
    fc.period_type,
    q.standardized_value,
    q.unit,
    q.dataset_mode,
    q.version_number,
    q.available_from,
    q.available_until,
    q.calculation_method,
    q.quality_status,
    q.mapping_status,
    q.evidence_level,
    q.contains_provisional_inputs,
    q.methodology_version,
    q.primary_source_fact_id,
    q.transformation_details
FROM standardized.quarterly_financials q
JOIN standardized.fiscal_periods p
  ON p.period_id = q.period_id
JOIN reference.companies c
  ON c.company_id = p.company_id
JOIN reference.financial_concepts fc
  ON fc.concept_id = q.concept_id;


CREATE OR REPLACE VIEW analytics.v_latest_financials AS
SELECT *
FROM analytics.v_financial_history
WHERE available_until IS NULL;


CREATE OR REPLACE VIEW analytics.v_metric_history AS
SELECT
    m.metric_value_id,
    m.period_id,
    p.company_id,
    m.metric_definition_id,
    c.cik,
    c.ticker,
    c.company_name,
    c.sector,
    p.fiscal_year,
    p.fiscal_quarter,
    p.period_start,
    p.period_end,
    p.calendar_status,
    p.boundary_available_from,
    d.metric_code,
    d.category AS metric_category,
    d.metric_unit,
    d.methodology_note,
    d.methodology_version,
    m.dataset_mode,
    m.metric_value,
    m.version_number,
    m.available_from,
    m.available_until,
    m.quality_status,
    m.quality_reasons,
    m.contains_provisional_inputs,
    m.source_count
FROM analytics.financial_metric_versions m
JOIN analytics.metric_definitions d
  ON d.metric_definition_id = m.metric_definition_id
JOIN standardized.fiscal_periods p
  ON p.period_id = m.period_id
JOIN reference.companies c
  ON c.company_id = p.company_id;


CREATE OR REPLACE VIEW analytics.v_latest_metrics AS
SELECT *
FROM analytics.v_metric_history
WHERE available_until IS NULL;


-- Snapshot of metrics that were available at a supplied date.
-- The cutoff is inclusive at both ends of each availability interval.
CREATE OR REPLACE FUNCTION analytics.metric_values_as_of(
    p_cutoff DATE,
    p_dataset_mode TEXT
)
RETURNS SETOF analytics.v_metric_history
LANGUAGE SQL
STABLE
AS $$
    SELECT m.*
    FROM analytics.v_metric_history m
    WHERE m.dataset_mode = p_dataset_mode
      AND m.period_end <= p_cutoff
      AND m.available_from <= p_cutoff
      AND (
            m.available_until IS NULL
            OR m.available_until >= p_cutoff
      )
$$;


-- The complete readiness denominator is retained even for missing metrics.
CREATE OR REPLACE VIEW analytics.v_metric_coverage AS
SELECT
    r.dataset_mode,
    c.ticker,
    c.sector,
    d.metric_code,
    d.category AS metric_category,
    d.enabled,
    COUNT(*) AS expected_quarters,
    COUNT(*) FILTER (
        WHERE r.status = 'available'
    ) AS available_quarters,
    COUNT(*) FILTER (
        WHERE r.status <> 'available'
    ) AS unavailable_quarters,
    COUNT(m.metric_value_id) FILTER (
        WHERE m.quality_status = 'flagged'
    ) AS flagged_available_quarters,
    COUNT(m.metric_value_id) FILTER (
        WHERE m.contains_provisional_inputs
    ) AS provisional_available_quarters,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE r.status = 'available')
        / NULLIF(COUNT(*), 0), 2
    ) AS coverage_pct
FROM analytics.metric_readiness r
JOIN analytics.metric_definitions d
  ON d.metric_definition_id = r.metric_definition_id
JOIN standardized.fiscal_periods p
  ON p.period_id = r.period_id
JOIN reference.companies c
  ON c.company_id = p.company_id
LEFT JOIN analytics.financial_metric_versions m
  ON m.period_id = r.period_id
 AND m.metric_definition_id = r.metric_definition_id
 AND m.dataset_mode = r.dataset_mode
 AND m.available_until IS NULL
GROUP BY
    r.dataset_mode, c.ticker, c.sector,
    d.metric_code, d.category, d.enabled;


-- Exploratory, intentionally uncalibrated screening rules.
-- Thresholds use stored units: ratios are decimals, USD is unscaled,
-- and the cash conversion cycle is measured in actual days.
-- These signals do not constitute validated distress probabilities.
CREATE OR REPLACE VIEW analytics.v_vulnerability_rules AS
SELECT
    rule_code,
    domain,
    metric_code,
    comparison_type,
    threshold,
    rule_description,
    'screening_v1.0'::TEXT AS rule_version
FROM (
    VALUES
    (
        'VR001'::TEXT,
        'profitability'::TEXT,
        'operating_margin'::TEXT,
        'below'::TEXT,
        0.00::NUMERIC,
        'Operating margin below zero.'::TEXT
    ),
    ('VR002', 'profitability', 'net_profit_margin', 'below', 0.00,
        'Reported net profit margin below zero.'),
    ('VR003', 'liquidity', 'current_ratio', 'below', 1.00,
        'Current liabilities exceed reported current assets.'),
    ('VR004', 'liquidity', 'cash_ratio', 'below', 0.20,
        'Cash and short-term investments are below 20% of current liabilities.'),
    ('VR005', 'cash_flow', 'free_cash_flow', 'below', 0.00,
        'Quarterly operating cash flow less capital expenditure is negative.'),
    ('VR006', 'cash_flow', 'operating_cash_flow_margin', 'below', 0.00,
        'Operating cash flow margin is negative.'),
    ('VR007', 'leverage', 'interest_coverage', 'below', 1.00,
        'Reported operating income is less than reported interest expense.'),
    ('VR008', 'leverage', 'liabilities_to_assets', 'above', 0.80,
        'Liabilities exceed 80% of total assets; not a debt ratio.'),
    ('VR009', 'earnings_quality', 'earnings_cash_divergence', 'above', 0.10,
        'Reported net income exceeds operating cash flow by over 10% of revenue; ownership scopes may differ.'),
    ('VR010', 'profitability', 'operating_margin', 'yoy_drop_absolute', 0.05,
        'Year-over-year operating margin decline exceeds five percentage points.'),
    ('VR011', 'liquidity', 'current_ratio', 'yoy_drop_relative', 0.25,
        'Year-over-year current ratio decline exceeds 25% of a positive prior baseline.'),
    ('VR012', 'efficiency', 'inventory_turnover', 'yoy_drop_relative', 0.20,
        'Year-over-year quarterly inventory turnover decline exceeds 20% of a positive prior baseline.'),
    ('VR013', 'efficiency', 'cash_conversion_cycle', 'yoy_rise_absolute', 15.00,
        'Year-over-year cash conversion cycle increase exceeds 15 days; purchases and credit sales are approximated.')
) AS rules(
    rule_code, domain, metric_code, comparison_type,
    threshold, rule_description
);


-- Each fiscal quarter is evaluated exactly 90 calendar days after its end.
-- Prior-year values are selected at the same evaluation cutoff, not from
-- the latest restated dataset. Missing observations remain unassessed.
CREATE OR REPLACE VIEW analytics.v_quarterly_vulnerability_signals AS
WITH evaluation_grid AS (
    SELECT
        p.period_id,
        p.company_id,
        p.fiscal_year,
        p.fiscal_quarter,
        p.period_start,
        p.period_end,
        p.period_end + 90 AS evaluation_date,
        p.calendar_status,
        c.cik,
        c.ticker,
        c.company_name,
        c.sector,
        modes.dataset_mode,
        rules.rule_code,
        rules.domain,
        rules.metric_code,
        rules.comparison_type,
        rules.threshold,
        rules.rule_description,
        rules.rule_version,
        d.metric_definition_id,
        prior_period.period_id AS prior_period_id
    FROM standardized.fiscal_periods p
    JOIN reference.companies c
      ON c.company_id = p.company_id
    CROSS JOIN (
        VALUES ('strict'::VARCHAR(20)), ('provisional'::VARCHAR(20))
    ) AS modes(dataset_mode)
    CROSS JOIN analytics.v_vulnerability_rules rules
    JOIN analytics.metric_definitions d
      ON d.metric_code = rules.metric_code
     AND d.methodology_version = '1.0'
     AND d.enabled
    LEFT JOIN standardized.fiscal_periods prior_period
      ON prior_period.company_id = p.company_id
     AND prior_period.fiscal_year = p.fiscal_year - 1
     AND prior_period.fiscal_quarter = p.fiscal_quarter
),
selected_inputs AS (
    SELECT
        g.*,
        cur.metric_value_id AS current_metric_value_id,
        cur.metric_value AS current_metric_value,
        cur.available_from AS current_available_from,
        cur.available_until AS current_available_until,
        cur.quality_status AS current_quality_status,
        cur.quality_reasons AS current_quality_reasons,
        prior.metric_value_id AS prior_metric_value_id,
        prior.metric_value AS prior_metric_value,
        prior.available_from AS prior_available_from,
        prior.available_until AS prior_available_until,
        prior.quality_status AS prior_quality_status,
        prior.quality_reasons AS prior_quality_reasons,
        (
            COALESCE(cur.quality_status = 'flagged', FALSE)
            OR COALESCE(prior.quality_status = 'flagged', FALSE)
        ) AS contains_flagged_inputs,
        (
            COALESCE(cur.contains_provisional_inputs, FALSE)
            OR COALESCE(prior.contains_provisional_inputs, FALSE)
        ) AS contains_provisional_inputs
    FROM evaluation_grid g
    LEFT JOIN analytics.financial_metric_versions cur
      ON cur.period_id = g.period_id
     AND cur.metric_definition_id = g.metric_definition_id
     AND cur.dataset_mode = g.dataset_mode
     AND cur.available_from <= g.evaluation_date
     AND (
            cur.available_until IS NULL
            OR cur.available_until >= g.evaluation_date
     )
    LEFT JOIN analytics.financial_metric_versions prior
      ON prior.period_id = g.prior_period_id
     AND prior.metric_definition_id = g.metric_definition_id
     AND prior.dataset_mode = g.dataset_mode
     AND g.comparison_type IN (
            'yoy_drop_absolute',
            'yoy_drop_relative',
            'yoy_rise_absolute'
     )
     AND prior.available_from <= g.evaluation_date
     AND (
            prior.available_until IS NULL
            OR prior.available_until >= g.evaluation_date
     )
),
measured AS (
    SELECT
        i.*,
        CASE
            WHEN comparison_type IN ('below', 'above')
                THEN current_metric_value
            WHEN comparison_type = 'yoy_drop_absolute'
                THEN prior_metric_value - current_metric_value
            WHEN comparison_type = 'yoy_rise_absolute'
                THEN current_metric_value - prior_metric_value
            WHEN comparison_type = 'yoy_drop_relative'
             AND prior_metric_value > 0
                THEN (prior_metric_value - current_metric_value)
                     / NULLIF(prior_metric_value, 0)
            ELSE NULL
        END AS observed_value
    FROM selected_inputs i
),
assessed AS (
    SELECT
        measured.*,
        CASE
            WHEN current_metric_value_id IS NULL
                THEN 'missing_current_metric'
            WHEN comparison_type IN (
                    'yoy_drop_absolute',
                    'yoy_drop_relative',
                    'yoy_rise_absolute'
                 )
             AND prior_metric_value_id IS NULL
                THEN 'missing_prior_metric'
            WHEN comparison_type = 'yoy_drop_relative'
             AND prior_metric_value <= 0
                THEN 'nonpositive_prior_baseline'
            WHEN observed_value IS NULL
                THEN 'not_assessable'
            WHEN comparison_type = 'below'
             AND observed_value < threshold
                THEN 'triggered'
            WHEN comparison_type <> 'below'
             AND observed_value > threshold
                THEN 'triggered'
            ELSE 'not_triggered'
        END AS assessment_status
    FROM measured
)
SELECT
    assessed.*,
    assessment_status IN (
        'triggered', 'not_triggered'
    ) AS assessed,
    CASE
        WHEN assessment_status = 'triggered' THEN TRUE
        WHEN assessment_status = 'not_triggered' THEN FALSE
        ELSE NULL
    END AS triggered
FROM assessed;


-- Coverage and signal counts are not a distress score or a company ranking.
CREATE OR REPLACE VIEW analytics.v_quarterly_vulnerability_summary AS
SELECT
    period_id,
    company_id,
    cik,
    ticker,
    company_name,
    sector,
    fiscal_year,
    fiscal_quarter,
    period_start,
    period_end,
    evaluation_date,
    dataset_mode,
    rule_version,
    COUNT(*) AS expected_rules,
    COUNT(*) FILTER (WHERE assessed) AS assessed_rules,
    COUNT(*) FILTER (WHERE NOT assessed) AS unassessed_rules,
    COUNT(*) FILTER (WHERE triggered IS TRUE) AS triggered_rules,
    COUNT(*) FILTER (
        WHERE assessed AND contains_flagged_inputs
    ) AS flagged_assessments,
    COUNT(*) FILTER (
        WHERE assessed AND contains_provisional_inputs
    ) AS provisional_assessments,
    COUNT(*) FILTER (
        WHERE triggered IS TRUE AND NOT contains_flagged_inputs
    ) AS unflagged_triggered_rules,
    COUNT(DISTINCT domain) FILTER (
        WHERE assessed
    ) AS assessed_domains,
    COUNT(DISTINCT domain) FILTER (
        WHERE triggered IS TRUE
    ) AS triggered_domains,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE assessed)
        / NULLIF(COUNT(*), 0), 2
    ) AS rule_coverage_pct,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE triggered IS TRUE)
        / NULLIF(COUNT(*) FILTER (WHERE assessed), 0), 2
    ) AS triggered_share_of_assessed_pct
FROM analytics.v_quarterly_vulnerability_signals
GROUP BY
    period_id, company_id, cik, ticker, company_name, sector,
    fiscal_year, fiscal_quarter, period_start, period_end,
    evaluation_date, dataset_mode, rule_version;
