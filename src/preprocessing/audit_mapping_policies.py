
from collections import Counter

import pandas as pd

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT,
    flatten_dataset,
)

from src.preprocessing.validate_mapping_coverage import (
    load_configuration,
    START_YEAR,
    END_YEAR,
    ELIGIBLE_FORMS,
)

from src.preprocessing.mapping_policy import (
    MappingPolicyEngine,
    MappingStatus,
)


REPORT_DIR = PROJECT_ROOT / "reports" / "data_quality"

OUTPUT_PATH = REPORT_DIR / "mapping_policy_audit.csv"
SUMMARY_PATH = REPORT_DIR / "mapping_policy_summary.csv"
COMPANY_PATH = REPORT_DIR / "mapping_policy_company_summary.csv"


def audit_mapping_policies():
    concepts, mappings, lookup = load_configuration()

    engine = MappingPolicyEngine()

    counts = Counter()

    raw_count = 0
    candidate_count = 0
    eligible_count = 0

    rejection_counts = Counter()

    for company, records in flatten_dataset():

        ticker = company["ticker"]

        print(
            f"Inspecting {ticker}: "
            f"{len(records):,} records"
        )

        raw_count += len(records)

        for record in records:

            end = record["period_end"]
            start = record["period_start"]

            if not START_YEAR <= end.year <= END_YEAR:
                continue

            key = (
                record["taxonomy"],
                record["xbrl_tag"],
            )

            for mapping in lookup.get(key, []):

                candidate_count += 1

                if record["unit"] != mapping["expected_unit"]:
                    rejection_counts["unit_mismatch"] += 1
                    continue

                actual_period_type = (
                    "instant" if start is None else "duration"
                )

                if actual_period_type != mapping["period_type"]:
                    rejection_counts["period_type_mismatch"] += 1
                    continue

                if record["form_type"] not in ELIGIBLE_FORMS:
                    rejection_counts["ineligible_form"] += 1
                    continue

                if (
                    record["filing_date"] < end
                    or (start is not None and start > end)
                ):
                    rejection_counts["invalid_chronology"] += 1
                    continue

                eligible_count += 1

                decision = engine.evaluate(
                    mapping["concept_code"],
                    record["taxonomy"],
                    record["xbrl_tag"],
                    scope_verified=False,
                )

                audit_key = (
                    ticker,
                    mapping["concept_code"],
                    record["taxonomy"],
                    record["xbrl_tag"],
                    decision.policy_code,
                    decision.status.value,
                )

                counts[audit_key] += 1

    rows = []

    for key, count in sorted(counts.items()):

        (
            ticker,
            concept,
            taxonomy,
            tag,
            policy,
            status,
        ) = key

        rows.append({
            "ticker": ticker,
            "concept_code": concept,
            "taxonomy": taxonomy,
            "xbrl_tag": tag,
            "policy_code": policy,
            "decision_status": status,
            "observation_count": count,
        })

    audit = pd.DataFrame(rows)

    if audit.empty:
        raise ValueError("No eligible mapping observations.")

    if audit["observation_count"].sum() != eligible_count:
        raise ValueError("Policy audit count mismatch.")

    if (
        eligible_count + sum(rejection_counts.values())
        != candidate_count
    ):
        raise ValueError("Candidate reconciliation failed.")

    summary = (
        audit.groupby(
            ["policy_code", "decision_status"],
            as_index=False,
        )["observation_count"]
        .sum()
    )

    company_summary = audit.pivot_table(
        index="ticker",
        columns="policy_code",
        values="observation_count",
        aggfunc="sum",
        fill_value=0,
    )

    company_summary = company_summary.reindex(
        columns=[
            "direct",
            "conditional",
            "component",
            "excluded",
            "unknown",
        ],
        fill_value=0,
    )

    company_summary["total"] = (
        company_summary.sum(axis=1)
    )

    accepted = int(
        audit.loc[
            audit["decision_status"]
            == MappingStatus.ACCEPTED_CANDIDATE.value,
            "observation_count",
        ].sum()
    )

    scope_required = int(
        audit.loc[
            audit["decision_status"]
            == MappingStatus.SCOPE_VERIFICATION_REQUIRED.value,
            "observation_count",
        ].sum()
    )

    supporting_accepted = int(
        audit.loc[
            audit["decision_status"]
            == MappingStatus.SUPPORTING_INPUT.value,
            "observation_count",
        ].sum()
    )

    if supporting_accepted != 0:
        raise AssertionError(
            "Unverified supporting input accepted."
        )

    invalid_acceptance = audit[
        (
            audit["decision_status"]
            == MappingStatus.ACCEPTED_CANDIDATE.value
        )
        & (audit["policy_code"] != "direct")
    ]

    if not invalid_acceptance.empty:
        raise AssertionError(
            "Unauthorized automatic mapping acceptance."
        )

    if audit["policy_code"].eq("unknown").any():
        raise AssertionError(
            "Eligible observation has an unknown mapping policy."
        )

    REPORT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    audit.to_csv(OUTPUT_PATH, index=False)
    summary.to_csv(SUMMARY_PATH, index=False)
    company_summary.to_csv(COMPANY_PATH)

    print("\n" + "=" * 75)
    print("MAPPING POLICY DISTRIBUTION")
    print("=" * 75)

    print(summary.to_string(index=False))

    print("\n" + "=" * 75)
    print("COMPANY-LEVEL POLICY DISTRIBUTION")
    print("=" * 75)

    print(company_summary.to_string())

    print("\n" + "=" * 75)
    print("VALIDATION SUMMARY")
    print("=" * 75)

    print(f"Configured financial concepts: {len(concepts)}")
    print(f"Configured mappings: {len(mappings)}")
    print(f"Raw observations inspected: {raw_count:,}")
    print(f"Candidate observations: {candidate_count:,}")
    print(f"Eligible observations: {eligible_count:,}")

    print(
        "Ineligible observations:",
        f"{sum(rejection_counts.values()):,}",
    )

    print(
        "Automatically accepted candidates:",
        f"{accepted:,}",
    )

    print(
        "Observations requiring scope verification:",
        f"{scope_required:,}",
    )

    print(
        "Verified supporting inputs:",
        supporting_accepted,
    )

    print(
        "Other blocked observations:",
        eligible_count - accepted - scope_required
        - supporting_accepted,
    )

    print(
        "Automatic candidate acceptance rate:",
        f"{accepted / eligible_count * 100:.2f}%",
    )

    print("Unauthorized automatic acceptances: 0")
    print("Unknown mapping policies: 0")
    print("Raw files modified: 0")
    print("SEC API requests made: 0")
    print("Database records inserted: 0")

    print("\nReports generated:")

    for path in [
        OUTPUT_PATH,
        SUMMARY_PATH,
        COMPANY_PATH,
    ]:
        print(path)

    print("\nIntegrated mapping policy audit: COMPLETED")


if __name__ == "__main__":
    audit_mapping_policies()
