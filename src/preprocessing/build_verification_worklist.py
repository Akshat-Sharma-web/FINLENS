
from collections import Counter

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


INPUT_PATH = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "critical_coverage"
    / "critical_evidence_worklist.csv"
)

OUTPUT_DIR = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "mapping_verification"
)

PRIORITY_CONCEPTS = {
    "revenue": 1,
    "cash_and_equivalents": 2,
    "cost_of_revenue": 3,
    "long_term_debt": 4,
    "short_term_debt": 5,
    "interest_expense": 6,
    "accounts_receivable": 7,
    "accounts_payable": 8,
    "short_term_investments": 9,
}


def build_filing_url(cik, accession):

    numeric_cik = str(int(cik))

    accession_directory = accession.replace(
        "-", ""
    )

    return (
        "https://www.sec.gov/Archives/edgar/data/"
        f"{numeric_cik}/"
        f"{accession_directory}/"
        f"{accession}-index.html"
    )


def main():

    data = pd.read_csv(
        INPUT_PATH,
        dtype=str,
        keep_default_na=False,
    )

    pending = data[
        (data["mapping_status"] == "evidence_required")
        & data["concept_code"].isin(
            PRIORITY_CONCEPTS
        )
    ].copy()

    if pending.empty:

        raise ValueError(
            "No pending priority observations found."
        )

    pending["fiscal_year"] = (
        pending["fiscal_year"].astype(int)
    )

    pending["fiscal_quarter"] = (
        pending["fiscal_quarter"].astype(int)
    )

    pending["priority"] = (
        pending["concept_code"].map(
            PRIORITY_CONCEPTS
        )
    )

    pending = pending.sort_values([
        "filing_date",
        "accession_number",
        "source_record_hash",
    ])

    group_fields = [
        "ticker",
        "cik",
        "concept_code",
        "xbrl_tag",
        "alignment_type",
    ]

    worklist = []
    group_summary = []

    for key, group in pending.groupby(
        group_fields
    ):

        ticker, cik, concept, tag, role = key

        # Retain the earliest observed disclosure
        # for each exact financial reporting period.

        periods = group.drop_duplicates([
            "period_start",
            "period_end",
        ]).sort_values([
            "period_end",
            "filing_date",
        ])

        positions = {
            0: "earliest_period",
            len(periods) // 2: "middle_period",
            len(periods) - 1: "latest_period",
        }

        group_summary.append({
            "ticker": ticker,
            "cik": cik,
            "concept_code": concept,
            "xbrl_tag": tag,
            "alignment_type": role,
            "priority": PRIORITY_CONCEPTS[concept],
            "unique_reporting_periods": len(periods),
            "pending_observations": len(group),
            "first_period_end": (
                periods["period_end"].min()
            ),
            "last_period_end": (
                periods["period_end"].max()
            ),
            "representative_samples": len(positions),
        })

        for position, sample_type in positions.items():

            row = periods.iloc[position].to_dict()

            worklist.append({
                **row,
                "sample_type": sample_type,
                "filing_index_url": build_filing_url(
                    cik,
                    row["accession_number"],
                ),
                "verification_status": "pending",
                "verification_notes": "",
            })

    report = pd.DataFrame(worklist)

    report = report.sort_values([
        "priority",
        "ticker",
        "xbrl_tag",
        "period_end",
        "alignment_type",
    ]).reset_index(drop=True)

    report.insert(
        0,
        "review_id",
        [
            f"RV{i:05d}"
            for i in range(1, len(report) + 1)
        ],
    )

    filing_fields = [
        "cik",
        "accession_number",
    ]

    filings = (
        report.groupby(filing_fields)
        .agg(
            ticker=("ticker", "first"),
            priority=("priority", "min"),
            filing_date=("filing_date", "first"),
            filing_index_url=(
                "filing_index_url", "first"
            ),
            representative_observations=(
                "review_id", "count"
            ),
            concepts=(
                "concept_code",
                lambda values: ";".join(
                    sorted(set(values))
                ),
            ),
        )
        .reset_index()
        .sort_values(
            [
                "priority",
                "representative_observations",
                "ticker",
            ],
            ascending=[True, False, True],
        )
    )

    summary = pd.DataFrame(group_summary)

    concept_summary = (
        report.groupby("concept_code")
        .agg(
            representative_observations=(
                "review_id", "count"
            ),
            companies=("cik", "nunique"),
        )
        .reset_index()
    )

    concept_summary["priority"] = (
        concept_summary["concept_code"].map(
            PRIORITY_CONCEPTS
        )
    )

    concept_summary = concept_summary.sort_values(
        "priority"
    )

    revenue = report[
        report["concept_code"] == "revenue"
    ]

    revenue_filings = revenue.drop_duplicates(
        filing_fields
    )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    datasets = {
        "representative_verification_worklist.csv":
            report,
        "mapping_group_summary.csv":
            summary,
        "prioritized_filing_worklist.csv":
            filings,
        "verification_concept_summary.csv":
            concept_summary,
        "revenue_verification_worklist.csv":
            revenue,
    }

    for filename, dataframe in datasets.items():

        dataframe.to_csv(
            OUTPUT_DIR / filename,
            index=False,
        )

    print("=" * 70)
    print("REPRESENTATIVE FILING VERIFICATION WORKLIST")
    print("=" * 70)

    print(
        f"Pending observation rows: "
        f"{len(pending):,}"
    )

    print(
        f"Mapping groups: "
        f"{len(summary):,}"
    )

    print(
        f"Representative observations: "
        f"{len(report):,}"
    )

    print(
        f"Unique filings requiring review: "
        f"{len(filings):,}"
    )

    print(
        f"Revenue representative observations: "
        f"{len(revenue):,}"
    )

    print(
        f"Unique revenue filings: "
        f"{len(revenue_filings):,}"
    )

    print("\nCONCEPT VERIFICATION SUMMARY")

    print(
        concept_summary.to_string(index=False)
    )

    print("\nFIRST 15 PRIORITY FILINGS")

    print(
        filings[[
            "ticker",
            "accession_number",
            "filing_date",
            "priority",
            "representative_observations",
            "concepts",
        ]].head(15).to_string(index=False)
    )

    print("\nREPORTS GENERATED")

    for filename in datasets:

        print(OUTPUT_DIR / filename)

    print("\nVALIDATION SUMMARY")
    print("Representative sampling: COMPLETED")
    print("Filing worklist deduplication: COMPLETED")
    print("Network requests: 0")
    print("Mapping policies modified: 0")
    print("Evidence approvals: 0")
    print("Database records inserted: 0")

    print(
        "\nRepresentative verification worklist: "
        "COMPLETED"
    )


if __name__ == "__main__":
    main()
