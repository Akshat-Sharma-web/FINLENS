
from collections import Counter, defaultdict

import pandas as pd

from src.preprocessing.flatten_facts import (
    flatten_dataset,
    PROJECT_ROOT,
)


REPORT_DIR = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "fiscal_calendars"
)

ANCHOR_TAGS = {
    "Assets",
    "OperatingIncomeLoss",
    "NetIncomeLoss",
    "ProfitLoss",
    "NetCashProvidedByUsedInOperatingActivities",
}


def classify_duration(days):

    if 75 <= days <= 105:
        return "quarter_duration"

    if 165 <= days <= 200:
        return "six_month_duration"

    if 255 <= days <= 295:
        return "nine_month_duration"

    if 350 <= days <= 380:
        return "annual_duration"

    return "other_duration"


def main():

    annual_groups = defaultdict(list)
    duration_groups = defaultdict(list)

    counts = Counter()

    for company, records in flatten_dataset():

        ticker = company["ticker"]

        print(f"Inspecting {ticker}...")

        for observation in records:

            if observation["taxonomy"] != "us-gaap":
                continue

            if observation["xbrl_tag"] not in ANCHOR_TAGS:
                continue

            if observation["unit"] != "USD":
                continue

            if observation["form_type"] not in (
                "10-K",
                "10-Q",
                "10-K/A",
                "10-Q/A",
            ):
                continue

            start = observation["period_start"]
            end = observation["period_end"]
            filed = observation["filing_date"]

            # Include surrounding years for opening
            # balances and fiscal calendar boundaries.

            if not 2014 <= end.year <= 2026:
                continue

            if filed < end:
                continue

            if start is None:

                counts["instant_observations"] += 1
                continue

            if start > end:
                continue

            duration_days = (
                end - start
            ).days + 1

            duration_type = classify_duration(
                duration_days
            )

            counts[duration_type] += 1

            key = (
                ticker,
                observation["cik"],
                start,
                end,
            )

            duration_groups[key].append({
                **observation,
                "duration_days": duration_days,
                "duration_type": duration_type,
            })

            if (
                duration_type == "annual_duration"
                and observation["form_type"] in (
                    "10-K",
                    "10-K/A",
                )
            ):

                annual_groups[key].append(
                    observation
                )

    annual_rows = []

    for key, observations in annual_groups.items():

        ticker, cik, start, end = key

        earliest = min(
            observations,
            key=lambda row: (
                row["filing_date"],
                row["accession_number"],
            ),
        )

        annual_rows.append({
            "ticker": ticker,
            "cik": cik,
            "period_start": start,
            "period_end": end,
            "calendar_end_year": end.year,
            "duration_days": (end - start).days + 1,
            "end_month": end.month,
            "end_weekday": end.strftime("%A"),
            "observation_count": len(observations),
            "distinct_tags": len({
                row["xbrl_tag"]
                for row in observations
            }),
            "anchor_tags": ";".join(sorted({
                row["xbrl_tag"]
                for row in observations
            })),
            "first_filing_date": earliest["filing_date"],
            "first_accession": earliest[
                "accession_number"
            ],
            "reported_fiscal_year": earliest[
                "reported_fiscal_year"
            ],
            "reported_fiscal_period": earliest[
                "reported_fiscal_period"
            ],
            "filing_lag_days": (
                earliest["filing_date"] - end
            ).days,
        })

    annual_report = pd.DataFrame(annual_rows)

    if annual_report.empty:
        raise ValueError(
            "No annual reporting candidates found."
        )

    annual_report = annual_report.sort_values(
        ["ticker", "period_end", "period_start"]
    )

    duration_rows = []

    for key, observations in duration_groups.items():

        ticker, cik, start, end = key

        duration_rows.append({
            "ticker": ticker,
            "cik": cik,
            "period_start": start,
            "period_end": end,
            "duration_days": (end - start).days + 1,
            "duration_type": observations[0][
                "duration_type"
            ],
            "observation_count": len(observations),
            "distinct_tags": len({
                row["xbrl_tag"]
                for row in observations
            }),
            "first_filing_date": min(
                row["filing_date"]
                for row in observations
            ),
        })

    duration_report = pd.DataFrame(
        duration_rows
    ).sort_values([
        "ticker",
        "period_end",
        "period_start",
    ])

    summary = pd.crosstab(
        duration_report["ticker"],
        duration_report["duration_type"],
    )

    summary["total_periods"] = summary.sum(
        axis=1
    )

    annual_conflicts = (
        annual_report.groupby(
            ["ticker", "calendar_end_year"]
        )
        .size()
        .reset_index(name="annual_candidates")
    )

    annual_conflicts = annual_conflicts[
        annual_conflicts["annual_candidates"] > 1
    ]

    REPORT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    annual_report.to_csv(
        REPORT_DIR / "annual_period_candidates.csv",
        index=False,
    )

    duration_report.to_csv(
        REPORT_DIR / "duration_period_inventory.csv",
        index=False,
    )

    summary.to_csv(
        REPORT_DIR / "duration_period_summary.csv"
    )

    annual_conflicts.to_csv(
        REPORT_DIR / "annual_period_conflicts.csv",
        index=False,
    )

    print("\n" + "=" * 70)
    print("FISCAL CALENDAR IDENTIFICATION AUDIT")
    print("=" * 70)

    print("\nANCHOR OBSERVATION CLASSIFICATION")

    for status, count in sorted(counts.items()):
        print(f"{status}: {count:,}")

    print(
        f"\nUnique annual period candidates: "
        f"{len(annual_report):,}"
    )

    print(
        f"Unique duration periods: "
        f"{len(duration_report):,}"
    )

    print("\nANNUAL REPORTING CALENDAR")

    for ticker, group in annual_report.groupby(
        "ticker"
    ):

        print(f"\n{ticker}")

        print(
            group[[
                "period_start",
                "period_end",
                "duration_days",
                "end_weekday",
                "reported_fiscal_year",
                "distinct_tags",
                "filing_lag_days",
            ]].to_string(index=False)
        )

    print("\nDURATION PERIOD SUMMARY")
    print(summary.to_string())

    print("\nMULTIPLE ANNUAL CANDIDATES")

    if annual_conflicts.empty:

        print("No multiple annual candidates found.")

    else:

        print(
            annual_conflicts.to_string(index=False)
        )

    print("\nANNUAL PERIOD LENGTH DISTRIBUTION")

    print(
        annual_report["duration_days"]
        .value_counts()
        .sort_index()
        .to_string()
    )

    print("\nREPORTS GENERATED")

    for filename in (
        "annual_period_candidates.csv",
        "duration_period_inventory.csv",
        "duration_period_summary.csv",
        "annual_period_conflicts.csv",
    ):

        print(REPORT_DIR / filename)

    print("\nVALIDATION SUMMARY")
    print("Annual period discovery: COMPLETED")
    print("Duration classification: COMPLETED")
    print("Fiscal calendar candidates: GENERATED")
    print("Financial values modified: 0")
    print("Database records inserted: 0")

    print("\nFiscal calendar audit: COMPLETED")


if __name__ == "__main__":
    main()
