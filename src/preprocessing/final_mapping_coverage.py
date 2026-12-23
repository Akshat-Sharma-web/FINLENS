
import hashlib

from collections import Counter, defaultdict

import pandas as pd

from src.preprocessing.flatten_facts import (
    flatten_dataset,
    PROJECT_ROOT,
)

from src.preprocessing.validate_mapping_coverage import (
    load_configuration,
)

from src.preprocessing.verified_mapping import (
    VerifiedMappingEngine,
    VerifiedMappingStatus,
)


START_YEAR = 2015
END_YEAR = 2025

ELIGIBLE_FORMS = {
    "10-K",
    "10-Q",
    "10-K/A",
    "10-Q/A",
}

REPORT_DIR = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
)


def main():

    _, _, lookup = load_configuration()

    engine = VerifiedMappingEngine()

    concepts = pd.read_csv(
        PROJECT_ROOT
        / "config"
        / "financial_concepts.csv",
        keep_default_na=False,
    )

    counters = Counter()
    coverage = defaultdict(Counter)
    accepted_periods = defaultdict(set)
    accepted_years = defaultdict(set)

    companies = set()

    for company, records in flatten_dataset():

        ticker = company["ticker"]

        companies.add(ticker)

        print(f"Assessing {ticker}...")

        for observation in records:

            counters["raw_observations"] += 1

            period_end = observation["period_end"]
            period_start = observation["period_start"]

            if not (
                START_YEAR
                <= period_end.year
                <= END_YEAR
            ):
                continue

            counters["target_observations"] += 1

            key = (
                observation["taxonomy"],
                observation["xbrl_tag"],
            )

            for mapping in lookup.get(key, []):

                counters["candidate_pairs"] += 1

                concept = mapping["concept_code"]

                coverage_key = (
                    ticker,
                    concept,
                )

                if (
                    observation["unit"]
                    != mapping["expected_unit"]
                ):
                    counters["unit_mismatch"] += 1
                    continue

                period_type = (
                    "instant"
                    if period_start is None
                    else "duration"
                )

                if (
                    period_type
                    != mapping["period_type"]
                ):
                    counters["period_mismatch"] += 1
                    continue

                if (
                    observation["form_type"]
                    not in ELIGIBLE_FORMS
                ):
                    counters["ineligible_form"] += 1
                    continue

                if (
                    period_start is not None
                    and period_start > period_end
                ):
                    counters["invalid_chronology"] += 1
                    continue

                if (
                    observation["filing_date"]
                    < period_end
                ):
                    counters["invalid_chronology"] += 1
                    continue

                calculated_hash = hashlib.sha256(
                    observation["source_record"].encode(
                        "utf-8"
                    )
                ).hexdigest()

                if (
                    calculated_hash
                    != observation["source_record_hash"]
                ):
                    raise ValueError(
                        "Source record integrity failure."
                    )

                counters["eligible_pairs"] += 1

                decision = engine.evaluate(
                    concept,
                    observation,
                    as_of=observation["filing_date"],
                )

                status = decision.status.value

                counters[status] += 1

                coverage[coverage_key][status] += 1

                if (
                    decision.status
                    == VerifiedMappingStatus.ACCEPTED_CANDIDATE
                ):

                    if decision.evidence_id:
                        counters[
                            "evidence_backed_candidates"
                        ] += 1

                    else:
                        counters[
                            "direct_candidates"
                        ] += 1

                    accepted_periods[
                        coverage_key
                    ].add(
                        (period_start, period_end)
                    )

                    accepted_years[
                        coverage_key
                    ].add(period_end.year)

    rows = []

    for ticker in sorted(companies):

        for concept in concepts.to_dict("records"):

            code = concept["concept_code"]

            key = (ticker, code)

            counts = coverage[key]

            accepted = counts[
                "accepted_candidate"
            ]

            years = accepted_years[key]

            missing_years = sorted(
                set(
                    range(
                        START_YEAR,
                        END_YEAR + 1,
                    )
                ) - years
            )

            rows.append({
                "ticker": ticker,
                "concept_code": code,
                "statement_type": concept[
                    "statement_type"
                ],
                "period_type": concept[
                    "period_type"
                ],
                "eligible_observations": sum(
                    counts.values()
                ),
                "accepted_candidates": accepted,
                "evidence_required": counts[
                    "evidence_required"
                ],
                "supporting_inputs": counts[
                    "supporting_input"
                ],
                "evidence_rejected": counts[
                    "evidence_rejected"
                ],
                "accepted_reporting_periods": len(
                    accepted_periods[key]
                ),
                "accepted_years": len(years),
                "missing_years": ";".join(
                    map(str, missing_years)
                ),
                "has_accepted_data": accepted > 0,
            })

    report = pd.DataFrame(rows)

    company_summary = (
        report.groupby("ticker")
        .agg(
            total_concepts=(
                "concept_code",
                "count",
            ),
            accepted_concepts=(
                "has_accepted_data",
                "sum",
            ),
            accepted_candidates=(
                "accepted_candidates",
                "sum",
            ),
            evidence_required=(
                "evidence_required",
                "sum",
            ),
        )
        .reset_index()
    )

    company_summary["coverage_pct"] = (
        company_summary["accepted_concepts"]
        / company_summary["total_concepts"]
        * 100
    ).round(2)

    matrix = report.pivot(
        index="concept_code",
        columns="ticker",
        values="accepted_candidates",
    )

    matrix["companies_with_accepted_data"] = (
        matrix.gt(0).sum(axis=1)
    )

    REPORT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    report.to_csv(
        REPORT_DIR / "final_mapping_coverage.csv",
        index=False,
    )

    company_summary.to_csv(
        REPORT_DIR / "final_mapping_company_summary.csv",
        index=False,
    )

    matrix.to_csv(
        REPORT_DIR / "final_mapping_matrix.csv"
    )

    pd.DataFrame(
        sorted(counters.items()),
        columns=["metric", "count"],
    ).to_csv(
        REPORT_DIR / "final_mapping_summary.csv",
        index=False,
    )

    accepted_combinations = int(
        report["has_accepted_data"].sum()
    )

    total_combinations = len(report)

    eligible = counters["eligible_pairs"]

    accepted = counters["accepted_candidate"]

    if eligible == 0:
        raise ValueError(
            "No eligible mapping observations."
        )

    if (
        accepted
        != counters["direct_candidates"]
        + counters["evidence_backed_candidates"]
    ):
        raise ValueError(
            "Accepted candidate reconciliation failed."
        )

    decision_total = sum(
        counters[status.value]
        for status in VerifiedMappingStatus
    )

    if decision_total != eligible:
        raise ValueError(
            "Mapping decision reconciliation failed."
        )

    print("\n" + "=" * 70)
    print("FINAL DATASET-WIDE MAPPING COVERAGE")
    print("=" * 70)

    print(f"Companies: {len(companies)}")
    print(f"Financial concepts: {len(concepts)}")

    print(
        f"Raw observations: "
        f"{counters['raw_observations']:,}"
    )

    print(
        f"Target-period observations: "
        f"{counters['target_observations']:,}"
    )

    print(
        f"Candidate mapping pairs: "
        f"{counters['candidate_pairs']:,}"
    )

    print(f"Eligible mapping pairs: {eligible:,}")

    print("\nMAPPING DECISIONS")

    for status in VerifiedMappingStatus:

        print(
            f"{status.value}: "
            f"{counters[status.value]:,}"
        )

    print("\nACCEPTED CANDIDATE BREAKDOWN")

    print(
        f"Direct candidates: "
        f"{counters['direct_candidates']:,}"
    )

    print(
        f"Evidence-backed candidates: "
        f"{counters['evidence_backed_candidates']:,}"
    )

    print(f"Total accepted candidates: {accepted:,}")

    print(
        f"Candidate acceptance rate: "
        f"{accepted / eligible * 100:.2f}%"
    )

    print("\nCOMPANY-CONCEPT COVERAGE")

    print(
        f"Total company-concept combinations: "
        f"{total_combinations}"
    )

    print(
        f"Combinations with accepted data: "
        f"{accepted_combinations}"
    )

    print(
        f"Combinations without accepted data: "
        f"{total_combinations - accepted_combinations}"
    )

    print(
        f"Accepted concept coverage: "
        f"{accepted_combinations / total_combinations * 100:.2f}%"
    )

    print("\nCOMPANY SUMMARY")

    print(
        company_summary.to_string(index=False)
    )

    print("\nCONCEPT COVERAGE MATRIX")

    print(matrix.to_string())

    print("\nREPORTS GENERATED")
    print("final_mapping_coverage.csv")
    print("final_mapping_company_summary.csv")
    print("final_mapping_matrix.csv")
    print("final_mapping_summary.csv")

    print("\nVALIDATION SUMMARY")
    print("Source record integrity: PASSED")
    print("Mapping decision reconciliation: PASSED")
    print("Accepted candidate reconciliation: PASSED")
    print("New evidence approvals: 0")
    print("Database records inserted: 0")

    print("\nFinal mapping coverage: COMPLETED")


if __name__ == "__main__":
    main()
