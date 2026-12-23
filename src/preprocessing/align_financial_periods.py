
import argparse

from collections import Counter, defaultdict
from datetime import date, timedelta

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

CALENDAR_PATH = (
    PROCESSED_DIR
    / "fiscal_calendars"
    / "quarterly_fiscal_calendar.csv"
)

VERSIONS_PATH = (
    PROCESSED_DIR
    / "financial_versions"
    / "historical_financial_versions.csv"
)

PROVISIONAL_VERSIONS_PATH = (
    PROCESSED_DIR
    / "financial_versions_provisional"
    / "historical_financial_versions.csv"
)

OUTPUT_DIR = (
    PROCESSED_DIR / "aligned_financials"
)

PROVISIONAL_OUTPUT_DIR = (
    PROCESSED_DIR / "aligned_financials_provisional"
)


def parse_date(value):

    if value is None or value == "":
        return None

    return date.fromisoformat(str(value))


def load_calendar():

    calendar = pd.read_csv(
        CALENDAR_PATH,
        dtype=str,
        keep_default_na=False,
    )

    records = calendar.to_dict("records")

    date_fields = (
        "period_start",
        "period_end",
        "fiscal_year_start",
        "fiscal_year_end",
        "boundary_available_from",
        "annual_calendar_available_from",
    )

    for row in records:

        for field in date_fields:

            row[field] = parse_date(row[field])

        row["fiscal_year"] = int(
            row["fiscal_year"]
        )

        row["fiscal_quarter"] = int(
            row["fiscal_quarter"]
        )

    return records


def build_period_index(calendar):

    index = defaultdict(list)

    def register(start, end, quarter, period_type):

        key = (
            quarter["cik"],
            start,
            end,
        )

        index[key].append({
            "fiscal_year": quarter["fiscal_year"],

            "fiscal_quarter": quarter[
                "fiscal_quarter"
            ],

            "alignment_type": period_type,

            "quarter_start": quarter[
                "period_start"
            ],

            "quarter_end": quarter[
                "period_end"
            ],

            "fiscal_year_start": quarter[
                "fiscal_year_start"
            ],

            "fiscal_year_end": quarter[
                "fiscal_year_end"
            ],

            "boundary_available_from": quarter[
                "boundary_available_from"
            ],

            "calendar_status": quarter[
                "calendar_status"
            ],
        })

    cumulative_types = {
        2: "six_month_ytd",
        3: "nine_month_ytd",
        4: "annual_total",
    }

    for quarter in calendar:

        q = quarter["fiscal_quarter"]

        start = quarter["period_start"]
        end = quarter["period_end"]

        register(
            None,
            end,
            quarter,
            "instant_balance",
        )

        register(
            start,
            end,
            quarter,
            "standalone_quarter",
        )

        if q in cumulative_types:

            register(
                quarter["fiscal_year_start"],
                end,
                quarter,
                cumulative_types[q],
            )

        if q == 1:

            register(
                None,
                start - timedelta(days=1),
                quarter,
                "opening_balance",
            )

    return index


def normalize_evidence_fields(versions, provisional):

    versions = versions.copy()

    required = {
        "mapping_status",
        "evidence_level",
        "recovery_rule_id",
        "individually_verified",
    }

    if provisional:

        missing = required - set(versions.columns)

        if missing:

            raise ValueError(
                "Missing provisional evidence fields: "
                f"{sorted(missing)}"
            )

    else:

        if "mapping_status" not in versions.columns:

            versions["mapping_status"] = (
                "strict_accepted"
            )

            versions.loc[
                versions["selection_status"] != "selected",
                "mapping_status",
            ] = "unresolved"

        if "evidence_level" not in versions.columns:

            versions["evidence_level"] = (
                "direct_mapping_policy"
            )

            versions.loc[
                versions["evidence_id"] != "",
                "evidence_level",
            ] = "individual_evidence"

            versions.loc[
                versions["selection_status"] != "selected",
                "evidence_level",
            ] = "none"

        if "recovery_rule_id" not in versions.columns:

            versions["recovery_rule_id"] = ""

        if "individually_verified" not in versions.columns:

            versions["individually_verified"] = (
                (versions["evidence_id"] != "")
                & (
                    versions["selection_status"]
                    == "selected"
                )
            )

    return versions


def validate_evidence(observation, provisional):

    status = observation["mapping_status"]

    verified = str(
        observation["individually_verified"]
    ).strip().lower()

    if verified not in {"true", "false"}:

        raise ValueError(
            "Invalid individual verification flag."
        )

    if status not in {
        "strict_accepted",
        "provisional_candidate",
    }:

        raise ValueError(
            f"Invalid selected mapping status: {status}"
        )

    if status == "provisional_candidate":

        if not provisional:

            raise ValueError(
                "Provisional observation detected "
                "in strict execution mode."
            )

        if verified != "false":

            raise ValueError(
                "Provisional observation incorrectly "
                "labelled as individually verified."
            )

        if not observation["recovery_rule_id"]:

            raise ValueError(
                "Missing provisional recovery rule ID."
            )

        if (
            observation["evidence_level"]
            != "representative_sample"
        ):

            raise ValueError(
                "Invalid provisional evidence level."
            )

    else:

        if observation["recovery_rule_id"]:

            raise ValueError(
                "Strict observation contains "
                "a provisional recovery rule ID."
            )

        expected_level = (
            "individual_evidence"
            if observation["evidence_id"]
            else "direct_mapping_policy"
        )

        if (
            observation["evidence_level"]
            != expected_level
        ):

            raise ValueError(
                "Inconsistent strict evidence level."
            )

        if (
            (verified == "true")
            != bool(observation["evidence_id"])
        ):

            raise ValueError(
                "Individual evidence flag mismatch."
            )


def main():

    parser = argparse.ArgumentParser(
        description=(
            "Align historical financial observations "
            "with company-specific fiscal periods."
        )
    )

    parser.add_argument(
        "--provisional",
        action="store_true",
        help=(
            "Align the expanded provisional dataset."
        ),
    )

    args = parser.parse_args()

    provisional = args.provisional

    versions_path = (
        PROVISIONAL_VERSIONS_PATH
        if provisional
        else VERSIONS_PATH
    )

    output_dir = (
        PROVISIONAL_OUTPUT_DIR
        if provisional
        else OUTPUT_DIR
    )

    calendar = load_calendar()

    index = build_period_index(calendar)

    versions = pd.read_csv(
        versions_path,
        dtype=str,
        keep_default_na=False,
    )

    versions = normalize_evidence_fields(
        versions,
        provisional,
    )

    aligned = []
    unmatched = []
    counts = Counter()

    for observation in versions.to_dict("records"):

        counts["input_versions"] += 1

        start = parse_date(
            observation["period_start"]
        )

        end = parse_date(
            observation["period_end"]
        )

        available = parse_date(
            observation["available_from"]
        )

        if observation["selection_status"] != "selected":

            unmatched.append({
                **observation,

                "alignment_status":
                    "unresolved_selection",
            })

            counts["unresolved_selection"] += 1

            continue

        validate_evidence(
            observation,
            provisional,
        )

        counts[
            f"input_{observation['mapping_status']}"
        ] += 1

        if available is None or available < end:

            raise ValueError(
                "Invalid source availability date."
            )

        key = (
            observation["cik"],
            start,
            end,
        )

        matches = index.get(key, [])

        if not matches:

            unmatched.append({
                **observation,

                "alignment_status":
                    "no_exact_calendar_match",
            })

            counts["no_exact_calendar_match"] += 1

            continue

        counts["matched_source_versions"] += 1

        counts[
            f"matched_{observation['mapping_status']}"
        ] += 1

        if len(matches) > 1:

            counts["multiple_role_versions"] += 1

        for match in matches:

            alignment_available_from = max(
                available,
                match["boundary_available_from"],
            )

            available_until = parse_date(
                observation["available_until"]
            )

            usable_interval = (
                available_until is None
                or alignment_available_from
                <= available_until
            )

            aligned.append({
                **observation,
                **match,

                "alignment_status": "matched",

                "alignment_available_from":
                    alignment_available_from,

                "usable_availability_interval":
                    usable_interval,
            })

            counts[
                match["alignment_type"]
            ] += 1

            if not usable_interval:

                counts[
                    "expired_before_alignment"
                ] += 1

    if not aligned:

        raise ValueError(
            "No financial observations aligned."
        )

    report = pd.DataFrame(aligned)

    if (
        counts["matched_source_versions"]
        + len(unmatched)
        != counts["input_versions"]
    ):

        raise ValueError(
            "Source version reconciliation failed."
        )

    duplicate_fields = [
        "cik",
        "concept_code",
        "unit",
        "period_start",
        "period_end",
        "version_number",
        "fiscal_year",
        "fiscal_quarter",
        "alignment_type",
    ]

    if report.duplicated(
        duplicate_fields
    ).any():

        raise ValueError(
            "Duplicate financial alignment detected."
        )

    provisional_rows = report[
        report["mapping_status"]
        == "provisional_candidate"
    ]

    if not provisional_rows.empty:

        if (
            provisional_rows["recovery_rule_id"] == ""
        ).any():

            raise ValueError(
                "Provisional lineage was lost."
            )

        if (
            provisional_rows["individually_verified"]
            .astype(str)
            .str.lower()
            != "false"
        ).any():

            raise ValueError(
                "Invalid provisional verification status."
            )

    summary = pd.crosstab(
        report["ticker"],
        report["alignment_type"],
    )

    summary["total_aligned_rows"] = (
        summary.sum(axis=1)
    )

    concept_summary = pd.crosstab(
        report["concept_code"],
        report["alignment_type"],
    )

    concept_summary["total_aligned_rows"] = (
        concept_summary.sum(axis=1)
    )

    evidence_summary = pd.crosstab(
        report["concept_code"],
        report["mapping_status"],
        margins=True,
    )

    company_evidence_summary = pd.crosstab(
        report["ticker"],
        report["mapping_status"],
        margins=True,
    )

    usable_report = report[
        report["usable_availability_interval"]
    ]

    usable_evidence_summary = pd.crosstab(
        usable_report["concept_code"],
        usable_report["mapping_status"],
        margins=True,
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    report.to_csv(
        output_dir / "aligned_financial_versions.csv",
        index=False,
    )

    pd.DataFrame(
        unmatched,
        columns=[
            *versions.columns,
            "alignment_status",
        ],
    ).to_csv(
        output_dir / "unmatched_financial_versions.csv",
        index=False,
    )

    summary.to_csv(
        output_dir / "alignment_company_summary.csv"
    )

    concept_summary.to_csv(
        output_dir / "alignment_concept_summary.csv"
    )

    evidence_summary.to_csv(
        output_dir / "alignment_evidence_summary.csv"
    )

    company_evidence_summary.to_csv(
        output_dir / "alignment_company_evidence_summary.csv"
    )

    usable_evidence_summary.to_csv(
        output_dir / "usable_alignment_evidence_summary.csv"
    )

    print("=" * 70)
    print("FINANCIAL REPORTING PERIOD ALIGNMENT")
    print("=" * 70)

    print(
        "Execution mode:",
        "PROVISIONAL" if provisional else "STRICT",
    )

    print(f"Fiscal quarters: {len(calendar):,}")

    print(
        f"Input historical versions: "
        f"{counts['input_versions']:,}"
    )

    print(
        f"Matched source versions: "
        f"{counts['matched_source_versions']:,}"
    )

    print(
        f"Unmatched source versions: "
        f"{len(unmatched):,}"
    )

    print(
        f"Total aligned rows: "
        f"{len(report):,}"
    )

    print(
        f"Usable aligned rows: "
        f"{len(usable_report):,}"
    )

    print(
        f"Versions with multiple accounting roles: "
        f"{counts['multiple_role_versions']:,}"
    )

    print(
        f"Source alignment rate: "
        f"{counts['matched_source_versions'] / counts['input_versions'] * 100:.2f}%"
    )

    print("\nSOURCE EVIDENCE RECONCILIATION")

    for status in (
        "strict_accepted",
        "provisional_candidate",
    ):

        input_count = counts[f"input_{status}"]
        matched_count = counts[f"matched_{status}"]

        print(
            f"{status}: "
            f"{matched_count:,}/{input_count:,} matched"
        )

    print("\nALIGNMENT CLASSIFICATION")

    for status in (
        "instant_balance",
        "standalone_quarter",
        "six_month_ytd",
        "nine_month_ytd",
        "annual_total",
        "opening_balance",
    ):

        print(f"{status}: {counts[status]:,}")

    print("\nUNMATCHED OBSERVATIONS")

    print(
        f"No exact calendar match: "
        f"{counts['no_exact_calendar_match']:,}"
    )

    print(
        f"Unresolved selections: "
        f"{counts['unresolved_selection']:,}"
    )

    print(
        f"Versions expired before alignment availability: "
        f"{counts['expired_before_alignment']:,}"
    )

    print("\nCOMPANY ALIGNMENT SUMMARY")
    print(summary.to_string())

    print("\nCONCEPT ALIGNMENT SUMMARY")
    print(concept_summary.to_string())

    print("\nCONCEPT EVIDENCE SUMMARY")
    print(evidence_summary.to_string())

    print("\nCOMPANY EVIDENCE SUMMARY")
    print(company_evidence_summary.to_string())

    print("\nUSABLE ALIGNMENT EVIDENCE SUMMARY")
    print(usable_evidence_summary.to_string())

    print("\nREPORTS GENERATED")

    for filename in (
        "aligned_financial_versions.csv",
        "unmatched_financial_versions.csv",
        "alignment_company_summary.csv",
        "alignment_concept_summary.csv",
        "alignment_evidence_summary.csv",
        "alignment_company_evidence_summary.csv",
        "usable_alignment_evidence_summary.csv",
    ):

        print(output_dir / filename)

    print("\nVALIDATION SUMMARY")
    print("Source version reconciliation: PASSED")
    print("Duplicate alignment validation: PASSED")
    print("Evidence integrity validation: PASSED")
    print("Provisional lineage preservation: PASSED")
    print("Exact reporting period matching: COMPLETED")
    print("Unmatched observations: PRESERVED")
    print("Financial values modified: 0")
    print("Database records inserted: 0")
    print("Individual evidence approvals: 0")

    print("\nFinancial period alignment: COMPLETED")


if __name__ == "__main__":
    main()
