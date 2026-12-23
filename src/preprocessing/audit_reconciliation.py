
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


ELIGIBLE_FORMS = {
    "10-K",
    "10-Q",
    "10-K/A",
    "10-Q/A",
}


def main():

    _, _, lookup = load_configuration()

    engine = VerifiedMappingEngine()

    groups = defaultdict(list)
    counts = Counter()

    for company, records in flatten_dataset():

        print(f"Processing {company['ticker']}...")

        for observation in records:

            start = observation["period_start"]
            end = observation["period_end"]
            filed = observation["filing_date"]

            if not 2015 <= end.year <= 2025:
                continue

            if observation["form_type"] not in ELIGIBLE_FORMS:
                continue

            if filed < end:
                continue

            if start is not None and start > end:
                continue

            period_type = (
                "instant" if start is None
                else "duration"
            )

            lookup_key = (
                observation["taxonomy"],
                observation["xbrl_tag"],
            )

            for mapping in lookup.get(lookup_key, []):

                if (
                    observation["unit"]
                    != mapping["expected_unit"]
                ):
                    continue

                if period_type != mapping["period_type"]:
                    continue

                concept = mapping["concept_code"]

                decision = engine.evaluate(
                    concept,
                    observation,
                    as_of=filed,
                )

                if (
                    decision.status
                    != VerifiedMappingStatus.ACCEPTED_CANDIDATE
                ):
                    continue

                key = (
                    observation["cik"],
                    concept,
                    observation["unit"],
                    start,
                    end,
                )

                groups[key].append({
                    **observation,
                    "concept_code": concept,
                    "mapping_priority": int(
                        mapping["priority"]
                    ),
                    "standardized_candidate_value": (
                        observation["reported_value"]
                        * int(mapping["sign_multiplier"])
                    ),
                    "evidence_id": decision.evidence_id,
                })

                counts["accepted_candidates"] += 1

    rows = []
    conflict_rows = []

    for key, observations in groups.items():

        cik, concept, unit, start, end = key

        values = {
            row["standardized_candidate_value"]
            for row in observations
        }

        filing_dates = {
            row["filing_date"]
            for row in observations
        }

        accessions = {
            row["accession_number"]
            for row in observations
        }

        tags = {
            row["xbrl_tag"]
            for row in observations
        }

        by_filing_date = defaultdict(set)

        for row in observations:

            by_filing_date[
                row["filing_date"]
            ].add(
                row["standardized_candidate_value"]
            )

        same_day_conflict = any(
            len(day_values) > 1
            for day_values in by_filing_date.values()
        )

        if len(observations) == 1:
            classification = "single_observation"

        elif len(values) == 1:
            classification = "repeated_consistent"

        else:
            classification = "conflicting_values"

        counts[classification] += 1

        if same_day_conflict:
            counts["same_day_conflict"] += 1

        if len(tags) > 1:
            counts["multiple_tag_groups"] += 1

        summary = {
            "ticker": observations[0]["ticker"],
            "cik": cik,
            "concept_code": concept,
            "unit": unit,
            "period_start": start,
            "period_end": end,
            "observation_count": len(observations),
            "distinct_values": len(values),
            "distinct_filing_dates": len(filing_dates),
            "distinct_accessions": len(accessions),
            "distinct_tags": len(tags),
            "first_filing_date": min(filing_dates),
            "last_filing_date": max(filing_dates),
            "same_day_conflict": same_day_conflict,
            "classification": classification,
        }

        rows.append(summary)

        if classification == "conflicting_values":

            for row in observations:

                conflict_rows.append({
                    "ticker": row["ticker"],
                    "cik": cik,
                    "concept_code": concept,
                    "period_start": start,
                    "period_end": end,
                    "unit": unit,
                    "reported_value": str(
                        row["reported_value"]
                    ),
                    "candidate_value": str(
                        row["standardized_candidate_value"]
                    ),
                    "xbrl_tag": row["xbrl_tag"],
                    "filing_date": row["filing_date"],
                    "form_type": row["form_type"],
                    "accession_number": row[
                        "accession_number"
                    ],
                    "mapping_priority": row[
                        "mapping_priority"
                    ],
                    "source_record_hash": row[
                        "source_record_hash"
                    ],
                    "source_file_hash": row[
                        "source_file_hash"
                    ],
                })

    report = pd.DataFrame(rows)

    if report.empty:
        raise ValueError("No accepted reporting groups.")

    total_groups = len(groups)

    if sum(
        len(items) for items in groups.values()
    ) != counts["accepted_candidates"]:
        raise ValueError("Candidate reconciliation failed.")

    if sum(
        counts[status]
        for status in (
            "single_observation",
            "repeated_consistent",
            "conflicting_values",
        )
    ) != total_groups:
        raise ValueError("Group reconciliation failed.")

    company_summary = pd.crosstab(
        report["ticker"],
        report["classification"],
    )

    company_summary["total_groups"] = (
        company_summary.sum(axis=1)
    )

    concept_summary = pd.crosstab(
        report["concept_code"],
        report["classification"],
    )

    concept_summary["total_groups"] = (
        concept_summary.sum(axis=1)
    )

    report_dir = (
        PROJECT_ROOT
        / "reports"
        / "data_quality"
        / "reconciliation"
    )

    report_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    report.to_csv(
        report_dir / "reporting_period_groups.csv",
        index=False,
    )

    pd.DataFrame(conflict_rows).to_csv(
        report_dir / "conflicting_observations.csv",
        index=False,
    )

    company_summary.to_csv(
        report_dir / "company_reconciliation_summary.csv"
    )

    concept_summary.to_csv(
        report_dir / "concept_reconciliation_summary.csv"
    )

    print("\n" + "=" * 70)
    print("FINANCIAL OBSERVATION RECONCILIATION AUDIT")
    print("=" * 70)

    print(
        f"Accepted candidates: "
        f"{counts['accepted_candidates']:,}"
    )

    print(f"Unique reporting groups: {total_groups:,}")

    print(
        f"Repeated observation excess: "
        f"{counts['accepted_candidates'] - total_groups:,}"
    )

    print("\nREPORTING GROUP CLASSIFICATION")

    for status in (
        "single_observation",
        "repeated_consistent",
        "conflicting_values",
    ):
        print(
            f"{status}: {counts[status]:,}"
        )

    print(
        f"Same-day conflict groups: "
        f"{counts['same_day_conflict']:,}"
    )

    print(
        f"Multiple-tag groups: "
        f"{counts['multiple_tag_groups']:,}"
    )

    print("\nCOMPANY RECONCILIATION SUMMARY")
    print(company_summary.to_string())

    print("\nCONCEPT RECONCILIATION SUMMARY")
    print(concept_summary.to_string())

    print("\nREPORTS GENERATED")

    for filename in (
        "reporting_period_groups.csv",
        "conflicting_observations.csv",
        "company_reconciliation_summary.csv",
        "concept_reconciliation_summary.csv",
    ):
        print(report_dir / filename)

    print("\nVALIDATION SUMMARY")
    print("Candidate reconciliation: PASSED")
    print("Group reconciliation: PASSED")
    print("Financial values modified: 0")
    print("Database records inserted: 0")
    print("New evidence approvals: 0")

    print("\nReconciliation audit: COMPLETED")


if __name__ == "__main__":
    main()
