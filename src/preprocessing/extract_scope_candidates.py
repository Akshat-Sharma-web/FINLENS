
import argparse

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

WORKLIST_PATH = (
    REPORT_DIR / "scope_verification_worklist.csv"
)

OUTPUT_DIR = REPORT_DIR / "scope_candidates"


def extract_candidates(review_id):
    worklist = pd.read_csv(
        WORKLIST_PATH,
        keep_default_na=False,
    )

    selected = worklist.loc[
        worklist["review_id"] == review_id
    ]

    if len(selected) != 1:
        raise ValueError(
            f"Expected exactly one review item: {review_id}"
        )

    review = selected.iloc[0]

    concepts, mappings, lookup = load_configuration()

    engine = MappingPolicyEngine()

    ticker = review["ticker"]
    concept = review["concept_code"]
    taxonomy = review["taxonomy"]
    tag = review["xbrl_tag"]

    matching_mappings = [
        mapping
        for mapping in lookup.get((taxonomy, tag), [])
        if mapping["concept_code"] == concept
    ]

    if len(matching_mappings) != 1:
        raise ValueError("Mapping configuration mismatch.")

    mapping = matching_mappings[0]

    decision = engine.evaluate(
        concept,
        taxonomy,
        tag,
        scope_verified=False,
    )

    if decision.status != (
        MappingStatus.SCOPE_VERIFICATION_REQUIRED
    ):
        raise ValueError(
            "Selected mapping does not require scope verification."
        )

    rows = []

    for company, records in flatten_dataset():

        if company["ticker"] != ticker:
            continue

        for record in records:

            if record["taxonomy"] != taxonomy:
                continue

            if record["xbrl_tag"] != tag:
                continue

            start = record["period_start"]
            end = record["period_end"]
            filed = record["filing_date"]

            if not START_YEAR <= end.year <= END_YEAR:
                continue

            if record["unit"] != mapping["expected_unit"]:
                continue

            period_type = (
                "instant" if start is None else "duration"
            )

            if period_type != mapping["period_type"]:
                continue

            if record["form_type"] not in ELIGIBLE_FORMS:
                continue

            if filed < end:
                continue

            if start is not None and start > end:
                continue

            accession = record["accession_number"]
            cik = record["cik"]

            archive_url = (
                "https://www.sec.gov/Archives/edgar/data/"
                f"{int(cik)}/"
                f"{accession.replace('-', '')}/"
                f"{accession}-index.htm"
            )

            rows.append({
                "review_id": review_id,
                "ticker": ticker,
                "cik": cik,
                "concept_code": concept,
                "taxonomy": taxonomy,
                "xbrl_tag": tag,
                "unit": record["unit"],
                "reported_value": str(
                    record["reported_value"]
                ),
                "period_start": (
                    start.isoformat() if start else ""
                ),
                "period_end": end.isoformat(),
                "filing_date": filed.isoformat(),
                "form_type": record["form_type"],
                "accession_number": accession,
                "source_record_hash": (
                    record["source_record_hash"]
                ),
                "source_file_hash": (
                    record["source_file_hash"]
                ),
                "filing_index_url": archive_url,
                "verification_status": "pending",
            })

        break

    candidates = pd.DataFrame(rows)

    if candidates.empty:
        raise ValueError("No matching observations found.")

    expected = int(review["observation_count"])

    if len(candidates) != expected:
        raise ValueError(
            f"Observation count mismatch: "
            f"expected {expected}, found {len(candidates)}"
        )

    candidates = candidates.sort_values(
        [
            "period_end",
            "period_start",
            "filing_date",
            "accession_number",
            "source_record_hash",
        ]
    ).reset_index(drop=True)

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_path = OUTPUT_DIR / f"{review_id}_candidates.csv"

    if output_path.exists():
        raise FileExistsError(
            f"Candidate report already exists: {output_path}"
        )

    candidates.to_csv(output_path, index=False)

    unique_periods = candidates[
        ["period_start", "period_end"]
    ].drop_duplicates()

    print("=" * 75)
    print("SCOPE VERIFICATION CANDIDATES")
    print("=" * 75)

    print(f"Review ID: {review_id}")
    print(f"Company: {ticker}")
    print(f"Financial concept: {concept}")
    print(f"XBRL tag: {tag}")
    print(f"Policy: {decision.policy_code}")

    print("\nSAMPLE OBSERVATIONS")

    print(
        candidates[
            [
                "period_start",
                "period_end",
                "reported_value",
                "filing_date",
                "form_type",
                "accession_number",
            ]
        ].head(15).to_string(index=False)
    )

    print("\nFILING TYPE DISTRIBUTION")

    print(
        candidates["form_type"]
        .value_counts()
        .to_string()
    )

    print("\nVALIDATION SUMMARY")
    print(f"Expected observations: {expected}")
    print(f"Extracted observations: {len(candidates)}")
    print(f"Unique reporting periods: {len(unique_periods)}")

    print(
        "Unique filing accessions:",
        candidates["accession_number"].nunique(),
    )

    print(
        "Earliest reporting end:",
        candidates["period_end"].min(),
    )

    print(
        "Latest reporting end:",
        candidates["period_end"].max(),
    )

    print("Approved observations: 0")
    print("Evidence registry modified: 0")
    print("Raw files modified: 0")
    print("SEC API requests made: 0")
    print("Database records inserted: 0")

    print(f"\nReport generated:\n{output_path}")

    print("\nScope candidate extraction: COMPLETED")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--review-id",
        required=True,
    )

    args = parser.parse_args()

    extract_candidates(args.review_id)
