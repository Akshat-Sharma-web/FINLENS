
import argparse
import json

from collections import Counter
from pathlib import Path

import pandas as pd

from src.ingestion.filing_archive import FilingArchiveClient
from src.ingestion.xbrl_instance import XBRLInstanceLoader

from src.preprocessing.flatten_facts import flatten_dataset
from src.preprocessing.xbrl_context import XBRLContextEngine
from src.preprocessing.xbrl_units import XBRLUnitEngine
from src.preprocessing.xbrl_facts import XBRLFactEngine


PROJECT_ROOT = Path(__file__).resolve().parents[2]

WORKLIST_DIR = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "mapping_verification"
)

WORKLIST_PATH = (
    WORKLIST_DIR
    / "representative_verification_worklist.csv"
)

OUTPUT_DIR = WORKLIST_DIR / "batch_verification"


def load_worklist(all_filings=False):

    worklist = pd.read_csv(
        WORKLIST_PATH,
        dtype=str,
        keep_default_na=False,
    )

    required = {
        "review_id",
        "ticker",
        "cik",
        "concept_code",
        "xbrl_tag",
        "accession_number",
        "source_record_hash",
        "priority",
    }

    missing = required - set(worklist.columns)

    if missing:
        raise ValueError(
            f"Missing worklist columns: {sorted(missing)}"
        )

    worklist["priority"] = (
        worklist["priority"].astype(int)
    )

    worklist = worklist.sort_values(
        ["priority", "ticker", "filing_date"]
    )

    filings = (
        worklist.groupby(
            ["ticker", "cik", "accession_number"],
            as_index=False,
        )
        .agg(
            priority=("priority", "min"),
            observations=("review_id", "count"),
        )
        .sort_values(
            ["priority", "observations", "ticker"],
            ascending=[True, False, True],
        )
    )

    if not all_filings:

        filings = filings.drop_duplicates(
            subset=["ticker"],
            keep="first",
        )

    selected = worklist.merge(
        filings[
            ["ticker", "cik", "accession_number"]
        ],
        on=["ticker", "cik", "accession_number"],
        how="inner",
        validate="many_to_one",
    )

    return selected, filings


def build_observation_index(worklist):

    requested = {
        (
            row.cik,
            row.accession_number,
            row.source_record_hash,
        )
        for row in worklist.itertuples(index=False)
    }

    index = {}

    for company, records in flatten_dataset():

        for record in records:

            key = (
                record["cik"],
                record["accession_number"],
                record["source_record_hash"],
            )

            if key not in requested:
                continue

            index.setdefault(key, []).append(record)

    return index


def verify_filing(
    loader,
    ticker,
    cik,
    accession,
    rows,
    observation_index,
):

    instance = loader.load(cik, accession)

    contexts = XBRLContextEngine(
        instance.content
    )

    units = XBRLUnitEngine(contexts)

    engine = XBRLFactEngine(
        contexts,
        units,
        cik=cik,
        accession_number=accession,
        document_sha256=instance.document_sha256,
    )

    _, invalid_units = (
        units.validate_fact_references()
    )

    if invalid_units:
        raise ValueError(
            "Invalid unit references detected."
        )

    results = []

    for row in rows.to_dict("records"):

        result = dict(row)

        result.update({
            "document_filename": instance.filename,
            "document_sha256": instance.document_sha256,
            "retrieval_method": instance.retrieval_method,
            "document_source_url": instance.source_url,
            "match_status": "",
            "match_reason": "",
            "matched_fact_count": 0,
            "matched_fact_positions": "[]",
            "matched_fact_values": "[]",
            "matched_context_ids": "[]",
            "matched_fact_decimals": "[]",
            "semantic_verification_status": "pending",
        })

        key = (
            cik,
            accession,
            row["source_record_hash"],
        )

        observations = observation_index.get(
            key, []
        )

        observations = [
            observation
            for observation in observations
            if observation["xbrl_tag"] == row["xbrl_tag"]
            and observation["unit"] == "USD"
        ]

        if len(observations) != 1:

            result["match_status"] = (
                "observation_resolution_failed"
            )

            result["match_reason"] = (
                f"Expected one source observation; "
                f"found {len(observations)}."
            )

            results.append(result)
            continue

        match = engine.match_observation(
            observations[0]
        )

        result.update({
            "match_status": match.status.value,
            "match_reason": match.reason,
            "matched_fact_count": len(match.matches),

            "matched_fact_positions": json.dumps([
                fact.document_position
                for fact in match.matches
            ]),

            "matched_fact_values": json.dumps([
                str(fact.value)
                for fact in match.matches
            ]),

            "matched_context_ids": json.dumps([
                fact.context.context_id
                for fact in match.matches
            ]),

            "matched_fact_decimals": json.dumps([
                fact.decimals
                for fact in match.matches
            ]),
        })

        results.append(result)

    return results


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--all",
        action="store_true",
        help="Process all representative filings.",
    )

    args = parser.parse_args()

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    worklist, filings = load_worklist(
        all_filings=args.all
    )

    observation_index = build_observation_index(
        worklist
    )

    mode = "full" if args.all else "pilot"

    print("=" * 70)
    print("AUTOMATED BATCH FINANCIAL FACT VERIFICATION")
    print("=" * 70)

    print(f"Mode: {mode}")
    print(f"Companies: {filings['ticker'].nunique()}")
    print(f"Filings selected: {len(filings)}")
    print(f"Observations selected: {len(worklist)}")

    all_results = []
    filing_results = []

    with FilingArchiveClient() as client:

        loader = XBRLInstanceLoader(client)

        for number, filing in enumerate(
            filings.itertuples(index=False),
            start=1,
        ):

            print(
                f"\n[{number}/{len(filings)}] "
                f"{filing.ticker} | "
                f"{filing.accession_number}"
            )

            rows = worklist[
                (worklist["cik"] == filing.cik)
                & (
                    worklist["accession_number"]
                    == filing.accession_number
                )
            ]

            try:

                results = verify_filing(
                    loader,
                    filing.ticker,
                    filing.cik,
                    filing.accession_number,
                    rows,
                    observation_index,
                )

                counts = Counter(
                    row["match_status"]
                    for row in results
                )

                all_results.extend(results)

                filing_results.append({
                    "ticker": filing.ticker,
                    "cik": filing.cik,
                    "accession_number": (
                        filing.accession_number
                    ),
                    "status": "completed",
                    "observations": len(results),
                    "exact_matches": counts[
                        "exact_match"
                    ],
                    "error": "",
                })

                print(f"Observations: {len(results)}")

                for status, count in sorted(
                    counts.items()
                ):

                    print(f"  {status}: {count}")

            except Exception as exc:

                print(
                    f"FAILED: "
                    f"{type(exc).__name__}: {exc}"
                )

                filing_results.append({
                    "ticker": filing.ticker,
                    "cik": filing.cik,
                    "accession_number": (
                        filing.accession_number
                    ),
                    "status": "failed",
                    "observations": len(rows),
                    "exact_matches": 0,
                    "error": str(exc),
                })

                for row in rows.to_dict("records"):

                    all_results.append({
                        **row,
                        "match_status": "filing_failed",
                        "match_reason": str(exc),
                        "matched_fact_count": 0,
                        "semantic_verification_status": (
                            "pending"
                        ),
                    })

        results_df = pd.DataFrame(all_results)

        filings_df = pd.DataFrame(filing_results)

        if len(results_df) != len(worklist):

            raise ValueError(
                "Verification result count mismatch."
            )

        if results_df["review_id"].duplicated().any():

            raise ValueError(
                "Duplicate verification result IDs."
            )

        summary = (
            results_df.groupby("match_status")
            .size()
            .reset_index(name="observations")
        )

        concept_summary = (
            results_df.groupby([
                "concept_code",
                "match_status",
            ])
            .size()
            .reset_index(name="observations")
        )

        reports = {
            f"{mode}_observation_results.csv": results_df,
            f"{mode}_filing_results.csv": filings_df,
            f"{mode}_verification_summary.csv": summary,
            f"{mode}_concept_summary.csv": concept_summary,
        }

        for filename, dataframe in reports.items():

            dataframe.to_csv(
                OUTPUT_DIR / filename,
                index=False,
            )

        exact_matches = (
            results_df["match_status"]
            == "exact_match"
        ).sum()

        completed_filings = (
            filings_df["status"] == "completed"
        ).sum()

        print("\n" + "=" * 70)
        print("BATCH VERIFICATION SUMMARY")
        print("=" * 70)

        print(summary.to_string(index=False))

        print(
            f"\nCompleted filings: "
            f"{completed_filings}/{len(filings)}"
        )

        print(
            f"Exact matches: "
            f"{exact_matches}/{len(results_df)}"
        )

        print(
            f"Exact-match rate: "
            f"{exact_matches / len(results_df):.2%}"
        )

        print(
            f"Network requests: "
            f"{client.network_requests}"
        )

        print(f"Cache hits: {client.cache_hits}")

        print("\nREPORTS GENERATED")

        for filename in reports:
            print(OUTPUT_DIR / filename)

        print("\nVALIDATION SUMMARY")
        print("Observation count validation: PASSED")
        print("Review ID uniqueness: PASSED")
        print("Mapping policies modified: 0")
        print("Evidence approvals: 0")
        print("Database records inserted: 0")

        print(
            "\nBatch financial fact verification: "
            "COMPLETED"
            if completed_filings == len(filings)
            else "\nBatch financial fact verification: PARTIAL"
        )


if __name__ == "__main__":
    main()
