
from collections import defaultdict
from pathlib import Path

import pandas as pd

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT,
    flatten_dataset,
)


CONFIG_DIR = PROJECT_ROOT / "config"
REPORT_DIR = PROJECT_ROOT / "reports" / "data_quality"

START_YEAR = 2015
END_YEAR = 2025

ELIGIBLE_FORMS = {
    "10-K",
    "10-Q",
    "10-K/A",
    "10-Q/A",
}


def load_configuration():
    concepts = pd.read_csv(
        CONFIG_DIR / "financial_concepts.csv",
        keep_default_na=False,
    )

    mappings = pd.read_csv(
        CONFIG_DIR / "concept_mappings.csv",
        keep_default_na=False,
    )

    if concepts["concept_code"].duplicated().any():
        raise ValueError("Duplicate financial concept codes.")

    if mappings.duplicated(
        ["concept_code", "taxonomy", "xbrl_tag"]
    ).any():
        raise ValueError("Duplicate concept mappings.")

    if not mappings["concept_code"].isin(
        concepts["concept_code"]
    ).all():
        raise ValueError("Invalid concept references.")

    if not mappings["sign_multiplier"].isin([1, -1]).all():
        raise ValueError("Invalid sign multipliers.")

    if not mappings["priority"].ge(1).all():
        raise ValueError("Invalid mapping priorities.")

    merged = mappings.merge(
        concepts,
        on="concept_code",
        validate="many_to_one",
    )

    lookup = defaultdict(list)

    for mapping in merged.to_dict("records"):
        key = (
            mapping["taxonomy"],
            mapping["xbrl_tag"],
        )
        lookup[key].append(mapping)

    return concepts, mappings, lookup


def validate_coverage():
    concepts, mappings, lookup = load_configuration()

    coverage = defaultdict(
        lambda: {
            "candidate_observations": 0,
            "eligible_observations": 0,
            "unit_mismatches": 0,
            "period_type_mismatches": 0,
            "ineligible_forms": 0,
            "invalid_chronology": 0,
            "unique_periods": set(),
            "years": set(),
            "matched_tags": set(),
        }
    )

    companies = []
    raw_observations = 0

    for company, records in flatten_dataset():
        ticker = company["ticker"]
        companies.append(ticker)

        raw_observations += len(records)

        print(f"Inspecting {ticker}: {len(records):,} records")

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
                concept = mapping["concept_code"]

                result = coverage[(ticker, concept)]
                result["candidate_observations"] += 1

                if record["unit"] != mapping["expected_unit"]:
                    result["unit_mismatches"] += 1
                    continue

                actual_period_type = (
                    "instant" if start is None else "duration"
                )

                if actual_period_type != mapping["period_type"]:
                    result["period_type_mismatches"] += 1
                    continue

                if record["form_type"] not in ELIGIBLE_FORMS:
                    result["ineligible_forms"] += 1
                    continue

                if (
                    record["filing_date"] < end
                    or (start is not None and start > end)
                ):
                    result["invalid_chronology"] += 1
                    continue

                result["eligible_observations"] += 1
                result["unique_periods"].add((start, end))
                result["years"].add(end.year)
                result["matched_tags"].add(record["xbrl_tag"])

    rows = []

    for ticker in companies:
        for concept in concepts.to_dict("records"):
            code = concept["concept_code"]
            result = coverage[(ticker, code)]

            years = result["years"]

            missing_years = sorted(
                set(range(START_YEAR, END_YEAR + 1)) - years
            )

            rows.append({
                "ticker": ticker,
                "concept_code": code,
                "statement_type": concept["statement_type"],
                "period_type": concept["period_type"],
                "candidate_observations":
                    result["candidate_observations"],
                "eligible_observations":
                    result["eligible_observations"],
                "unit_mismatches":
                    result["unit_mismatches"],
                "period_type_mismatches":
                    result["period_type_mismatches"],
                "ineligible_forms":
                    result["ineligible_forms"],
                "invalid_chronology":
                    result["invalid_chronology"],
                "unique_reporting_periods":
                    len(result["unique_periods"]),
                "years_covered": len(years),
                "missing_years":
                    ", ".join(map(str, missing_years)),
                "matched_tags":
                    ", ".join(sorted(result["matched_tags"])),
                "has_eligible_data":
                    result["eligible_observations"] > 0,
            })

    report = pd.DataFrame(rows)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    report_path = REPORT_DIR / "mapping_coverage.csv"
    report.to_csv(report_path, index=False)

    matrix = report.pivot(
        index="concept_code",
        columns="ticker",
        values="unique_reporting_periods",
    )

    matrix_path = REPORT_DIR / "mapping_coverage_matrix.csv"
    matrix.to_csv(matrix_path)

    summary = (
        report.groupby("ticker")
        .agg(
            total_concepts=("concept_code", "count"),
            available_concepts=("has_eligible_data", "sum"),
            eligible_observations=("eligible_observations", "sum"),
        )
        .reset_index()
    )

    summary["missing_concepts"] = (
        summary["total_concepts"]
        - summary["available_concepts"]
    )

    summary["coverage_percent"] = (
        summary["available_concepts"]
        / summary["total_concepts"]
        * 100
    ).round(2)

    summary_path = REPORT_DIR / "mapping_coverage_summary.csv"
    summary.to_csv(summary_path, index=False)

    print("\n" + "=" * 75)
    print("COMPANY-LEVEL MAPPING COVERAGE")
    print("=" * 75)
    print(summary.to_string(index=False))

    print("\n" + "=" * 75)
    print("CONCEPT COVERAGE MATRIX")
    print("=" * 75)
    print(matrix.to_string())

    print("\n" + "=" * 75)
    print("MISSING COMPANY-CONCEPT COMBINATIONS")
    print("=" * 75)

    missing = report.loc[
        ~report["has_eligible_data"],
        ["ticker", "concept_code"],
    ]

    print(missing.to_string(index=False))

    print("\n" + "=" * 75)
    print("VALIDATION SUMMARY")
    print("=" * 75)

    print(f"Companies: {len(companies)}")
    print(f"Financial concepts: {len(concepts)}")
    print(f"Configured mappings: {len(mappings)}")
    print(f"Raw observations inspected: {raw_observations:,}")
    print(f"Company-concept combinations: {len(report)}")

    print(
        "Available combinations:",
        int(report["has_eligible_data"].sum()),
    )

    print(f"Missing combinations: {len(missing)}")

    for column in [
        "candidate_observations",
        "eligible_observations",
        "unit_mismatches",
        "period_type_mismatches",
        "ineligible_forms",
        "invalid_chronology",
    ]:
        print(
            f"{column.replace('_', ' ').capitalize()}: "
            f"{report[column].sum():,}"
        )

    print("\nReports generated:")
    print(report_path)
    print(matrix_path)
    print(summary_path)

    print("\nRaw files modified: 0")
    print("SEC API requests made: 0")
    print("Database records inserted: 0")
    print("\nMapping coverage inspection: COMPLETED")


if __name__ == "__main__":
    validate_coverage()
