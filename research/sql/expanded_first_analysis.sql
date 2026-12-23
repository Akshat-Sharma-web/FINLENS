-- FINLENS expanded cohort: first exploratory analytical queries.
-- Run in finlens_expanded AFTER a successful loader transaction.
-- Metric availability is financial filing/version availability, not proof that
-- retrospective provisional mapping rules were known at a historical cutoff.
BEGIN TRANSACTION READ ONLY;

-- 1. The denominator is the intended cohort, not merely integrated quarters.
SELECT sector, COUNT(*) AS companies,
       SUM(intended_quarters) AS intended_quarters,
       SUM(complete_quarters) AS complete_quarters,
       SUM(partial_quarters) AS excluded_partial_quarters,
       SUM(missing_quarters) AS missing_quarters
FROM analytics.v_expanded_cohort_coverage
GROUP BY sector ORDER BY sector;

-- 2. Metric-specific historical readiness, including flags and missingness.
SELECT dataset_mode, sector, metric_code, intended_combinations,
       cutoff_available_combinations, flagged_cutoff_combinations,
       provisional_cutoff_combinations, cutoff_coverage_pct
FROM analytics.v_expanded_sector_metric_coverage
WHERE enabled AND category <> 'supplemental_leverage'
ORDER BY metric_code,dataset_mode,sector;

-- 3. Screening incidence is conditional on assessable rules; it is not a
-- distress probability or a ranking of companies/industries.
SELECT dataset_mode, sector, rule_code, domain,
       COUNT(*) AS complete_calendar_evaluations,
       COUNT(*) FILTER (WHERE assessed) AS assessed,
       COUNT(*) FILTER (WHERE triggered IS TRUE) AS triggered,
       COUNT(*) FILTER (WHERE assessed AND contains_flagged_inputs) AS flagged_assessed,
       COUNT(*) FILTER (WHERE assessed AND contains_provisional_inputs) AS provisional_assessed,
       ROUND(100.0*COUNT(*) FILTER (WHERE triggered IS TRUE)/
             NULLIF(COUNT(*) FILTER (WHERE assessed),0),2) AS trigger_share_of_assessed_pct
FROM analytics.v_quarterly_vulnerability_signals
GROUP BY dataset_mode,sector,rule_code,domain
ORDER BY dataset_mode,sector,rule_code;

-- 4. The index withholds scores when rule/domain coverage is insufficient.
SELECT dataset_mode,sector,index_status,COUNT(*) AS quarters
FROM analytics.v_vulnerability_index
GROUP BY dataset_mode,sector,index_status
ORDER BY dataset_mode,sector,index_status;

-- 5. In-sample stress model assessability (not probability of failure).
SELECT dataset_mode,scenario_code,reverse_status,COUNT(*) AS complete_calendar_quarters
FROM analytics.v_reverse_stress_results
GROUP BY dataset_mode,scenario_code,reverse_status
ORDER BY dataset_mode,scenario_code,reverse_status;

COMMIT;
