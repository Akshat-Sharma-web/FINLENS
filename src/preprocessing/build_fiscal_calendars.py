
from datetime import date, timedelta

import pandas as pd

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT,
)


INPUT_DIR = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "fiscal_calendars"
)

OUTPUT_DIR = (
    PROJECT_ROOT
    / "data"
    / "processed"
    / "fiscal_calendars"
)


def assign_fiscal_year(ticker, period_end):

    # Target names its fiscal year using the
    # preceding calendar year.

    if ticker == "TGT":
        return period_end.year - 1

    return period_end.year


def classify_calendar(duration_days):

    if duration_days == 364:
        return "52_week"

    if duration_days == 371:
        return "53_week"

    if duration_days in (365, 366):
        return "calendar_length"

    return "irregular"


def main():

    candidates = pd.read_csv(
        INPUT_DIR / "annual_period_candidates.csv",
        dtype={
            "cik": str,
            "ticker": str,
        },
        keep_default_na=False,
    )

    if candidates.empty:
        raise ValueError(
            "Annual period candidates are missing."
        )

    rows = []

    for row in candidates.to_dict("records"):

        start = date.fromisoformat(
            row["period_start"]
        )

        end = date.fromisoformat(
            row["period_end"]
        )

        filed = date.fromisoformat(
            row["first_filing_date"]
        )

        duration = (end - start).days + 1

        if duration != int(row["duration_days"]):
            raise ValueError(
                "Annual duration mismatch."
            )

        if filed < end:
            raise ValueError(
                "Invalid annual filing chronology."
            )

        rows.append({
            **row,
            "period_start": start,
            "period_end": end,
            "first_filing_date": filed,
            "fiscal_year": assign_fiscal_year(
                row["ticker"], end
            ),
            "calendar_type": classify_calendar(
                duration
            ),
        })

    candidates = pd.DataFrame(rows)

    selected = []
    alternatives = []
    unresolved = []

    for (ticker, fiscal_year), group in (
        candidates.groupby(
            ["ticker", "fiscal_year"]
        )
    ):

        ordered = group.sort_values(
            [
                "first_filing_date",
                "distinct_tags",
                "observation_count",
            ],
            ascending=[
                True,
                False,
                False,
            ],
        )

        records = ordered.to_dict("records")

        first = records[0]

        earliest_date = first[
            "first_filing_date"
        ]

        earliest_candidates = [
            row for row in records
            if row["first_filing_date"]
            == earliest_date
        ]

        if len(earliest_candidates) > 1:

            for row in records:

                unresolved.append({
                    **row,
                    "selection_status":
                        "ambiguous_annual_boundary",
                })

            continue

        selected.append({
            **first,
            "candidate_count": len(records),
            "selection_method":
                "earliest_observed_annual_disclosure",
            "calendar_status":
                "provisional",
            "calendar_available_from":
                first["first_filing_date"],
        })

        for row in records[1:]:

            alternatives.append({
                **row,
                "selected_period_start":
                    first["period_start"],
                "selected_period_end":
                    first["period_end"],
                "selection_reason":
                    "later_observed_annual_boundary",
            })

    calendar = pd.DataFrame(selected)

    if calendar.empty:
        raise ValueError(
            "No annual calendars selected."
        )

    calendar = calendar.sort_values(
        ["ticker", "fiscal_year"]
    ).reset_index(drop=True)

    if calendar.duplicated(
        ["cik", "fiscal_year"]
    ).any():
        raise ValueError(
            "Duplicate fiscal year assignments."
        )

    discontinuities = []

    for ticker, group in calendar.groupby(
        "ticker"
    ):

        records = group.to_dict("records")

        for previous, current in zip(
            records,
            records[1:],
        ):

            expected_start = (
                previous["period_end"]
                + timedelta(days=1)
            )

            actual_start = current[
                "period_start"
            ]

            difference = (
                actual_start - expected_start
            ).days

            if difference == 0:
                continue

            discontinuities.append({
                "ticker": ticker,
                "cik": current["cik"],
                "previous_fiscal_year":
                    previous["fiscal_year"],
                "current_fiscal_year":
                    current["fiscal_year"],
                "previous_period_end":
                    previous["period_end"],
                "expected_period_start":
                    expected_start,
                "actual_period_start":
                    actual_start,
                "difference_days": difference,
                "discontinuity_type": (
                    "gap"
                    if difference > 0
                    else "overlap"
                ),
            })

    target_calendar = calendar[
        calendar["fiscal_year"].between(
            2015, 2025
        )
    ].copy()

    coverage = (
        target_calendar.groupby("ticker")
        .agg(
            fiscal_years=(
                "fiscal_year",
                "nunique",
            ),
            first_fiscal_year=(
                "fiscal_year",
                "min",
            ),
            last_fiscal_year=(
                "fiscal_year",
                "max",
            ),
        )
        .reset_index()
    )

    coverage["expected_fiscal_years"] = 11

    coverage["missing_fiscal_years"] = (
        coverage["expected_fiscal_years"]
        - coverage["fiscal_years"]
    )

    if (
        len(selected)
        + len(alternatives)
        + len(unresolved)
        != len(candidates)
    ):
        raise ValueError(
            "Annual candidate reconciliation failed."
        )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    calendar.to_csv(
        OUTPUT_DIR / "annual_fiscal_calendar.csv",
        index=False,
    )

    target_calendar.to_csv(
        OUTPUT_DIR / "target_annual_calendar.csv",
        index=False,
    )

    pd.DataFrame(alternatives).to_csv(
        OUTPUT_DIR / "alternative_annual_boundaries.csv",
        index=False,
    )

    pd.DataFrame(
        discontinuities,
        columns=[
            "ticker",
            "cik",
            "previous_fiscal_year",
            "current_fiscal_year",
            "previous_period_end",
            "expected_period_start",
            "actual_period_start",
            "difference_days",
            "discontinuity_type",
        ],
    ).to_csv(
        OUTPUT_DIR / "calendar_discontinuities.csv",
        index=False,
    )

    pd.DataFrame(unresolved).to_csv(
        OUTPUT_DIR / "unresolved_annual_calendars.csv",
        index=False,
    )

    coverage.to_csv(
        OUTPUT_DIR / "annual_calendar_coverage.csv",
        index=False,
    )

    print("=" * 70)
    print("ANNUAL FISCAL CALENDAR CONSTRUCTION")
    print("=" * 70)

    print(f"Annual candidates: {len(candidates)}")
    print(f"Selected annual periods: {len(calendar)}")

    print(
        f"Alternative annual boundaries: "
        f"{len(alternatives)}"
    )

    print(
        f"Unresolved annual candidates: "
        f"{len(unresolved)}"
    )

    print(
        f"Calendar discontinuities: "
        f"{len(discontinuities)}"
    )

    print(
        f"Target fiscal years: "
        f"{len(target_calendar)}"
    )

    print("\nTARGET FISCAL YEAR COVERAGE")

    print(
        coverage.to_string(index=False)
    )

    print("\nSELECTED DEERE ANNUAL BOUNDARIES")

    print(
        calendar[
            (calendar["ticker"] == "DE")
            & calendar["fiscal_year"].between(
                2014, 2018
            )
        ][[
            "fiscal_year",
            "period_start",
            "period_end",
            "calendar_type",
            "candidate_count",
        ]].to_string(index=False)
    )

    print("\nALTERNATIVE ANNUAL BOUNDARIES")

    for row in alternatives:

        print(
            f"{row['ticker']} | "
            f"FY{row['fiscal_year']} | "
            f"{row['period_start']} to "
            f"{row['period_end']} | "
            f"First disclosed: "
            f"{row['first_filing_date']}"
        )

    print("\nCALENDAR DISCONTINUITY AUDIT")

    if not discontinuities:

        print("No discontinuities detected.")

    else:

        print(
            pd.DataFrame(
                discontinuities
            ).to_string(index=False)
        )

    print("\n53-WEEK FISCAL YEARS")

    print(
        calendar[
            calendar["calendar_type"] == "53_week"
        ][[
            "ticker",
            "fiscal_year",
            "period_start",
            "period_end",
        ]].to_string(index=False)
    )

    print("\nVALIDATION SUMMARY")
    print("Annual candidate reconciliation: PASSED")
    print("Fiscal year uniqueness: PASSED")
    print("Calendar continuity audit: COMPLETED")
    print("Alternative boundaries: PRESERVED")
    print("Financial values modified: 0")
    print("Database records inserted: 0")

    print(
        "\nAnnual fiscal calendar construction: "
        "COMPLETED"
    )


if __name__ == "__main__":
    main()
