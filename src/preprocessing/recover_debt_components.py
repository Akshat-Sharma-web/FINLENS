import json
import re

from collections import defaultdict, Counter
from datetime import timedelta
from decimal import Decimal
from itertools import chain

import pandas as pd

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT,
    flatten_dataset,
)

from src.preprocessing.align_financial_periods import (
    load_calendar,
)


OUTPUT_DIR = (
    PROJECT_ROOT
    / "data"
    / "processed"
    / "debt_recovery"
)

ALLOWED_FORMS = {
    "10-K",
    "10-Q",
    "10-K/A",
    "10-Q/A",
}

RULES = [
    {
        "rule_id": "DR0001",
        "ticker": "AAPL",
        "concept_code": "reported_borrowings_proxy",
        "current_tags": (
            "CommercialPaper",
            "LongTermDebtCurrent",
        ),
        "noncurrent_tags": (
            "LongTermDebtNoncurrent",
        ),
    },
    {
        "rule_id": "DR0002",
        "ticker": "MSFT",
        "concept_code": "reported_borrowings_proxy",
        "current_tags": (
            "ShortTermBorrowings",
            "LongTermDebtCurrent",
        ),
        "noncurrent_tags": (
            "LongTermDebtNoncurrent",
        ),
    },
    {
        "rule_id": "DR0003",
        "ticker": "WMT",
        "concept_code": "reported_borrowings_proxy",
        "current_tags": (
            "ShortTermBorrowings",
            "LongTermDebtCurrent",
        ),
        "noncurrent_tags": (
            "LongTermDebtNoncurrent",
        ),
    },
    {
        "rule_id": "DR0004",
        "ticker": "TGT",
        "concept_code": (
            "reported_term_debt_and_leases_proxy"
        ),
        "current_tags": (
            "LongTermDebtAndCapitalLeaseObligationsCurrent",
        ),
        "noncurrent_tags": (
            "LongTermDebtAndCapitalLeaseObligations",
        ),
    },
]

HASH_PATTERN = re.compile(r"[0-9a-f]{64}")


def required_tags(rule):

    return tuple(
        chain(
            rule["current_tags"],
            rule["noncurrent_tags"],
        )
    )


def build_calendar_index():

    index = {}

    supported = {
        rule["ticker"]
        for rule in RULES
    }

    for quarter in load_calendar():

        if quarter["ticker"] not in supported:
            continue

        key = (
            quarter["cik"],
            quarter["period_end"],
        )

        if key in index:

            raise ValueError(
                f"Duplicate calendar boundary: {key}"
            )

        index[key] = quarter

    return index


def valid_observation(row):

    if row["taxonomy"] != "us-gaap":
        return False

    if row["unit"] != "USD":
        return False

    if row["period_start"] is not None:
        return False

    if row["form_type"] not in ALLOWED_FORMS:
        return False

    value = row["reported_value"]

    if not isinstance(value, Decimal):
        return False

    if not value.is_finite():
        return False

    if value < 0:
        return False

    if row["filing_date"] < row["period_end"]:
        return False

    for field in (
        "source_record_hash",
        "source_file_hash",
    ):

        if not HASH_PATTERN.fullmatch(
            str(row[field])
        ):
            return False

    return True


def collect_observations(calendar_index):

    rules_by_company = defaultdict(list)

    for rule in RULES:

        rules_by_company[
            rule["ticker"]
        ].append(rule)

    groups = defaultdict(
        lambda: defaultdict(list)
    )

    counts = Counter()

    for company, records in flatten_dataset():

        ticker = company["ticker"]

        if ticker not in rules_by_company:
            continue

        print(f"Processing {ticker}...")

        tags = {
            tag
            for rule in rules_by_company[ticker]
            for tag in required_tags(rule)
        }

        for row in records:

            if row["xbrl_tag"] not in tags:
                continue

            counts["candidate_observations"] += 1

            if not valid_observation(row):

                counts["invalid_observations"] += 1
                continue

            if row["cik"] != company["cik"]:

                raise ValueError(
                    "Company identity mismatch."
                )

            quarter = calendar_index.get((
                row["cik"],
                row["period_end"],
            ))

            if quarter is None:

                counts["unaligned_observations"] += 1
                continue

            key = (
                ticker,
                row["cik"],
                quarter["fiscal_year"],
                quarter["fiscal_quarter"],
                row["accession_number"],
                row["filing_date"],
            )

            groups[key][
                row["xbrl_tag"]
            ].append(row)

            counts["eligible_observations"] += 1

    return groups, counts


def resolve_component(observations):

    values = {
        row["reported_value"]
        for row in observations
    }

    if len(values) != 1:
        return None

    return min(
        observations,
        key=lambda row: row["source_record_hash"],
    )


def make_lineage(row, rule, availability):

    return {
        "cik": row["cik"],
        "taxonomy": row["taxonomy"],
        "xbrl_tag": row["xbrl_tag"],
        "unit": row["unit"],
        "accession_number": row["accession_number"],
        "source_record_hash": row["source_record_hash"],
        "source_file_hash": row["source_file_hash"],
        "source_filing_date": (
            row["filing_date"].isoformat()
        ),
        "source_period_start": None,
        "source_period_end": (
            row["period_end"].isoformat()
        ),
        "source_value": str(row["reported_value"]),
        "reported_value": str(row["reported_value"]),
        "contribution_multiplier": 1,
        "source_role": "derived_input",
        "mapping_status": "provisional_candidate",
        "evidence_level": "representative_sample",
        "recovery_rule_id": rule["rule_id"],
        "evidence_id": "",
        "individually_verified": False,
        "source_available_from": (
            availability.isoformat()
        ),
        "source_available_until": None,
    }


def build_candidates(groups, calendar_index):

    rules_by_company = defaultdict(list)

    for rule in RULES:

        rules_by_company[
            rule["ticker"]
        ].append(rule)

    candidates = defaultdict(list)
    exceptions = []
    counts = Counter()

    for key, observations in groups.items():

        (
            ticker,
            cik,
            fiscal_year,
            fiscal_quarter,
            accession,
            filing_date,
        ) = key

        for rule in rules_by_company[ticker]:

            tags = required_tags(rule)

            missing = [
                tag
                for tag in tags
                if tag not in observations
            ]

            base = {
                "ticker": ticker,
                "cik": cik,
                "fiscal_year": fiscal_year,
                "fiscal_quarter": fiscal_quarter,
                "accession_number": accession,
                "filing_date": filing_date,
                "recovery_rule_id": rule["rule_id"],
                "concept_code": rule["concept_code"],
            }

            if missing:

                exceptions.append({
                    **base,
                    "status": "missing_components",
                    "details": json.dumps(missing),
                })

                counts["incomplete_filings"] += 1

                continue

            selected = {}

            for tag in tags:

                selected[tag] = resolve_component(
                    observations[tag]
                )

            reference = observations[tags[0]][0]

            quarter = calendar_index[(
                cik,
                reference["period_end"],
            )]

            available_from = max(
                filing_date,
                quarter["boundary_available_from"],
            )

            group_key = (
                cik,
                fiscal_year,
                fiscal_quarter,
                rule["concept_code"],
            )

            conflicts = [
                tag
                for tag, row in selected.items()
                if row is None
            ]

            if conflicts:

                exceptions.append({
                    **base,
                    "status": "conflicting_components",
                    "details": json.dumps(conflicts),
                })

                candidates[group_key].append({
                    **base,
                    "available_from": available_from,
                    "candidate_status": "conflicting",
                })

                counts["conflicting_filings"] += 1

                continue

            current_value = sum(
                (
                    selected[tag]["reported_value"]
                    for tag in rule["current_tags"]
                ),
                Decimal("0"),
            )

            noncurrent_value = sum(
                (
                    selected[tag]["reported_value"]
                    for tag in rule["noncurrent_tags"]
                ),
                Decimal("0"),
            )

            total = (
                current_value
                + noncurrent_value
            )

            lineage = [
                make_lineage(
                    selected[tag],
                    rule,
                    available_from,
                )
                for tag in tags
            ]

            signature = tuple(
                (
                    tag,
                    selected[tag]["reported_value"],
                )
                for tag in tags
            )

            candidates[group_key].append({
                **base,
                "period_start": quarter["period_start"],
                "period_end": quarter["period_end"],
                "unit": "USD",
                "current_component_value": str(
                    current_value
                ),
                "noncurrent_component_value": str(
                    noncurrent_value
                ),
                "standardized_value": str(total),
                "calculation_method": (
                    "same_filing_component_sum"
                ),
                "mapping_status": "provisional_candidate",
                "evidence_level": "representative_sample",
                "quality_status": "flagged",
                "quality_reasons": json.dumps([
                    "provisional_mapping",
                    "supplemental_debt_proxy",
                    "not_complete_interest_bearing_debt",
                ]),
                "recovery_rule_ids": json.dumps([
                    rule["rule_id"]
                ]),
                "provisional_source_count": len(lineage),
                "source_count": len(lineage),
                "all_sources_individually_verified": False,
                "available_from": available_from,
                "available_until": None,
                "calendar_status": quarter["calendar_status"],
                "source_lineage": json.dumps(
                    lineage,
                    sort_keys=True,
                ),
                "comparison_lineage": "[]",
                "comparison_difference": None,
                "methodology_version": "debt_proxy_1.0",
                "candidate_status": "complete",
                "_signature": signature,
            })

            counts["complete_filings"] += 1

    return candidates, exceptions, counts


def generate_versions(candidates, exceptions):

    historical = []
    blocked = 0

    for key, observations in candidates.items():

        events = defaultdict(list)

        for row in observations:

            events[
                row["available_from"]
            ].append(row)

        versions = []
        active = None

        for cutoff, rows in sorted(events.items()):

            latest_filing_date = max(
                row["filing_date"]
                for row in rows
            )

            eligible = [
                row
                for row in rows
                if row["filing_date"]
                == latest_filing_date
            ]

            if active is not None:

                active["available_until"] = (
                    cutoff - timedelta(days=1)
                )

                active = None

            signatures = {
                row["_signature"]
                for row in eligible
                if row["candidate_status"] == "complete"
            }

            if (
                any(
                    row["candidate_status"] != "complete"
                    for row in eligible
                )
                or len(signatures) != 1
            ):

                blocked += 1

                reference = eligible[0]

                exceptions.append({
                    "ticker": reference["ticker"],
                    "cik": key[0],
                    "fiscal_year": key[1],
                    "fiscal_quarter": key[2],
                    "concept_code": key[3],
                    "filing_date": latest_filing_date,
                    "accession_number": "",
                    "recovery_rule_id": (
                        reference["recovery_rule_id"]
                    ),
                    "status": "ambiguous_version",
                    "details": (
                        "Conflicting complete disclosures "
                        "or conflicting component values."
                    ),
                })

                continue

            selected = min(
                eligible,
                key=lambda row: row["accession_number"],
            ).copy()

            selected.pop("_signature")
            selected.pop("candidate_status")

            selected["version_number"] = (
                len(versions) + 1
            )

            versions.append(selected)

            active = selected

        historical.extend(versions)

    return historical, blocked


def validate_versions(rows):

    groups = defaultdict(list)

    for row in rows:

        key = (
            row["cik"],
            row["fiscal_year"],
            row["fiscal_quarter"],
            row["concept_code"],
        )

        groups[key].append(row)

        lineage = json.loads(
            row["source_lineage"]
        )

        reconstructed = sum(
            (
                Decimal(source["source_value"])
                * source["contribution_multiplier"]
                for source in lineage
            ),
            Decimal("0"),
        )

        if reconstructed != Decimal(
            row["standardized_value"]
        ):

            raise ValueError(
                "Debt lineage reconstruction failed."
            )

        if (
            Decimal(row["current_component_value"])
            + Decimal(row["noncurrent_component_value"])
            != reconstructed
        ):

            raise ValueError(
                "Debt component reconciliation failed."
            )

        if len({
            source["accession_number"]
            for source in lineage
        }) != 1:

            raise ValueError(
                "Cross-filing debt calculation detected."
            )

        if len({
            source["xbrl_tag"]
            for source in lineage
        }) != len(lineage):

            raise ValueError(
                "Duplicate debt component detected."
            )

        for source in lineage:

            if source["cik"] != row["cik"]:

                raise ValueError(
                    "Cross-company lineage."
                )

            if source["unit"] != row["unit"]:

                raise ValueError(
                    "Measurement unit mismatch."
                )

            if (
                source["source_period_end"]
                != row["period_end"].isoformat()
            ):

                raise ValueError(
                    "Reporting period mismatch."
                )

            if (
                source["source_filing_date"]
                > row["available_from"].isoformat()
            ):

                raise ValueError(
                    "Future information leakage."
                )

        if row["available_from"] < row["period_end"]:

            raise ValueError(
                "Debt available before reporting date."
            )

        if (
            row["available_until"] is not None
            and row["available_until"]
            < row["available_from"]
        ):

            raise ValueError(
                "Invalid debt availability interval."
            )

    for versions in groups.values():

        versions.sort(
            key=lambda row: row["version_number"]
        )

        for index, row in enumerate(versions):

            if row["version_number"] != index + 1:

                raise ValueError(
                    "Invalid debt version numbering."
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
                    "Overlapping debt versions."
                )


def main():

    print("=" * 70)
    print("SUPPLEMENTAL DEBT COMPONENT RECOVERY")
    print("=" * 70)

    calendar_index = build_calendar_index()

    groups, observation_counts = (
        collect_observations(calendar_index)
    )

    candidates, exceptions, filing_counts = (
        build_candidates(
            groups,
            calendar_index,
        )
    )

    historical, blocked = generate_versions(
        candidates,
        exceptions,
    )

    if not historical:

        raise ValueError(
            "No supplemental debt values recovered."
        )

    validate_versions(historical)

    report = pd.DataFrame(historical).sort_values([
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

    key_fields = [
        "ticker",
        "fiscal_year",
        "fiscal_quarter",
        "concept_code",
    ]

    if latest.duplicated(key_fields).any():

        raise ValueError(
            "Duplicate latest debt observations."
        )

    coverage = (
        latest.groupby([
            "ticker",
            "concept_code",
        ])
        .size()
        .rename("available_quarters")
        .reset_index()
    )

    coverage["expected_quarters"] = 44

    coverage["coverage_pct"] = (
        coverage["available_quarters"]
        / coverage["expected_quarters"]
        * 100
    ).round(2)

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    outputs = {
        "historical_debt_versions.csv": report,
        "latest_debt_components.csv": latest,
        "original_debt_components.csv": original,
        "debt_recovery_exceptions.csv": pd.DataFrame(
            exceptions
        ),
        "debt_recovery_coverage.csv": coverage,
    }

    for filename, dataframe in outputs.items():

        dataframe.to_csv(
            OUTPUT_DIR / filename,
            index=False,
        )

    print("\nOBSERVATION SUMMARY")

    for status, count in sorted(
        observation_counts.items()
    ):

        print(f"{status}: {count:,}")

    print("\nFILING RECONCILIATION")

    for status, count in sorted(
        filing_counts.items()
    ):

        print(f"{status}: {count:,}")

    print("\nRECOVERY SUMMARY")

    print(f"Recovery rules: {len(RULES)}")

    print(
        f"Historical debt versions: {len(report):,}"
    )

    print(
        f"Latest debt observations: {len(latest):,}"
    )

    print(
        f"Original debt observations: {len(original):,}"
    )

    print(f"Blocked ambiguous versions: {blocked:,}")

    print("\nCOMPANY COVERAGE")
    print(coverage.to_string(index=False))

    print("\nREPORTS GENERATED")

    for filename in outputs:
        print(OUTPUT_DIR / filename)

    print("\nVALIDATION SUMMARY")
    print("Debt component reconciliation: PASSED")
    print("Financial lineage reconstruction: PASSED")
    print("Same-filing enforcement: PASSED")
    print("Reporting period validation: PASSED")
    print("Point-in-time availability: PASSED")
    print("Version interval validation: PASSED")
    print("Provisional evidence labels: PRESERVED")
    print("Missing values imputed: 0")
    print("Existing financial datasets modified: 0")
    print("Evidence approvals created: 0")
    print("Database records inserted: 0")
    print("Network requests: 0")

    print("\nSupplemental debt recovery: COMPLETED")


if __name__ == "__main__":
    main()