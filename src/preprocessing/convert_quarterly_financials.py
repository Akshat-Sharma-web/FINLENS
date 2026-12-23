
import argparse
import json

from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

INPUT_PATH = (
    PROCESSED_DIR
    / "aligned_financials"
    / "aligned_financial_versions.csv"
)

PROVISIONAL_INPUT_PATH = (
    PROCESSED_DIR
    / "aligned_financials_provisional"
    / "aligned_financial_versions.csv"
)

OUTPUT_DIR = (
    PROCESSED_DIR / "quarterly_financials"
)

PROVISIONAL_OUTPUT_DIR = (
    PROCESSED_DIR / "quarterly_financials_provisional"
)


def parse_date(value):

    return date.fromisoformat(value) if value else None


def load_observations(provisional=False):

    input_path = (
        PROVISIONAL_INPUT_PATH
        if provisional
        else INPUT_PATH
    )

    dataframe = pd.read_csv(
        input_path,
        dtype=str,
        keep_default_na=False,
    )

    evidence_fields = {
        "mapping_status",
        "evidence_level",
        "recovery_rule_id",
        "individually_verified",
    }

    if provisional:

        missing = evidence_fields - set(dataframe.columns)

        if missing:

            raise ValueError(
                f"Missing evidence fields: {sorted(missing)}"
            )

    groups = defaultdict(list)
    counts = Counter()

    for row in dataframe.to_dict("records"):

        counts["input_rows"] += 1

        if (
            row["usable_availability_interval"].lower()
            != "true"
        ):

            counts["expired_rows"] += 1
            continue

        if row["alignment_type"] == "opening_balance":

            counts["opening_balance_rows"] += 1
            continue

        row.setdefault(
            "mapping_status",
            "strict_accepted",
        )

        row.setdefault(
            "evidence_level",
            "individual_evidence"
            if row.get("evidence_id")
            else "direct_mapping_policy",
        )

        row.setdefault("recovery_rule_id", "")

        row.setdefault(
            "individually_verified",
            str(bool(row.get("evidence_id"))),
        )

        validate_source_evidence(
            row,
            provisional,
        )

        row["fiscal_year"] = int(row["fiscal_year"])
        row["fiscal_quarter"] = int(row["fiscal_quarter"])

        row["value"] = Decimal(
            row["standardized_value"]
        )

        if not row["value"].is_finite():

            raise ValueError("Non-finite financial value.")

        row["valid_from"] = parse_date(
            row["alignment_available_from"]
        )

        row["valid_until"] = parse_date(
            row["available_until"]
        )

        if row["valid_from"] is None:

            raise ValueError(
                "Missing source availability date."
            )

        if (
            row["valid_until"] is not None
            and row["valid_until"] < row["valid_from"]
        ):

            raise ValueError(
                "Invalid source availability interval."
            )

        key = (
            row["cik"],
            row["fiscal_year"],
            row["concept_code"],
            row["unit"],
        )

        groups[key].append(row)

        counts["eligible_rows"] += 1
        counts[row["mapping_status"]] += 1

    if (
        counts["eligible_rows"]
        + counts["expired_rows"]
        + counts["opening_balance_rows"]
        != counts["input_rows"]
    ):

        raise ValueError(
            "Input observation reconciliation failed."
        )

    return groups, counts


def validate_source_evidence(row, provisional):

    status = row["mapping_status"]

    verified = str(
        row["individually_verified"]
    ).strip().lower()

    if verified not in {"true", "false"}:

        raise ValueError(
            "Invalid individual verification flag."
        )

    if status == "provisional_candidate":

        if not provisional:

            raise ValueError(
                "Provisional source in strict mode."
            )

        if verified != "false":

            raise ValueError(
                "Provisional source incorrectly verified."
            )

        if not row["recovery_rule_id"]:

            raise ValueError(
                "Missing recovery rule ID."
            )

        if row["evidence_level"] != "representative_sample":

            raise ValueError(
                "Invalid provisional evidence level."
            )

        if row.get("evidence_id"):

            raise ValueError(
                "Provisional source has individual evidence ID."
            )

    elif status == "strict_accepted":

        if row["recovery_rule_id"]:

            raise ValueError(
                "Strict source has provisional rule ID."
            )

        expected_level = (
            "individual_evidence"
            if row.get("evidence_id")
            else "direct_mapping_policy"
        )

        if row["evidence_level"] != expected_level:

            raise ValueError(
                "Strict evidence level mismatch."
            )

        if (
            (verified == "true")
            != bool(row.get("evidence_id"))
        ):

            raise ValueError(
                "Individual evidence flag mismatch."
            )

    else:

        raise ValueError(
            f"Unsupported source mapping status: {status}"
        )


def active_observation(
    observations,
    quarter,
    role,
    cutoff,
):

    matches = [
        row for row in observations
        if row["fiscal_quarter"] == quarter
        and row["alignment_type"] == role
        and row["valid_from"] <= cutoff
        and (
            row["valid_until"] is None
            or cutoff <= row["valid_until"]
        )
    ]

    if len(matches) > 1:

        raise ValueError(
            f"Overlapping active observations: "
            f"{quarter}, {role}, {cutoff}"
        )

    return matches[0] if matches else None


def source_lineage(row, multiplier, role):

    return {
        "cik": row["cik"],
        "taxonomy": row["taxonomy"],
        "xbrl_tag": row["xbrl_tag"],
        "unit": row["unit"],

        "accession_number": row["accession_number"],
        "source_record_hash": row["source_record_hash"],
        "source_file_hash": row["source_file_hash"],

        "source_filing_date": row["filing_date"],
        "source_period_start": row["period_start"],
        "source_period_end": row["period_end"],

        "source_value": str(row["value"]),

        "reported_value": row["reported_value"],

        "contribution_multiplier": multiplier,
        "source_role": role,

        "mapping_status": row["mapping_status"],
        "evidence_level": row["evidence_level"],
        "recovery_rule_id": row["recovery_rule_id"],
        "evidence_id": row.get("evidence_id", ""),
        "policy_code": row.get("policy_code", ""),

        "individually_verified": (
            str(row["individually_verified"]).lower()
            == "true"
        ),

        "source_available_from": (
            row["valid_from"].isoformat()
        ),

        "source_available_until": (
            row["valid_until"].isoformat()
            if row["valid_until"] is not None
            else None
        ),
    }


def classify_lineage(lineage):

    if not lineage:

        raise ValueError("Empty financial lineage.")

    provisional_sources = [
        source for source in lineage
        if source["mapping_status"]
        == "provisional_candidate"
    ]

    recovery_rule_ids = sorted({
        source["recovery_rule_id"]
        for source in provisional_sources
    })

    evidence_levels = sorted({
        source["evidence_level"]
        for source in lineage
    })

    if provisional_sources:

        mapping_status = "provisional_candidate"
        evidence_level = "representative_sample"

    else:

        mapping_status = "strict_accepted"

        evidence_level = (
            evidence_levels[0]
            if len(evidence_levels) == 1
            else "mixed_strict_evidence"
        )

    return {
        "mapping_status": mapping_status,
        "evidence_level": evidence_level,

        "recovery_rule_ids": recovery_rule_ids,

        "provisional_source_count": len(
            provisional_sources
        ),

        "source_count": len(lineage),

        "all_sources_individually_verified": all(
            source["individually_verified"]
            for source in lineage
        ),
    }


def finalize_calculation(
    value,
    method,
    reference,
    lineage,
    comparison_difference=None,
    comparison_lineage=None,
    quality_reasons=None,
):

    evidence = classify_lineage(lineage)

    reasons = list(quality_reasons or [])

    if evidence["mapping_status"] == "provisional_candidate":

        reasons.append("provisional_mapping_evidence")

    return {
        "value": value,
        "method": method,

        "quality_status": (
            "flagged" if reasons else "unverified"
        ),

        "quality_reasons": sorted(set(reasons)),

        "reference": reference,
        "lineage": lineage,

        "comparison_difference": comparison_difference,
        "comparison_lineage": comparison_lineage or [],

        **evidence,
    }


def calculate_quarter(
    observations,
    quarter,
    cutoff,
):

    def get(q, role):

        return active_observation(
            observations,
            q,
            role,
            cutoff,
        )

    instant = get(
        quarter,
        "instant_balance",
    )

    direct = get(
        quarter,
        "standalone_quarter",
    )

    if instant is not None:

        if direct is not None:

            raise ValueError(
                "Instant and duration concept collision."
            )

        return finalize_calculation(
            value=instant["value"],
            method="direct",
            reference=instant,
            lineage=[
                source_lineage(instant, 1, "direct")
            ],
        )

    derived = None
    current = None
    prior = None

    if quarter == 2:

        current = get(2, "six_month_ytd")
        prior = get(1, "standalone_quarter")

    elif quarter == 3:

        current = get(3, "nine_month_ytd")
        prior = get(2, "six_month_ytd")

    elif quarter == 4:

        current = get(4, "annual_total")
        prior = get(3, "nine_month_ytd")

    derived_lineage = []

    if current is not None and prior is not None:

        if (
            current["period_start"]
            != prior["period_start"]
        ):

            raise ValueError(
                "Incompatible cumulative period starts."
            )

        if (
            current["fiscal_year_start"]
            != prior["fiscal_year_start"]
        ):

            raise ValueError(
                "Incompatible fiscal year boundaries."
            )

        derived = current["value"] - prior["value"]

        derived_lineage = [
            source_lineage(
                current,
                1,
                "annual_total"
                if quarter == 4
                else "cumulative_current",
            ),

            source_lineage(
                prior,
                -1,
                "cumulative_prior",
            ),
        ]

    if direct is not None:

        difference = (
            direct["value"] - derived
            if derived is not None
            else None
        )

        reasons = []

        if (
            difference is not None
            and difference != Decimal("0")
        ):

            reasons.append(
                "direct_derived_value_conflict"
            )

        return finalize_calculation(
            value=direct["value"],
            method="direct",
            reference=direct,

            lineage=[
                source_lineage(direct, 1, "direct")
            ],

            comparison_difference=difference,
            comparison_lineage=derived_lineage,
            quality_reasons=reasons,
        )

    if derived is not None:

        same_filing = (
            current["accession_number"]
            == prior["accession_number"]
        )

        reasons = []

        if not same_filing:

            reasons.append(
                "cross_filing_cumulative_difference"
            )

        if current["xbrl_tag"] != prior["xbrl_tag"]:

            reasons.append(
                "cross_tag_cumulative_difference"
            )

        return finalize_calculation(
            value=derived,

            method=(
                "annual_difference"
                if quarter == 4
                else "ytd_difference"
            ),

            reference=current,
            lineage=derived_lineage,
            quality_reasons=reasons,
        )

    return None


def generate_quarter_versions(
    key,
    observations,
    quarter,
):

    events = set()

    for row in observations:

        events.add(row["valid_from"])

        if row["valid_until"] is not None:

            events.add(
                row["valid_until"]
                + timedelta(days=1)
            )

    versions = []
    previous_signature = None

    for cutoff in sorted(events):

        result = calculate_quarter(
            observations,
            quarter,
            cutoff,
        )

        if result is None:

            if versions and previous_signature is not None:

                versions[-1]["available_until"] = (
                    cutoff - timedelta(days=1)
                )

            previous_signature = None
            continue

        lineage_json = json.dumps(
            result["lineage"],
            sort_keys=True,
        )

        comparison_lineage_json = json.dumps(
            result["comparison_lineage"],
            sort_keys=True,
        )

        quality_reasons_json = json.dumps(
            result["quality_reasons"]
        )

        difference = result["comparison_difference"]

        signature = (
            result["value"],
            result["method"],
            result["quality_status"],
            result["mapping_status"],
            lineage_json,
            comparison_lineage_json,
            quality_reasons_json,
            difference,
        )

        if signature == previous_signature:

            continue

        if versions and previous_signature is not None:

            versions[-1]["available_until"] = (
                cutoff - timedelta(days=1)
            )

        reference = result["reference"]

        if cutoff < parse_date(
            reference["quarter_end"]
        ):

            raise ValueError(
                "Quarterly value available before quarter-end."
            )

        versions.append({
            "ticker": reference["ticker"],
            "cik": key[0],
            "fiscal_year": key[1],
            "fiscal_quarter": quarter,
            "concept_code": key[2],
            "unit": key[3],

            "period_start": reference["quarter_start"],
            "period_end": reference["quarter_end"],

            "standardized_value": str(result["value"]),
            "calculation_method": result["method"],

            "quality_status": result["quality_status"],
            "quality_reasons": quality_reasons_json,

            "mapping_status": result["mapping_status"],
            "evidence_level": result["evidence_level"],

            "recovery_rule_ids": json.dumps(
                result["recovery_rule_ids"]
            ),

            "provisional_source_count": (
                result["provisional_source_count"]
            ),

            "source_count": result["source_count"],

            "all_sources_individually_verified": (
                result["all_sources_individually_verified"]
            ),

            "version_number": len(versions) + 1,
            "available_from": cutoff,
            "available_until": None,

            "comparison_difference": (
                str(difference)
                if difference is not None
                else None
            ),

            "calendar_status": reference["calendar_status"],

            "source_lineage": lineage_json,

            "comparison_lineage": comparison_lineage_json,

            "methodology_version": "1.0",
        })

        previous_signature = signature

    return versions


def reconstruct_lineage(lineage):

    return sum(
        (
            Decimal(source["source_value"])
            * source["contribution_multiplier"]
            for source in lineage
        ),
        Decimal("0"),
    )


def validate_source_availability(
    source,
    row,
):

    if source["cik"] != row["cik"]:

        raise ValueError(
            "Cross-company financial lineage detected."
        )

    if source["unit"] != row["unit"]:

        raise ValueError(
            "Financial lineage unit mismatch."
        )

    if parse_date(
        source["source_filing_date"]
    ) > row["available_from"]:

        raise ValueError(
            "Future source information detected."
        )

    if parse_date(
        source["source_available_from"]
    ) > row["available_from"]:

        raise ValueError(
            "Source unavailable at quarterly cutoff."
        )

    source_until = parse_date(
        source["source_available_until"]
    )

    if source_until is not None:

        if row["available_from"] > source_until:

            raise ValueError(
                "Expired source used in calculation."
            )

        if (
            row["available_until"] is None
            or row["available_until"] > source_until
        ):

            raise ValueError(
                "Quarterly version outlives source validity."
            )


def validate_versions(rows):

    groups = defaultdict(list)

    for row in rows:

        key = (
            row["cik"],
            row["fiscal_year"],
            row["fiscal_quarter"],
            row["concept_code"],
            row["unit"],
        )

        groups[key].append(row)

        lineage = json.loads(
            row["source_lineage"]
        )

        comparison_lineage = json.loads(
            row["comparison_lineage"]
        )

        reconstructed = reconstruct_lineage(lineage)

        if reconstructed != Decimal(
            row["standardized_value"]
        ):

            raise ValueError(
                "Financial lineage reconstruction failed."
            )

        for source in lineage + comparison_lineage:

            validate_source_availability(
                source,
                row,
            )

        if comparison_lineage:

            comparison_value = reconstruct_lineage(
                comparison_lineage
            )

            difference = (
                reconstructed - comparison_value
            )

            if difference != Decimal(
                row["comparison_difference"]
            ):

                raise ValueError(
                    "Comparison lineage reconstruction failed."
                )

        evidence = classify_lineage(lineage)

        for field in (
            "mapping_status",
            "evidence_level",
            "provisional_source_count",
            "source_count",
            "all_sources_individually_verified",
        ):

            if row[field] != evidence[field]:

                raise ValueError(
                    f"Evidence propagation mismatch: {field}"
                )

        if json.loads(
            row["recovery_rule_ids"]
        ) != evidence["recovery_rule_ids"]:

            raise ValueError(
                "Recovery rule lineage mismatch."
            )

        reasons = json.loads(
            row["quality_reasons"]
        )

        if (
            row["mapping_status"]
            == "provisional_candidate"
        ):

            if row["quality_status"] != "flagged":

                raise ValueError(
                    "Provisional quarterly value not flagged."
                )

            if "provisional_mapping_evidence" not in reasons:

                raise ValueError(
                    "Missing provisional quality reason."
                )

            if row["all_sources_individually_verified"]:

                raise ValueError(
                    "Incorrect individual verification claim."
                )

        if (
            row["available_until"] is not None
            and row["available_until"]
            < row["available_from"]
        ):

            raise ValueError(
                "Invalid availability interval."
            )

    for key, versions in groups.items():

        versions.sort(
            key=lambda row: row["version_number"]
        )

        for index, row in enumerate(versions):

            if row["version_number"] != index + 1:

                raise ValueError(
                    "Invalid quarterly version numbering."
                )

            if index == 0:

                continue

            previous = versions[index - 1]

            if (
                previous["available_until"] is None
                or previous["available_until"]
                >= row["available_from"]
            ):

                raise ValueError(
                    "Overlapping quarterly versions."
                )

    return groups


def main():

    parser = argparse.ArgumentParser(
        description=(
            "Generate standalone quarterly financial values."
        )
    )

    parser.add_argument(
        "--provisional",
        action="store_true",
        help="Enable provisional financial dataset.",
    )

    args = parser.parse_args()

    provisional = args.provisional

    output_dir = (
        PROVISIONAL_OUTPUT_DIR
        if provisional
        else OUTPUT_DIR
    )

    groups, counts = load_observations(
        provisional=provisional
    )

    quarterly_rows = []

    for key, observations in groups.items():

        for quarter in (1, 2, 3, 4):

            quarterly_rows.extend(
                generate_quarter_versions(
                    key,
                    observations,
                    quarter,
                )
            )

    if not quarterly_rows:

        raise ValueError(
            "No quarterly financial values generated."
        )

    validated_groups = validate_versions(
        quarterly_rows
    )

    report = pd.DataFrame(
        quarterly_rows
    ).sort_values([
        "ticker",
        "fiscal_year",
        "fiscal_quarter",
        "concept_code",
        "version_number",
    ])

    latest = report[
        report["available_until"].isna()
    ].copy()

    original = report[
        report["version_number"] == 1
    ].copy()

    flagged = report[
        report["quality_status"] == "flagged"
    ].copy()

    conflicts = report[
        report["comparison_difference"].apply(
            lambda value:
                pd.notna(value)
                and Decimal(str(value)) != 0
        )
    ].copy()

    provisional_report = report[
        report["mapping_status"]
        == "provisional_candidate"
    ].copy()

    latest_provisional = latest[
        latest["mapping_status"]
        == "provisional_candidate"
    ].copy()

    company_summary = pd.crosstab(
        report["ticker"],
        report["calculation_method"],
    )

    company_summary["total_versions"] = (
        company_summary.sum(axis=1)
    )

    concept_summary = (
        latest.groupby("concept_code")
        .agg(
            available_quarters=(
                "standardized_value",
                "count",
            ),

            strict_quarters=(
                "mapping_status",
                lambda values:
                    (values == "strict_accepted").sum(),
            ),

            provisional_quarters=(
                "mapping_status",
                lambda values:
                    (values == "provisional_candidate").sum(),
            ),

            flagged_quarters=(
                "quality_status",
                lambda values:
                    (values == "flagged").sum(),
            ),
        )
        .reset_index()
    )

    concept_summary["expected_quarters"] = 264

    concept_summary["coverage_pct"] = (
        concept_summary["available_quarters"]
        / concept_summary["expected_quarters"]
        * 100
    ).round(2)

    concept_summary["strict_coverage_pct"] = (
        concept_summary["strict_quarters"]
        / concept_summary["expected_quarters"]
        * 100
    ).round(2)

    if (
        concept_summary["available_quarters"] > 264
    ).any():

        raise ValueError(
            "Quarterly concept coverage exceeds expected count."
        )

    if not (
        concept_summary["strict_quarters"]
        + concept_summary["provisional_quarters"]
        == concept_summary["available_quarters"]
    ).all():

        raise ValueError(
            "Quarterly evidence count reconciliation failed."
        )

    evidence_summary = pd.crosstab(
        latest["concept_code"],
        latest["mapping_status"],
        margins=True,
    )

    company_evidence_summary = pd.crosstab(
        latest["ticker"],
        latest["mapping_status"],
        margins=True,
    )

    quality_reason_counts = Counter()

    for reasons in report["quality_reasons"]:

        quality_reason_counts.update(
            json.loads(reasons)
        )

    quality_summary = pd.DataFrame(
        [
            {
                "quality_reason": reason,
                "historical_versions": count,
            }
            for reason, count
            in quality_reason_counts.most_common()
        ],
        columns=[
            "quality_reason",
            "historical_versions",
        ],
    )

    company_concept_coverage = pd.crosstab(
        latest["concept_code"],
        latest["ticker"],
    )

    company_concept_coverage = (
        company_concept_coverage.reindex(
            columns=[
                "AAPL",
                "MSFT",
                "WMT",
                "TGT",
                "CAT",
                "DE",
            ],
            fill_value=0,
        )
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    datasets = {
        "quarterly_financial_versions.csv": report,

        "original_quarterly_financials.csv": original,

        "latest_quarterly_financials.csv": latest,

        "flagged_quarterly_financials.csv": flagged,

        "quarterly_calculation_conflicts.csv": conflicts,

        "quarterly_concept_coverage.csv": concept_summary,

        "provisional_quarterly_versions.csv":
            provisional_report,

        "latest_provisional_quarterly_financials.csv":
            latest_provisional,

        "quarterly_quality_reason_summary.csv":
            quality_summary,
    }

    for filename, dataframe in datasets.items():

        dataframe.to_csv(
            output_dir / filename,
            index=False,
        )

    summary_datasets = {
        "quarterly_company_summary.csv":
            company_summary,

        "quarterly_evidence_summary.csv":
            evidence_summary,

        "quarterly_company_evidence_summary.csv":
            company_evidence_summary,

        "quarterly_company_concept_coverage.csv":
            company_concept_coverage,
    }

    for filename, dataframe in summary_datasets.items():

        dataframe.to_csv(
            output_dir / filename
        )

    print("=" * 70)
    print("STANDALONE QUARTERLY FINANCIAL CONVERSION")
    print("=" * 70)

    print(
        "Execution mode:",
        "PROVISIONAL" if provisional else "STRICT",
    )

    print(
        f"Input aligned rows: "
        f"{counts['input_rows']:,}"
    )

    print(
        f"Expired rows excluded: "
        f"{counts['expired_rows']:,}"
    )

    print(
        f"Opening balance rows reserved: "
        f"{counts['opening_balance_rows']:,}"
    )

    print(
        f"Eligible input rows: "
        f"{counts['eligible_rows']:,}"
    )

    print(
        f"Strict eligible inputs: "
        f"{counts['strict_accepted']:,}"
    )

    print(
        f"Provisional eligible inputs: "
        f"{counts['provisional_candidate']:,}"
    )

    print(
        f"Unique quarterly financial groups: "
        f"{len(validated_groups):,}"
    )

    print(
        f"Historical quarterly versions: "
        f"{len(report):,}"
    )

    print(
        f"Original quarterly observations: "
        f"{len(original):,}"
    )

    print(
        f"Latest quarterly observations: "
        f"{len(latest):,}"
    )

    print(
        f"Provisional historical versions: "
        f"{len(provisional_report):,}"
    )

    print(
        f"Latest provisional observations: "
        f"{len(latest_provisional):,}"
    )

    print(
        f"Latest strict observations: "
        f"{len(latest) - len(latest_provisional):,}"
    )

    print(
        f"Flagged historical versions: "
        f"{len(flagged):,}"
    )

    print(
        f"Direct-versus-derived conflicts: "
        f"{len(conflicts):,}"
    )

    print("\nCALCULATION METHOD DISTRIBUTION")

    print(
        report["calculation_method"]
        .value_counts()
        .to_string()
    )

    print("\nCOMPANY CONVERSION SUMMARY")
    print(company_summary.to_string())

    print("\nQUARTERLY CONCEPT COVERAGE")
    print(concept_summary.to_string(index=False))

    print("\nLATEST QUARTERLY EVIDENCE SUMMARY")
    print(evidence_summary.to_string())

    print("\nCOMPANY EVIDENCE SUMMARY")
    print(company_evidence_summary.to_string())

    print("\nCOMPANY-CONCEPT QUARTERLY COVERAGE")
    print(company_concept_coverage.to_string())

    print("\nQUALITY FLAG REASONS")
    print(quality_summary.to_string(index=False))

    print("\nREPORTS GENERATED")

    for filename in (
        *datasets,
        *summary_datasets,
    ):

        print(output_dir / filename)

    print("\nVALIDATION SUMMARY")
    print("Input reconciliation: PASSED")
    print("Financial lineage reconstruction: PASSED")
    print("Comparison lineage reconstruction: PASSED")
    print("Source filing availability: PASSED")
    print("Source validity intervals: PASSED")
    print("Quarterly version numbering: PASSED")
    print("Availability interval validation: PASSED")
    print("Evidence propagation: PASSED")
    print("Recovery rule lineage: PRESERVED")
    print("Missing value imputation: NONE")
    print("Raw observations modified: 0")
    print("Individual evidence approvals: 0")
    print("Database records inserted: 0")

    print(
        "\nStandalone quarterly financial conversion: "
        "COMPLETED"
    )


if __name__ == "__main__":
    main()
