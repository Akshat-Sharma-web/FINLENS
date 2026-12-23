
from collections import defaultdict
from datetime import date

import pandas as pd

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT,
    flatten_dataset,
)

from src.preprocessing.validate_mapping_coverage import (
    load_configuration,
)

from src.preprocessing.verified_mapping import (
    VerifiedMappingEngine,
)

from src.preprocessing.align_financial_periods import (
    load_calendar,
    build_period_index,
)


CRITICAL_CONCEPTS = {
    "revenue",
    "cost_of_revenue",
    "cash_and_equivalents",
    "short_term_investments",
    "accounts_receivable",
    "accounts_payable",
    "short_term_debt",
    "long_term_debt",
    "interest_expense",
    "net_income",
    "total_liabilities",
    "stockholders_equity",
    "gross_profit",
}

ELIGIBLE_FORMS = {
    "10-K",
    "10-Q",
    "10-K/A",
    "10-Q/A",
}

OUTPUT_DIR = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "critical_coverage"
)


def main():

    _, _, lookup = load_configuration()

    engine = VerifiedMappingEngine()

    calendar = load_calendar()
    period_index = build_period_index(calendar)

    candidates = defaultdict(set)
    details = defaultdict(list)

    for company, observations in flatten_dataset():

        print(f"Inspecting {company['ticker']}...")

        for row in observations:

            start = row["period_start"]
            end = row["period_end"]
            filed = row["filing_date"]

            if not 2014 <= end.year <= 2026:
                continue

            if row["form_type"] not in ELIGIBLE_FORMS:
                continue

            if filed < end:
                continue

            if start is not None and start > end:
                continue

            matches = period_index.get(
                (row["cik"], start, end),
                [],
            )

            if not matches:
                continue

            period_type = (
                "instant"
                if start is None
                else "duration"
            )

            mappings = lookup.get(
                (row["taxonomy"], row["xbrl_tag"]),
                [],
            )

            for mapping in mappings:

                concept = mapping["concept_code"]

                if concept not in CRITICAL_CONCEPTS:
                    continue

                if row["unit"] != mapping["expected_unit"]:
                    continue

                if period_type != mapping["period_type"]:
                    continue

                decision = engine.evaluate(
                    concept,
                    row,
                    as_of=filed,
                )

                for match in matches:

                    role = match["alignment_type"]

                    if role == "opening_balance":
                        continue

                    key = (
                        row["ticker"],
                        row["cik"],
                        concept,
                        row["xbrl_tag"],
                        decision.status.value,
                        role,
                    )

                    period_key = (
                        match["fiscal_year"],
                        match["fiscal_quarter"],
                    )

                    candidates[key].add(period_key)

                    details[key].append({
                        "fiscal_year": period_key[0],
                        "fiscal_quarter": period_key[1],
                        "period_start": start,
                        "period_end": end,
                        "filing_date": filed,
                        "accession_number":
                            row["accession_number"],
                        "source_record_hash":
                            row["source_record_hash"],
                        "reported_value":
                            str(row["reported_value"]),
                    })

    summary_rows = []
    evidence_rows = []

    for key, periods in candidates.items():

        ticker, cik, concept, tag, status, role = key

        records = details[key]

        metadata = {
            "ticker": ticker,
            "cik": cik,
            "concept_code": concept,
            "xbrl_tag": tag,
            "mapping_status": status,
            "alignment_type": role,
        }

        summary_rows.append({
            **metadata,
            "candidate_quarters": len(periods),
            "raw_observations": len(records),
            "candidate_coverage_pct":
                round(len(periods) / 44 * 100, 2),
            "first_filing_date": min(
                row["filing_date"]
                for row in records
            ),
            "last_filing_date": max(
                row["filing_date"]
                for row in records
            ),
        })

        for record in records:

            evidence_rows.append({
                **metadata,
                **record,
            })

    if not summary_rows:
        raise ValueError(
            "No critical concept candidates found."
        )

    report = pd.DataFrame(summary_rows)

    report = report.sort_values(
        [
            "concept_code",
            "ticker",
            "candidate_quarters",
        ],
        ascending=[True, True, False],
    )

    pending = report[
        report["mapping_status"]
        == "evidence_required"
    ].copy()

    # Count distinct company-quarter combinations.
    # Do not add overlapping tag or role coverage.

    potential = defaultdict(set)

    for key, periods in candidates.items():

        ticker, cik, concept, tag, status, role = key

        if status != "evidence_required":
            continue

        for year, quarter in periods:

            potential[concept].add(
                (cik, year, quarter)
            )

    opportunity = pd.DataFrame([
        {
            "concept_code": concept,
            "quarters_with_pending_candidates":
                len(potential[concept]),
            "target_quarters": len(calendar),
            "candidate_coverage_pct": round(
                len(potential[concept])
                / len(calendar) * 100,
                2,
            ),
        }
        for concept in sorted(CRITICAL_CONCEPTS)
    ])

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    report.to_csv(
        OUTPUT_DIR / "critical_mapping_candidates.csv",
        index=False,
    )

    pending.to_csv(
        OUTPUT_DIR / "pending_mapping_candidates.csv",
        index=False,
    )

    opportunity.to_csv(
        OUTPUT_DIR / "recovery_opportunities.csv",
        index=False,
    )

    pd.DataFrame(evidence_rows).to_csv(
        OUTPUT_DIR / "critical_evidence_worklist.csv",
        index=False,
    )

    print("\n" + "=" * 70)
    print("CRITICAL FINANCIAL CONCEPT RECOVERY AUDIT")
    print("=" * 70)

    print(f"Critical concepts: {len(CRITICAL_CONCEPTS)}")
    print(f"Target fiscal quarters: {len(calendar)}")
    print(f"Candidate mapping groups: {len(report)}")
    print(f"Pending mapping groups: {len(pending)}")

    print("\nRECOVERY OPPORTUNITIES")

    print(
        opportunity.to_string(index=False)
    )

    print("\nPRIORITY REVENUE, CASH AND DEBT CANDIDATES")

    priority = pending[
        pending["concept_code"].isin({
            "revenue",
            "cash_and_equivalents",
            "short_term_debt",
            "long_term_debt",
        })
    ]

    print(
        priority[[
            "ticker",
            "concept_code",
            "xbrl_tag",
            "alignment_type",
            "candidate_quarters",
            "raw_observations",
        ]].to_string(index=False)
    )

    print("\nREPORTS GENERATED")

    for filename in (
        "critical_mapping_candidates.csv",
        "pending_mapping_candidates.csv",
        "recovery_opportunities.csv",
        "critical_evidence_worklist.csv",
    ):

        print(OUTPUT_DIR / filename)

    print("\nVALIDATION SUMMARY")
    print("Exact fiscal period matching: COMPLETED")
    print("Mapping policy enforcement: COMPLETED")
    print("New evidence approvals: 0")
    print("Financial values modified: 0")
    print("Database records inserted: 0")

    print("\nCritical coverage audit: COMPLETED")


if __name__ == "__main__":
    main()
