"""Profile raw SEC financial observations before preprocessing."""

import json
from pathlib import Path

import pandas as pd

from src.ingestion.cache import FinancialDataCache


PROJECT_ROOT = Path(__file__).resolve().parents[2]

REGISTRY_PATH = PROJECT_ROOT / "config" / "pilot_companies.csv"

REPORT_DIR = PROJECT_ROOT / "reports" / "data_quality"


def audit_dataset():

    cache = FinancialDataCache()

    companies = pd.read_csv(
        REGISTRY_PATH,
        dtype={"cik": str}
    )

    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    rows = []
    company_summary = []

    for company in companies.itertuples(index=False):

        facts = cache.load(company.cik)
        metadata = cache.metadata(company.cik)

        concepts = facts["facts"]["us-gaap"]

        company_rows = []

        for concept, details in concepts.items():

            for unit, observations in details.get(
                "units", {}
            ).items():

                for observation in observations:

                    company_rows.append({
                        "ticker": company.ticker,
                        "cik": company.cik,
                        "sector": company.sector,
                        "concept": concept,
                        "unit": unit,
                        "start": observation.get("start"),
                        "end": observation.get("end"),
                        "value": observation.get("val"),
                        "accession": observation.get("accn"),
                        "fiscal_year": observation.get("fy"),
                        "fiscal_period": observation.get("fp"),
                        "form": observation.get("form"),
                        "filed": observation.get("filed"),
                        "frame": observation.get("frame"),
                        "raw_record": json.dumps(
                            observation,
                            sort_keys=True
                        )
                    })

        rows.extend(company_rows)

        company_summary.append({
            "ticker": company.ticker,
            "sector": company.sector,
            "concepts": len(concepts),
            "observations": len(company_rows),
            "sha256": metadata["sha256"]
        })

    df = pd.DataFrame(rows)

    assert len(df) == 184449, (
        "Pilot baseline observation count mismatch."
    )

    print("=" * 70)
    print("FINLENS - RAW DATA QUALITY AUDIT")
    print("=" * 70)

    print("\nDATASET OVERVIEW")
    print("Companies:", df["ticker"].nunique())
    print("Sectors:", df["sector"].nunique())
    print("Total observations:", len(df))
    print("Distinct financial concepts:", df["concept"].nunique())
    print("Distinct measurement units:", df["unit"].nunique())

    print("\nCOMPANY DISTRIBUTION")

    summary = pd.DataFrame(company_summary)

    print(
        summary.drop(columns="sha256").to_string(
            index=False
        )
    )

    print("\nREPORTING DATE COVERAGE")

    for column in ["start", "end", "filed"]:

        original = df[column]

        converted = pd.to_datetime(
            original,
            errors="coerce"
        )

        invalid = original.notna() & converted.isna()

        print(
            column,
            "| Earliest:", converted.min(),
            "| Latest:", converted.max(),
            "| Invalid:", invalid.sum()
        )

        df[column] = converted

    print("\nMISSING FIELD ANALYSIS")

    missing = pd.DataFrame({
        "missing_count": df.isna().sum(),
        "missing_percent": (
            df.isna().mean() * 100
        ).round(2)
    })

    print(missing.to_string())

    print("\nFILING TYPE DISTRIBUTION")

    forms = df["form"].value_counts(dropna=False)

    print(forms.to_string())

    print("\nMEASUREMENT UNIT DISTRIBUTION")

    units = df["unit"].value_counts(dropna=False)

    print(units.to_string())

    print("\nFISCAL PERIOD DISTRIBUTION")

    print(
        df["fiscal_period"].value_counts(
            dropna=False
        ).to_string()
    )

    print("\nDUPLICATE AND CONSISTENCY CHECKS")

    exact_duplicates = df.duplicated(
        subset=[
            "cik", "concept", "unit", "raw_record"
        ]
    ).sum()

    period_key = [
        "cik", "concept", "unit", "start", "end"
    ]

    repeated_period_rows = df.duplicated(
        subset=period_key,
        keep=False
    ).sum()

    conflicting_periods = (
        df.groupby(
            period_key,
            dropna=False
        )["value"]
        .nunique()
        .gt(1)
        .sum()
    )

    invalid_periods = (
        df["start"].notna()
        & df["end"].notna()
        & (df["start"] > df["end"])
    ).sum()

    filing_before_period_end = (
        df["filed"].notna()
        & df["end"].notna()
        & (df["filed"] < df["end"])
    ).sum()

    print("Exact duplicate excess rows:", exact_duplicates)
    print("Rows sharing period keys:", repeated_period_rows)
    print("Period keys with differing values:", conflicting_periods)
    print("Start date after end date:", invalid_periods)
    print("Filed before period end:", filing_before_period_end)

    print("\nTARGET PERIOD COVERAGE: 2015-2025")

    target = df[
        df["end"].dt.year.between(2015, 2025)
    ].copy()

    print("Observations in target period:", len(target))

    print(
        "Percentage of raw dataset:",
        round(len(target) / len(df) * 100, 2)
    )

    target["calendar_year"] = target["end"].dt.year

    coverage = pd.crosstab(
        target["calendar_year"],
        target["ticker"]
    ).reindex(
        index=range(2015, 2026),
        columns=companies["ticker"].tolist(),
        fill_value=0
    )

    print("\nObservations by period-end calendar year:")
    print(coverage.to_string())

    summary.to_csv(
        REPORT_DIR / "company_summary.csv",
        index=False
    )

    missing.to_csv(
        REPORT_DIR / "missing_fields.csv",
        index_label="field"
    )

    forms.to_csv(
        REPORT_DIR / "filing_types.csv"
    )

    units.to_csv(
        REPORT_DIR / "measurement_units.csv"
    )

    coverage.to_csv(
        REPORT_DIR / "historical_coverage.csv"
    )

    print("\nAudit reports saved to:", REPORT_DIR)

    print("Raw financial files modified: 0")
    print("SEC API requests made: 0")
    print("Pilot dataset audit: COMPLETED")


if __name__ == "__main__":
    audit_dataset()
