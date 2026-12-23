from pathlib import Path

import numpy as np
import pandas as pd
import psycopg2

from dotenv import dotenv_values

config = dotenv_values(".env")

query = """
WITH quarterly AS (
    SELECT
        cik, ticker, sector, dataset_mode,
        fiscal_year, fiscal_quarter,
        period_end, evaluation_date,

        MAX(metric_value) FILTER (
            WHERE metric_code = 'operating_margin'
              AND available_at_cutoff
        ) AS operating_margin,

        MAX(metric_value) FILTER (
            WHERE metric_code = 'free_cash_flow'
              AND available_at_cutoff
        ) AS free_cash_flow

    FROM analytics.v_expanded_metric_cutoff

    WHERE metric_code IN (
        'operating_margin', 'free_cash_flow'
    )
      AND enabled

    GROUP BY
        cik, ticker, sector, dataset_mode,
        fiscal_year, fiscal_quarter,
        period_end, evaluation_date
),

paired AS (
    SELECT
        a.*,

        CASE
            WHEN a.fiscal_year <= 2019 THEN '2015-2019'
            ELSE '2020-2024'
        END AS research_period,

        CASE
            WHEN b.period_end - a.period_end
                 BETWEEN 330 AND 400
             AND b.period_end > a.evaluation_date
            THEN b.operating_margin
        END AS future_margin,

        CASE
            WHEN b.period_end - a.period_end
                 BETWEEN 330 AND 400
             AND b.period_end > a.evaluation_date
            THEN b.free_cash_flow
        END AS future_fcf,

        i.sufficient_coverage,
        i.triggered_domains,
        i.assessed_domains

    FROM quarterly a

    LEFT JOIN quarterly b
        ON a.cik = b.cik
       AND a.dataset_mode = b.dataset_mode
       AND b.fiscal_year = a.fiscal_year + 1
       AND b.fiscal_quarter = a.fiscal_quarter

    LEFT JOIN analytics.v_vulnerability_index i
        ON a.cik = i.cik
       AND a.dataset_mode = i.dataset_mode
       AND a.fiscal_year = i.fiscal_year
       AND a.fiscal_quarter = i.fiscal_quarter
       AND a.period_end = i.period_end

    WHERE a.fiscal_year BETWEEN 2015 AND 2024
)

SELECT
    'cash_flow_warning' AS study,
    cik, ticker, sector, dataset_mode,
    fiscal_year, fiscal_quarter,
    period_end, evaluation_date, research_period,

    CASE
        WHEN free_cash_flow < 0 THEN 'warning'
        ELSE 'comparison'
    END AS signal_group,

    future_margin IS NOT NULL AS outcome_available,
    future_margin < 0 AS future_event

FROM paired

WHERE operating_margin > 0
  AND free_cash_flow IS NOT NULL

UNION ALL

SELECT
    'vulnerability_index' AS study,
    cik, ticker, sector, dataset_mode,
    fiscal_year, fiscal_quarter,
    period_end, evaluation_date, research_period,

    CASE
        WHEN NOT COALESCE(sufficient_coverage, FALSE)
            THEN 'withheld'
        WHEN triggered_domains * 3 >= assessed_domains
            THEN 'warning'
        ELSE 'comparison'
    END AS signal_group,

    future_fcf IS NOT NULL AS outcome_available,
    future_fcf < 0 AS future_event

FROM paired

WHERE free_cash_flow >= 0
"""

with psycopg2.connect(
    host=config["DB_HOST"],
    port=config["DB_PORT"],
    dbname="finlens_expanded",
    user=config["DB_USER"],
    password=config["DB_PASSWORD"],
) as conn:

    conn.set_session(readonly=True)

    with conn.cursor() as cur:
        cur.execute(query)

        df = pd.DataFrame(
            cur.fetchall(),
            columns=[c.name for c in cur.description],
        )

keys = [
    "study", "cik", "dataset_mode",
    "fiscal_year", "fiscal_quarter",
]

assert not df.duplicated(keys).any()
assert len(df[df["study"] == "cash_flow_warning"]) == 455
assert len(df[df["study"] == "vulnerability_index"]) == 2556

rng = np.random.default_rng(42)

results = []

print("=" * 80)
print("FINLENS HISTORICAL ROBUSTNESS ASSESSMENT")
print("=" * 80)

for (study, mode), group in df.groupby(
    ["study", "dataset_mode"]
):

    groups = group[
        group["signal_group"].isin(
            ["warning", "comparison"]
        )
    ]

    print(f"\nSTUDY: {study} | MODE: {mode}")

    if groups["signal_group"].nunique() != 2:
        print("Comparison unavailable: insufficient evidence")
        continue

    row = {
        "study": study,
        "dataset_mode": mode,
    }

    for label in ["warning", "comparison"]:

        values = groups[groups["signal_group"] == label]
        known = values[values["outcome_available"]]

        n = len(values)
        k = len(known)
        events = int(known["future_event"].sum())
        missing = n - k

        row[f"{label}_eligible"] = n
        row[f"{label}_observed"] = k
        row[f"{label}_events"] = events
        row[f"{label}_missing"] = missing

        row[f"{label}_rate_pct"] = (
            100 * events / k if k else None
        )

        row[f"{label}_missingness_lower_pct"] = (
            100 * events / n
        )

        row[f"{label}_missingness_upper_pct"] = (
            100 * (events + missing) / n
        )

    known = groups[
        groups["outcome_available"]
    ].copy()

    known["event"] = known["future_event"].astype(int)

    summary = known.groupby(
        ["cik", "signal_group"]
    )["event"].agg(["sum", "count"])

    companies = sorted(known["cik"].unique())

    index = pd.MultiIndex.from_product(
        [companies, ["warning", "comparison"]],
        names=["cik", "signal_group"],
    )

    summary = summary.reindex(index, fill_value=0)

    events = summary["sum"].to_numpy().reshape(-1, 2)
    counts = summary["count"].to_numpy().reshape(-1, 2)

    matched = (counts > 0).all(axis=1)

    row["companies"] = len(companies)
    row["companies_with_both_groups"] = int(matched.sum())

    if matched.any():
        rates = events[matched] / counts[matched]

        row["within_company_difference_pp"] = (
            100 * (rates[:, 0] - rates[:, 1]).mean()
        )

    if len(companies):
        draws = rng.integers(
            0, len(companies),
            size=(5000, len(companies)),
        )

        sample_events = events[draws].sum(axis=1)
        sample_counts = counts[draws].sum(axis=1)

        valid = (sample_counts > 0).all(axis=1)

        row["valid_bootstrap_replicates"] = int(valid.sum())

        if valid.any():
            rates = sample_events[valid] / sample_counts[valid]

            differences = 100 * (
                rates[:, 0] - rates[:, 1]
            )

            lower, upper = np.percentile(
                differences, [2.5, 97.5]
            )

            row["bootstrap_difference_low_pp"] = lower
            row["bootstrap_difference_high_pp"] = upper

    results.append(row)

    for key, value in row.items():
        if key not in ["study", "dataset_mode"]:
            print(f"{key}: {value}")

report = pd.DataFrame(results)

output = Path("reports/research")
output.mkdir(parents=True, exist_ok=True)

df.to_csv(
    output / "early_warning_observations.csv",
    index=False,
)

report.to_csv(
    output / "early_warning_robustness.csv",
    index=False,
)

print("\nVALIDATION SUMMARY")
print("Previous research cohort counts: PASSED")
print("Duplicate observations: 0")
print("Database modifications: 0")
print("Research exports: 2")
print("Historical robustness assessment: COMPLETED")
