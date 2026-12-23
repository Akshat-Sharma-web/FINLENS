
from collections import Counter
from datetime import date, timedelta

import pandas as pd

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT,
)


AUDIT_DIR = (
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

QUARTER_DURATION_TYPES = {
    1: "quarter_duration",
    2: "six_month_duration",
    3: "nine_month_duration",
}


def parse_dates(row, fields):

    result = dict(row)

    for field in fields:

        result[field] = date.fromisoformat(
            str(result[field])
        )

    return result


def discover_boundary(
    periods,
    annual_start,
    annual_end,
    quarter,
):

    duration_type = QUARTER_DURATION_TYPES[
        quarter
    ]

    candidates = [
        row for row in periods
        if row["period_start"] == annual_start
        and row["period_end"] < annual_end
        and row["duration_type"] == duration_type
    ]

    distinct_ends = {
        row["period_end"]
        for row in candidates
    }

    if not candidates:

        return None, "missing_boundary", candidates

    if len(distinct_ends) > 1:

        return None, "ambiguous_boundary", candidates

    selected = min(
        candidates,
        key=lambda row: row["first_filing_date"],
    )

    return selected, "identified", candidates


def main():

    annual_df = pd.read_csv(
        OUTPUT_DIR / "target_annual_calendar.csv",
        dtype={"cik": str},
        keep_default_na=False,
    )

    duration_df = pd.read_csv(
        AUDIT_DIR / "duration_period_inventory.csv",
        dtype={"cik": str},
        keep_default_na=False,
    )

    annual_periods = [
        parse_dates(
            row,
            [
                "period_start",
                "period_end",
                "first_filing_date",
            ],
        )
        for row in annual_df.to_dict("records")
    ]

    duration_periods = [
        parse_dates(
            row,
            [
                "period_start",
                "period_end",
                "first_filing_date",
            ],
        )
        for row in duration_df.to_dict("records")
    ]

    quarter_rows = []
    unresolved_rows = []

    counts = Counter()

    for annual in annual_periods:

        ticker = annual["ticker"]
        cik = annual["cik"]

        fiscal_year = int(
            annual["fiscal_year"]
        )

        annual_start = annual["period_start"]
        annual_end = annual["period_end"]

        periods = [
            row for row in duration_periods
            if row["cik"] == cik
        ]

        boundaries = {}

        for quarter in (1, 2, 3):

            selected, status, candidates = (
                discover_boundary(
                    periods,
                    annual_start,
                    annual_end,
                    quarter,
                )
            )

            if status != "identified":

                unresolved_rows.append({
                    "ticker": ticker,
                    "cik": cik,
                    "fiscal_year": fiscal_year,
                    "fiscal_quarter": quarter,
                    "status": status,
                    "candidate_count": len(
                        candidates
                    ),
                    "candidate_ends": ";".join(
                        sorted({
                            str(row["period_end"])
                            for row in candidates
                        })
                    ),
                })

                counts[status] += 1

                continue

            boundaries[quarter] = selected

        if len(boundaries) != 3:

            counts["unresolved_fiscal_years"] += 1
            continue

        boundaries[4] = {
            "period_end": annual_end,
            "first_filing_date": annual[
                "first_filing_date"
            ],
        }

        year_rows = []

        quarter_start = annual_start

        for quarter in (1, 2, 3, 4):

            boundary = boundaries[quarter]

            quarter_end = boundary[
                "period_end"
            ]

            duration_days = (
                quarter_end - quarter_start
            ).days + 1

            if not 75 <= duration_days <= 105:

                unresolved_rows.append({
                    "ticker": ticker,
                    "cik": cik,
                    "fiscal_year": fiscal_year,
                    "fiscal_quarter": quarter,
                    "status": "invalid_quarter_duration",
                    "candidate_count": 1,
                    "candidate_ends": str(
                        quarter_end
                    ),
                })

                counts[
                    "invalid_quarter_duration"
                ] += 1

                break

            standalone_matches = [
                row for row in periods
                if row["period_start"]
                == quarter_start
                and row["period_end"]
                == quarter_end
                and row["duration_type"]
                == "quarter_duration"
            ]

            boundary_available_from = boundary[
                "first_filing_date"
            ]

            if quarter > 1:

                boundary_available_from = max(
                    boundary_available_from,
                    boundaries[quarter - 1][
                        "first_filing_date"
                    ],
                )

            year_rows.append({
                "ticker": ticker,
                "cik": cik,
                "fiscal_year": fiscal_year,
                "fiscal_quarter": quarter,
                "period_start": quarter_start,
                "period_end": quarter_end,
                "duration_days": duration_days,
                "fiscal_year_start": annual_start,
                "fiscal_year_end": annual_end,
                "cumulative_duration_days": (
                    quarter_end - annual_start
                ).days + 1,
                "boundary_source": (
                    "annual_period"
                    if quarter == 4
                    else QUARTER_DURATION_TYPES[
                        quarter
                    ]
                ),
                "boundary_available_from":
                    boundary_available_from,
                "annual_calendar_available_from":
                    annual["first_filing_date"],
                "standalone_boundary_confirmed":
                    bool(standalone_matches),
                "calendar_status": "provisional",
            })

            quarter_start = (
                quarter_end + timedelta(days=1)
            )

        if len(year_rows) != 4:

            counts["unresolved_fiscal_years"] += 1
            continue

        if year_rows[0]["period_start"] != annual_start:

            raise ValueError(
                "Fiscal year start mismatch."
            )

        if year_rows[-1]["period_end"] != annual_end:

            raise ValueError(
                "Fiscal year end mismatch."
            )

        total_days = sum(
            row["duration_days"]
            for row in year_rows
        )

        expected_days = (
            annual_end - annual_start
        ).days + 1

        if total_days != expected_days:

            raise ValueError(
                "Annual duration reconciliation failed."
            )

        quarter_rows.extend(year_rows)

        counts["resolved_fiscal_years"] += 1

    if not quarter_rows:

        raise ValueError(
            "No complete fiscal calendars generated."
        )

    calendar = pd.DataFrame(
        quarter_rows
    ).sort_values([
        "ticker",
        "fiscal_year",
        "fiscal_quarter",
    ])

    if calendar.duplicated([
        "cik",
        "fiscal_year",
        "fiscal_quarter",
    ]).any():

        raise ValueError(
            "Duplicate fiscal quarter assignments."
        )

    if (
        counts["resolved_fiscal_years"]
        + counts["unresolved_fiscal_years"]
        != len(annual_periods)
    ):

        raise ValueError(
            "Fiscal year reconciliation failed."
        )

    coverage = (
        calendar.groupby("ticker")
        .agg(
            fiscal_years=(
                "fiscal_year",
                "nunique",
            ),
            generated_quarters=(
                "fiscal_quarter",
                "count",
            ),
            standalone_confirmed=(
                "standalone_boundary_confirmed",
                "sum",
            ),
        )
        .reset_index()
    )

    coverage = (
        annual_df[["ticker"]]
        .drop_duplicates()
        .merge(
            coverage,
            on="ticker",
            how="left",
        )
        .fillna(0)
    )

    coverage["expected_quarters"] = 44

    coverage["missing_quarters"] = (
        coverage["expected_quarters"]
        - coverage["generated_quarters"]
    )

    coverage["coverage_pct"] = (
        coverage["generated_quarters"]
        / coverage["expected_quarters"]
        * 100
    ).round(2)

    unresolved_columns = [
        "ticker",
        "cik",
        "fiscal_year",
        "fiscal_quarter",
        "status",
        "candidate_count",
        "candidate_ends",
    ]

    calendar.to_csv(
        OUTPUT_DIR / "quarterly_fiscal_calendar.csv",
        index=False,
    )

    pd.DataFrame(
        unresolved_rows,
        columns=unresolved_columns,
    ).to_csv(
        OUTPUT_DIR / "unresolved_quarter_boundaries.csv",
        index=False,
    )

    coverage.to_csv(
        OUTPUT_DIR / "quarterly_calendar_coverage.csv",
        index=False,
    )

    expected_quarters = len(
        annual_periods
    ) * 4

    print("=" * 70)
    print("QUARTERLY FISCAL CALENDAR CONSTRUCTION")
    print("=" * 70)

    print(
        f"Target fiscal years: "
        f"{len(annual_periods)}"
    )

    print(
        f"Resolved fiscal years: "
        f"{counts['resolved_fiscal_years']}"
    )

    print(
        f"Unresolved fiscal years: "
        f"{counts['unresolved_fiscal_years']}"
    )

    print(
        f"Expected fiscal quarters: "
        f"{expected_quarters}"
    )

    print(
        f"Generated fiscal quarters: "
        f"{len(calendar)}"
    )

    print(
        f"Missing fiscal quarters: "
        f"{expected_quarters - len(calendar)}"
    )

    print(
        f"Quarterly calendar coverage: "
        f"{len(calendar) / expected_quarters * 100:.2f}%"
    )

    print("\nCOMPANY CALENDAR COVERAGE")

    print(
        coverage.to_string(index=False)
    )

    print("\nQUARTER DURATION DISTRIBUTION")

    print(
        calendar["duration_days"]
        .value_counts()
        .sort_index()
        .to_string()
    )

    print("\nUNRESOLVED QUARTER BOUNDARIES")

    if unresolved_rows:

        print(
            pd.DataFrame(
                unresolved_rows
            ).to_string(index=False)
        )

    else:

        print("No unresolved quarter boundaries.")

    print("\nFY2025 FISCAL QUARTER CALENDARS")

    print(
        calendar[
            calendar["fiscal_year"] == 2025
        ][[
            "ticker",
            "fiscal_quarter",
            "period_start",
            "period_end",
            "duration_days",
            "standalone_boundary_confirmed",
        ]].to_string(index=False)
    )

    print("\nVALIDATION SUMMARY")
    print("Fiscal quarter uniqueness: PASSED")
    print("Within-year quarter continuity: PASSED")
    print("Annual duration reconciliation: PASSED")
    print("Unresolved boundaries: PRESERVED")
    print("Financial values modified: 0")
    print("Database records inserted: 0")

    print(
        "\nQuarterly fiscal calendar construction: "
        "COMPLETED"
    )


if __name__ == "__main__":
    main()
