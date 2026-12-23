
import argparse

from collections import Counter, defaultdict
from datetime import timedelta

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

from src.preprocessing.provisional_recovery import (
    ProvisionalRecoveryEngine,
)

from src.preprocessing.point_in_time import (
    PointInTimeSelector,
    SelectionMode,
    SelectionStatus,
)


ELIGIBLE_FORMS = {
    "10-K",
    "10-Q",
    "10-K/A",
    "10-Q/A",
}

OUTPUT_DIR = (
    PROJECT_ROOT
    / "data/processed/financial_versions"
)

PROVISIONAL_OUTPUT_DIR = (
    PROJECT_ROOT
    / "data/processed/financial_versions_provisional"
)


def collect_candidates(
    provisional=False,
    audit=None,
):

    _, _, lookup = load_configuration()

    engine = VerifiedMappingEngine()

    recovery = (
        ProvisionalRecoveryEngine()
        if provisional
        else None
    )

    groups = defaultdict(list)

    if audit is None:
        audit = Counter()

    for company, records in flatten_dataset():

        print(f"Processing {company['ticker']}...")

        for observation in records:

            start = observation["period_start"]
            end = observation["period_end"]
            filed = observation["filing_date"]

            if not 2014 <= end.year <= 2026:
                continue

            if observation["form_type"] not in ELIGIBLE_FORMS:
                continue

            if filed < end:
                continue

            if start is not None and start > end:
                continue

            period_type = (
                "instant"
                if start is None
                else "duration"
            )

            lookup_key = (
                observation["taxonomy"],
                observation["xbrl_tag"],
            )

            for mapping in lookup.get(
                lookup_key, []
            ):

                if (
                    observation["unit"]
                    != mapping["expected_unit"]
                ):
                    continue

                if (
                    period_type
                    != mapping["period_type"]
                ):
                    continue

                concept = mapping["concept_code"]

                decision = engine.evaluate(
                    concept,
                    observation,
                    as_of=filed,
                )

                recovery_rule_id = None

                if (
                    decision.status
                    == VerifiedMappingStatus.ACCEPTED_CANDIDATE
                ):

                    evidence_level = (
                        "individual_evidence"
                        if decision.evidence_id
                        else "direct_mapping_policy"
                    )

                    mapping_status = "strict_accepted"

                elif (
                    recovery is not None
                    and decision.status.value
                    == "evidence_required"
                ):

                    recovery_decision = recovery.evaluate(
                        concept,
                        observation,
                    )

                    if not recovery_decision.is_provisional:

                        audit[
                            recovery_decision.status
                        ] += 1

                        continue

                    mapping_status = "provisional_candidate"

                    evidence_level = (
                        recovery_decision.evidence_level
                    )

                    recovery_rule_id = (
                        recovery_decision.rule_id
                    )

                else:
                    continue

                candidate = {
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

                    "policy_code": decision.policy_code,

                    "mapping_status": mapping_status,

                    "evidence_level": evidence_level,

                    "recovery_rule_id": recovery_rule_id,

                    "individually_verified": bool(
                        decision.evidence_id
                        and mapping_status
                        == "strict_accepted"
                    ),
                }

                key = PointInTimeSelector.group_key(
                    candidate
                )

                groups[key].append(candidate)

                audit[mapping_status] += 1

    return groups


def serialize_observation(observation):

    return {
        "ticker": observation["ticker"],
        "cik": observation["cik"],
        "concept_code": observation["concept_code"],
        "taxonomy": observation["taxonomy"],
        "xbrl_tag": observation["xbrl_tag"],
        "unit": observation["unit"],
        "period_start": observation["period_start"],
        "period_end": observation["period_end"],

        "reported_value": str(
            observation["reported_value"]
        ),

        "standardized_value": str(
            observation["standardized_candidate_value"]
        ),

        "filing_date": observation["filing_date"],
        "accession_number": observation["accession_number"],
        "form_type": observation["form_type"],

        "reported_fiscal_year": observation[
            "reported_fiscal_year"
        ],

        "reported_fiscal_period": observation[
            "reported_fiscal_period"
        ],

        "mapping_priority": observation[
            "mapping_priority"
        ],

        "policy_code": observation["policy_code"],
        "evidence_id": observation["evidence_id"],

        "source_record_hash": observation[
            "source_record_hash"
        ],

        "source_file_hash": observation[
            "source_file_hash"
        ],

        "mapping_status": observation.get(
            "mapping_status",
            "strict_accepted",
        ),

        "evidence_level": observation.get(
            "evidence_level",
            "",
        ),

        "recovery_rule_id": observation.get(
            "recovery_rule_id"
        ),

        "individually_verified": observation.get(
            "individually_verified",
            False,
        ),
    }


def prepare_selection(
    observations,
    mode,
    as_of=None,
    provisional=False,
):

    if not provisional:

        return observations, None

    eligible = [
        observation
        for observation in observations
        if (
            as_of is None
            or observation["filing_date"] <= as_of
        )
    ]

    if not eligible:

        return eligible, None

    strict = [
        observation
        for observation in eligible
        if observation["mapping_status"]
        == "strict_accepted"
    ]

    if strict:

        # Preserve strict evidence precedence.
        return strict, None

    dates = [
        observation["filing_date"]
        for observation in eligible
    ]

    selected_date = (
        min(dates)
        if mode == SelectionMode.ORIGINAL
        else max(dates)
    )

    current = [
        observation
        for observation in eligible
        if observation["filing_date"]
        == selected_date
    ]

    values = {
        observation["standardized_candidate_value"]
        for observation in current
    }

    tags = {
        observation["xbrl_tag"]
        for observation in current
    }

    if len(values) > 1:

        reason = (
            "Conflicting provisional values "
            f"on {selected_date}; "
            f"tags={sorted(tags)}; "
            f"values={sorted(map(str, values))}"
        )

        return current, reason

    return current, None


def select_observation(
    observations,
    selector,
    mode,
    as_of=None,
    provisional=False,
):

    candidates, conflict = prepare_selection(
        observations,
        mode,
        as_of=as_of,
        provisional=provisional,
    )

    if conflict:

        return (
            None,
            "ambiguous",
            conflict,
        )

    result = selector.select(
        candidates,
        mode=mode,
        as_of=as_of,
    )

    return (
        result.observation,
        result.status.value,
        result.reason,
    )


def generate_versions(
    observations,
    selector,
    provisional=False,
):

    dates = sorted({
        observation["filing_date"]
        for observation in observations
    })

    versions = []

    previous_signature = None

    for filing_date in dates:

        observation, status, reason = (
            select_observation(
                observations,
                selector,
                mode=SelectionMode.AS_OF,
                as_of=filing_date,
                provisional=provisional,
            )
        )

        current_value = (
            observation[
                "standardized_candidate_value"
            ]
            if observation is not None
            else None
        )

        signature = (
            status,
            current_value,
        )

        if provisional:

            signature += (
                observation.get("mapping_status")
                if observation else None,

                observation.get("evidence_level")
                if observation else None,

                observation.get("recovery_rule_id")
                if observation else None,

                observation.get("evidence_id")
                if observation else None,
            )

        if signature == previous_signature:
            continue

        if versions:

            versions[-1]["available_until"] = (
                filing_date - timedelta(days=1)
            )

        if (
            status == SelectionStatus.SELECTED.value
            and observation is not None
        ):

            row = serialize_observation(
                observation
            )

        else:

            base = observations[0]

            row = {
                "ticker": base["ticker"],
                "cik": base["cik"],
                "concept_code": base["concept_code"],
                "unit": base["unit"],
                "period_start": base["period_start"],
                "period_end": base["period_end"],
                "standardized_value": None,
                "mapping_status": "unresolved",
                "evidence_level": "none",
                "individually_verified": False,
            }

        row.update({
            "version_number": len(versions) + 1,
            "available_from": filing_date,
            "available_until": None,
            "selection_status": status,
            "selection_reason": reason,
        })

        versions.append(row)

        previous_signature = signature

    return versions


def validate_versions(key, versions):

    if not versions:

        raise ValueError(
            "Reporting group has no versions."
        )

    for index, version in enumerate(versions):

        if version["version_number"] != index + 1:

            raise ValueError(
                "Invalid version numbering."
            )

        if index > 0:

            previous = versions[index - 1]

            expected_start = (
                previous["available_until"]
                + timedelta(days=1)
            )

            if (
                version["available_from"]
                != expected_start
            ):

                raise ValueError(
                    "Version availability interval failure."
                )

        if version["available_from"] < key[4]:

            raise ValueError(
                "Version available before period end."
            )

        if (
            version.get("mapping_status")
            == "provisional_candidate"
        ):

            if version.get("individually_verified"):

                raise ValueError(
                    "Provisional observation incorrectly "
                    "labelled as individually verified."
                )

            if not version.get("recovery_rule_id"):

                raise ValueError(
                    "Missing provisional recovery rule ID."
                )

    if versions[-1]["available_until"] is not None:

        raise ValueError(
            "Final version must have an open end."
        )


def main():

    parser = argparse.ArgumentParser(
        description=(
            "Generate point-in-time financial versions."
        )
    )

    parser.add_argument(
        "--provisional",
        action="store_true",
        help=(
            "Enable provisional financial recovery."
        ),
    )

    args = parser.parse_args()

    provisional = args.provisional

    output_dir = (
        PROVISIONAL_OUTPUT_DIR
        if provisional
        else OUTPUT_DIR
    )

    print("=" * 70)
    print("FINANCIAL VERSION GENERATION")
    print("=" * 70)

    print(
        "Execution mode:",
        "PROVISIONAL" if provisional else "STRICT",
    )

    audit = Counter()

    groups = collect_candidates(
        provisional=provisional,
        audit=audit,
    )

    selector = PointInTimeSelector()

    original_rows = []
    latest_rows = []
    version_rows = []
    unresolved_rows = []

    counts = Counter()

    for key, observations in groups.items():

        counts["accepted_candidates"] += len(
            observations
        )

        counts["reporting_groups"] += 1

        for mode, destination in (
            (SelectionMode.ORIGINAL, original_rows),
            (SelectionMode.LATEST, latest_rows),
        ):

            observation, status, reason = (
                select_observation(
                    observations,
                    selector,
                    mode=mode,
                    provisional=provisional,
                )
            )

            if (
                status == SelectionStatus.SELECTED.value
                and observation is not None
            ):

                row = serialize_observation(
                    observation
                )

                row["selection_mode"] = mode.value

                destination.append(row)

            else:

                unresolved_rows.append({
                    "cik": key[0],
                    "concept_code": key[1],
                    "unit": key[2],
                    "period_start": key[3],
                    "period_end": key[4],
                    "selection_mode": mode.value,
                    "status": status,
                    "reason": reason,
                })

        versions = generate_versions(
            observations,
            selector,
            provisional=provisional,
        )

        validate_versions(
            key,
            versions,
        )

        version_rows.extend(versions)

        if len(versions) > 1:

            counts[
                "groups_with_version_changes"
            ] += 1

        counts["historical_versions"] += len(
            versions
        )

        counts["additional_versions"] += (
            len(versions) - 1
        )

    if not groups:

        raise ValueError(
            "No eligible reporting groups."
        )

    if (
        counts["historical_versions"]
        != counts["reporting_groups"]
        + counts["additional_versions"]
    ):

        raise ValueError(
            "Historical version reconciliation failed."
        )

    if (
        len(original_rows)
        + len(latest_rows)
        + len(unresolved_rows)
        != 2 * len(groups)
    ):

        raise ValueError(
            "Snapshot reconciliation failed."
        )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    datasets = {
        "original_financial_observations.csv":
            original_rows,

        "latest_financial_observations.csv":
            latest_rows,

        "historical_financial_versions.csv":
            version_rows,
    }

    for filename, rows in datasets.items():

        pd.DataFrame(rows).to_csv(
            output_dir / filename,
            index=False,
        )

    unresolved_columns = [
        "cik",
        "concept_code",
        "unit",
        "period_start",
        "period_end",
        "selection_mode",
        "status",
        "reason",
    ]

    pd.DataFrame(
        unresolved_rows,
        columns=unresolved_columns,
    ).to_csv(
        output_dir / "unresolved_selections.csv",
        index=False,
    )

    version_report = pd.DataFrame(version_rows)

    company_summary = (
        version_report.groupby("ticker")
        .agg(
            historical_versions=(
                "version_number",
                "count",
            ),
            original_versions=(
                "version_number",
                lambda values: (values == 1).sum(),
            ),
            additional_versions=(
                "version_number",
                lambda values: (values > 1).sum(),
            ),
        )
        .reset_index()
    )

    company_summary.to_csv(
        output_dir / "financial_version_summary.csv",
        index=False,
    )

    mapping_summary = pd.crosstab(
        version_report["concept_code"],
        version_report["mapping_status"],
        margins=True,
    )

    mapping_summary.to_csv(
        output_dir / "mapping_evidence_summary.csv"
    )

    company_mapping_summary = pd.crosstab(
        version_report["ticker"],
        version_report["mapping_status"],
        margins=True,
    )

    company_mapping_summary.to_csv(
        output_dir / "company_mapping_summary.csv"
    )

    print("\n" + "=" * 70)
    print("HISTORICAL FINANCIAL VERSION GENERATION")
    print("=" * 70)

    print(
        "Execution mode:",
        "PROVISIONAL" if provisional else "STRICT",
    )

    print("\nCANDIDATE RECOVERY SUMMARY")

    for status, count in sorted(audit.items()):

        print(f"{status}: {count:,}")

    print(
        f"\nAccepted candidates: "
        f"{counts['accepted_candidates']:,}"
    )

    print(
        f"Unique reporting groups: "
        f"{counts['reporting_groups']:,}"
    )

    print(
        f"Original observations: "
        f"{len(original_rows):,}"
    )

    print(
        f"Latest observations: "
        f"{len(latest_rows):,}"
    )

    print(
        f"Historical financial versions: "
        f"{counts['historical_versions']:,}"
    )

    print(
        f"Additional financial versions: "
        f"{counts['additional_versions']:,}"
    )

    print(
        f"Groups with version changes: "
        f"{counts['groups_with_version_changes']:,}"
    )

    print(
        f"Unresolved selections: "
        f"{len(unresolved_rows):,}"
    )

    print("\nCOMPANY VERSION SUMMARY")

    print(
        company_summary.to_string(index=False)
    )

    print("\nCONCEPT MAPPING EVIDENCE SUMMARY")

    print(
        mapping_summary.to_string()
    )

    print("\nCOMPANY MAPPING EVIDENCE SUMMARY")

    print(
        company_mapping_summary.to_string()
    )

    print("\nREPORTS GENERATED")

    for filename in (
        *datasets,
        "unresolved_selections.csv",
        "financial_version_summary.csv",
        "mapping_evidence_summary.csv",
        "company_mapping_summary.csv",
    ):

        print(output_dir / filename)

    print("\nVALIDATION SUMMARY")
    print("Snapshot reconciliation: PASSED")
    print("Historical version reconciliation: PASSED")
    print("Version numbering: PASSED")
    print("Availability interval validation: PASSED")
    print("Provisional evidence labelling: PASSED")
    print("Database records inserted: 0")
    print("Raw observations modified: 0")
    print("Individual evidence approvals: 0")

    print(
        "\nHistorical financial version generation: "
        "COMPLETED"
    )


if __name__ == "__main__":
    main()
