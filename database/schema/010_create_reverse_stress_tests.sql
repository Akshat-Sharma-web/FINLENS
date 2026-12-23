-- FINLENS deterministic financial-buffer stress testing, v1.0.
-- Research scenarios, not forecasts, probabilities of default or advice.
-- Shock fractions represent proportional changes (0.20 = 20%).
-- All other inputs held constant. No financial records are modified.
-- Use the same 90-day reporting cutoff as the screening engine.
-- Missing or invalid data never becomes an implied zero.

CREATE OR REPLACE VIEW analytics.v_stress_scenario_definitions AS
SELECT *
FROM (VALUES
    ('revenue_decline_fixed_cost', 'profitability', 'revenue_decline',
     'operating_income', 'revenue', 1.00::numeric, 0.00::numeric,
     'Operating income <= 0',
     'Revenue falls; all operating costs remain fixed.'),
    ('revenue_decline_offset_50', 'profitability', 'revenue_decline',
     'operating_income', 'revenue', 1.00::numeric, 0.50::numeric,
     'Operating income <= 0',
     'Cost savings offset 50% of lost revenue, by assumption.'),
    ('revenue_decline_offset_75', 'profitability', 'revenue_decline',
     'operating_income', 'revenue', 1.00::numeric, 0.75::numeric,
     'Operating income <= 0',
     'Cost savings offset 75% of lost revenue, by assumption.'),
    ('cost_of_revenue_increase', 'profitability', 'cost_increase',
     'operating_income', 'cost_of_revenue', 2.00::numeric, NULL::numeric,
     'Operating income <= 0',
     'Cost of revenue rises; revenue and other expenses remain fixed.'),
    ('operating_cash_flow_decline', 'cash_flow', 'cash_flow_decline',
     'operating_cash_flow', 'capital_expenditure', 1.00::numeric, NULL::numeric,
     'Operating cash flow minus capex <= 0',
     'Operating cash flow falls; positive-sign capital expenditure remains fixed.'),
    ('current_asset_haircut', 'liquidity', 'asset_haircut',
     'current_assets', 'current_liabilities', 1.00::numeric, NULL::numeric,
     'Working capital <= 0',
     'Current assets lose value; current liabilities remain fixed.'),
    ('total_asset_haircut', 'balance_sheet', 'asset_haircut',
     'total_assets', 'total_liabilities', 1.00::numeric, NULL::numeric,
     'Total assets minus total liabilities <= 0',
     'Book asset values fall; liabilities remain fixed. Not a bankruptcy test.'),
    ('interest_expense_increase', 'debt_service', 'interest_increase',
     'operating_income', 'interest_expense', 2.00::numeric, NULL::numeric,
     'Operating income minus interest expense <= 0',
     'Interest expense rises; operating income remains fixed. Not a debt balance shock.')
) AS s (
    scenario_code, scenario_family, shock_type,
    input_concept_a, input_concept_b, max_shock_fraction,
    cost_offset_fraction, threshold_label, assumption_note
);


CREATE OR REPLACE VIEW analytics.v_reverse_stress_results AS
WITH grid AS (
    SELECT
        p.period_id,
        p.company_id,
        c.cik,
        c.ticker,
        c.company_name,
        c.sector,
        p.fiscal_year,
        p.fiscal_quarter,
        p.period_start,
        p.period_end,
        p.period_end + 90 AS evaluation_date,
        m.dataset_mode,
        s.*
    FROM standardized.fiscal_periods p
    JOIN reference.companies c ON c.company_id = p.company_id
    CROSS JOIN (VALUES ('strict'), ('provisional')) m(dataset_mode)
    CROSS JOIN analytics.v_stress_scenario_definitions s
),
inputs AS (
    SELECT
        g.*,
        a.financial_id AS input_a_financial_id,
        b.financial_id AS input_b_financial_id,
        a.standardized_value AS input_a_value,
        b.standardized_value AS input_b_value,
        a.available_from AS input_a_available_from,
        b.available_from AS input_b_available_from,
        a.available_until AS input_a_available_until,
        b.available_until AS input_b_available_until,
        a.mapping_status AS input_a_mapping_status,
        b.mapping_status AS input_b_mapping_status,
        a.evidence_level AS input_a_evidence_level,
        b.evidence_level AS input_b_evidence_level,
        a.quality_status AS input_a_quality_status,
        b.quality_status AS input_b_quality_status,
        COALESCE(a.contains_provisional_inputs, false)
            OR COALESCE(b.contains_provisional_inputs, false)
            AS contains_provisional_inputs,
        COALESCE(a.quality_status = 'flagged', false)
            OR COALESCE(b.quality_status = 'flagged', false)
            AS contains_flagged_inputs
    FROM grid g
    LEFT JOIN analytics.v_financial_history a
        ON a.period_id = g.period_id
        AND a.dataset_mode = g.dataset_mode
        AND a.concept_code = g.input_concept_a
        AND a.unit = 'USD'
        AND a.available_from <= g.evaluation_date
        AND (a.available_until IS NULL OR a.available_until >= g.evaluation_date)
    LEFT JOIN analytics.v_financial_history b
        ON b.period_id = g.period_id
        AND b.dataset_mode = g.dataset_mode
        AND b.concept_code = g.input_concept_b
        AND b.unit = 'USD'
        AND b.available_from <= g.evaluation_date
        AND (b.available_until IS NULL OR b.available_until >= g.evaluation_date)
),
validated AS (
    SELECT inputs.*,
        CASE
            WHEN input_a_financial_id IS NULL OR input_b_financial_id IS NULL
              OR input_a_value IS NULL OR input_b_value IS NULL THEN 'missing_inputs'
            WHEN input_a_value::text IN ('NaN', 'Infinity', '-Infinity')
              OR input_b_value::text IN ('NaN', 'Infinity', '-Infinity')
                THEN 'invalid_input_domain'
            WHEN shock_type = 'revenue_decline' AND input_b_value <= 0
                THEN 'invalid_input_domain'
            WHEN shock_type IN ('cost_increase', 'interest_increase')
              AND input_b_value <= 0 THEN 'invalid_input_domain'
            WHEN shock_type = 'cash_flow_decline' AND input_b_value < 0
                THEN 'invalid_input_domain'
            WHEN shock_type = 'asset_haircut'
              AND (input_a_value < 0 OR input_b_value < 0)
                THEN 'invalid_input_domain'
            ELSE 'valid'
        END AS input_status
    FROM inputs
),
model AS (
    SELECT validated.*,
        CASE WHEN input_status = 'valid' THEN
            CASE WHEN shock_type IN ('revenue_decline', 'cost_increase')
                THEN input_a_value
                ELSE input_a_value - input_b_value
            END
        END AS baseline_buffer_usd,
        CASE WHEN input_status = 'valid' THEN
            CASE
                WHEN shock_type = 'revenue_decline'
                    THEN input_b_value * (1 - cost_offset_fraction)
                WHEN shock_type IN ('cost_increase', 'interest_increase')
                    THEN input_b_value
                ELSE input_a_value
            END
        END AS sensitivity_usd_per_unit_shock
    FROM validated
),
required AS (
    SELECT model.*,
        CASE
            WHEN baseline_buffer_usd <= 0 THEN 0::numeric
            WHEN sensitivity_usd_per_unit_shock > 0
                THEN baseline_buffer_usd / sensitivity_usd_per_unit_shock
        END AS unconstrained_required_shock
    FROM model
),
classified AS (
    SELECT required.*,
        CASE
            WHEN input_status <> 'valid' THEN input_status
            WHEN baseline_buffer_usd <= 0 THEN 'already_breached'
            WHEN sensitivity_usd_per_unit_shock <= 0 THEN 'nonpositive_sensitivity'
            -- Cross-multiply rather than compare rounded division results.
            WHEN baseline_buffer_usd >
                sensitivity_usd_per_unit_shock * max_shock_fraction THEN 'beyond_model_range'
            ELSE 'threshold_found'
        END AS reverse_status
    FROM required
)
SELECT
    classified.*,
    CASE WHEN reverse_status IN ('already_breached', 'threshold_found')
        THEN unconstrained_required_shock
    END AS reverse_shock_fraction,
    CASE WHEN sensitivity_usd_per_unit_shock > 0
        THEN baseline_buffer_usd -
            sensitivity_usd_per_unit_shock * max_shock_fraction
    END AS buffer_at_max_shock_usd,
    CASE
        WHEN input_status <> 'valid' THEN 'not_assessable'
        WHEN contains_provisional_inputs THEN 'exploratory_provisional'
        WHEN contains_flagged_inputs THEN 'exploratory_flagged'
        ELSE 'exploratory_unflagged'
    END AS model_quality,
    'USD'::text AS buffer_unit,
    'stress_1.0'::text AS methodology_version
FROM classified;


-- Forward scenarios use the same exact point-in-time inputs and sensitivities.
-- A relative adverse shock is undefined for a nonpositive shock base.
CREATE OR REPLACE VIEW analytics.v_forward_stress_results AS
WITH simulated AS (
    SELECT r.*, s.shock_fraction,
        CASE
            WHEN r.input_status <> 'valid' THEN NULL::numeric
            WHEN s.shock_fraction = 0 THEN r.baseline_buffer_usd
            WHEN r.sensitivity_usd_per_unit_shock > 0 THEN
                r.baseline_buffer_usd -
                r.sensitivity_usd_per_unit_shock * s.shock_fraction
        END AS stressed_buffer_usd
    FROM analytics.v_reverse_stress_results r
    CROSS JOIN (VALUES
        (0.00::numeric), (0.05), (0.10), (0.20), (0.30),
        (0.50), (1.00), (1.50), (2.00)
    ) s(shock_fraction)
    WHERE s.shock_fraction <= r.max_shock_fraction
)
SELECT simulated.*,
    CASE WHEN stressed_buffer_usd IS NOT NULL
        THEN stressed_buffer_usd <= 0
    END AS breached,
    CASE
        WHEN input_status <> 'valid' THEN input_status
        WHEN stressed_buffer_usd IS NULL THEN 'nonpositive_sensitivity'
        WHEN stressed_buffer_usd <= 0 THEN 'breached'
        ELSE 'not_breached'
    END AS simulation_status
FROM simulated;


CREATE OR REPLACE VIEW analytics.v_stress_coverage_summary AS
SELECT
    dataset_mode,
    scenario_code,
    scenario_family,
    COUNT(*) AS expected_assessments,
    COUNT(*) FILTER (WHERE input_status = 'valid') AS valid_input_assessments,
    COUNT(*) FILTER (WHERE reverse_status = 'missing_inputs') AS missing_input_assessments,
    COUNT(*) FILTER (WHERE reverse_status = 'invalid_input_domain') AS invalid_input_assessments,
    COUNT(*) FILTER (WHERE reverse_status = 'threshold_found') AS thresholds_found,
    COUNT(*) FILTER (WHERE reverse_status = 'already_breached') AS already_breached,
    COUNT(*) FILTER (WHERE reverse_status = 'beyond_model_range') AS beyond_model_range,
    COUNT(*) FILTER (WHERE reverse_status = 'nonpositive_sensitivity') AS nonpositive_sensitivity,
    COUNT(*) FILTER (
        WHERE input_status = 'valid' AND contains_provisional_inputs
    ) AS provisional_assessments,
    COUNT(*) FILTER (
        WHERE input_status = 'valid' AND contains_flagged_inputs
    ) AS flagged_assessments
FROM analytics.v_reverse_stress_results
GROUP BY dataset_mode, scenario_code, scenario_family;

-- The caller runs this migration inside a transaction. A failed check
-- raises an exception and prevents partially installed research views.
DO $validate$
DECLARE
    n_periods bigint;
    n_reverse bigint;
    n_forward bigint;
BEGIN
    SELECT count(*) INTO n_periods FROM standardized.fiscal_periods;
    IF n_periods = 0 THEN
        RAISE EXCEPTION 'Stress tests require populated fiscal periods';
    END IF;

    IF (SELECT count(*) FROM analytics.v_stress_scenario_definitions) <> 8 THEN
        RAISE EXCEPTION 'Unexpected scenario definition count';
    END IF;

    SELECT count(*) INTO n_reverse FROM analytics.v_reverse_stress_results;
    IF n_reverse <> n_periods * 2 * 8 THEN
        RAISE EXCEPTION 'Unexpected reverse stress assessment cardinality: %', n_reverse;
    END IF;

    IF EXISTS (
        SELECT 1 FROM analytics.v_reverse_stress_results
        GROUP BY period_id, dataset_mode, scenario_code
        HAVING count(*) <> 1
    ) THEN
        RAISE EXCEPTION 'Multiple stress assessments for a single key';
    END IF;

    IF EXISTS (
        SELECT 1 FROM analytics.v_reverse_stress_results
        WHERE input_a_available_from > evaluation_date
           OR input_b_available_from > evaluation_date
           OR input_a_available_until < evaluation_date
           OR input_b_available_until < evaluation_date
           OR (dataset_mode = 'strict' AND contains_provisional_inputs)
    ) THEN
        RAISE EXCEPTION 'Input availability or dataset isolation violation';
    END IF;

    IF EXISTS (
        SELECT 1 FROM analytics.v_reverse_stress_results
        WHERE (input_status <> 'valid' AND (
                   baseline_buffer_usd IS NOT NULL
                   OR reverse_shock_fraction IS NOT NULL
               ))
           OR (reverse_status = 'already_breached' AND (
                   baseline_buffer_usd > 0
                   OR reverse_shock_fraction IS DISTINCT FROM 0::numeric
               ))
           OR (reverse_status = 'threshold_found' AND (
                   reverse_shock_fraction IS NULL
                   OR reverse_shock_fraction <= 0
                   OR reverse_shock_fraction > max_shock_fraction
                   OR abs(baseline_buffer_usd -
                         sensitivity_usd_per_unit_shock * reverse_shock_fraction)
                       > greatest(0.01::numeric, abs(baseline_buffer_usd) * 0.000000000001)
               ))
           OR (reverse_status NOT IN ('threshold_found', 'already_breached')
                   AND reverse_shock_fraction IS NOT NULL)
    ) THEN
        RAISE EXCEPTION 'Reverse threshold or missingness validation failed';
    END IF;

    SELECT count(*) INTO n_forward FROM analytics.v_forward_stress_results;
    IF n_forward <> n_periods * 2 * 60 THEN
        RAISE EXCEPTION 'Unexpected forward stress assessment cardinality: %', n_forward;
    END IF;

    IF EXISTS (
        SELECT 1 FROM analytics.v_forward_stress_results
        WHERE shock_fraction < 0 OR shock_fraction > max_shock_fraction
           OR (shock_fraction = 0 AND stressed_buffer_usd IS DISTINCT FROM baseline_buffer_usd)
           OR (input_status <> 'valid' AND stressed_buffer_usd IS NOT NULL)
           OR (breached IS DISTINCT FROM (stressed_buffer_usd <= 0))
    ) THEN
        RAISE EXCEPTION 'Forward simulation validation failed';
    END IF;

    RAISE NOTICE 'Reverse stress assessments: %; forward simulations: %', n_reverse, n_forward;
    RAISE NOTICE 'Scenario count, cardinality, point-in-time isolation, thresholds and missingness: PASSED';
END;
$validate$;
