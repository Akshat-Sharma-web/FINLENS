"""Download and cache SEC EDGAR financial facts for FINLENS."""

import argparse
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

from src.ingestion.sec_client import SECClient
from src.ingestion.cache import FinancialDataCache


PROJECT_ROOT = Path(__file__).resolve().parents[2]

REGISTRY_PATH = PROJECT_ROOT / "config" / "pilot_companies.csv"
RAW_DIR = PROJECT_ROOT / "data" / "raw" / "companyfacts"


def download_company_facts(refresh=False):
    """Retrieve financial facts using persistent local caching."""

    cache = FinancialDataCache(root=RAW_DIR)

    companies = pd.read_csv(
        REGISTRY_PATH,
        dtype={"ticker": str, "cik": str}
    )

    manifest_path = RAW_DIR / "download_manifest.csv"

    previous_manifest = {}

    if manifest_path.exists():

        previous = pd.read_csv(
            manifest_path,
            dtype={"cik": str},
            keep_default_na=False
        )

        previous_manifest = {
            row["cik"]: row
            for row in previous.to_dict("records")
        }

    results = []
    api_fetches = 0

    with SECClient() as client:

        for company in companies.itertuples(index=False):

            ticker = company.ticker
            cik = client.normalize_cik(company.cik)

            print(f"\nProcessing {ticker} ({cik})...")

            source_url = (
                f"{client.base_url}/api/xbrl/"
                f"companyfacts/CIK{cik}.json"
            )

            try:

                previous_record = previous_manifest.get(cik, {})

                if cache.exists(cik) and not refresh:

                    facts = cache.load(cik)

                    metadata = cache.metadata(cik)

                    previous_hash = previous_record.get(
                        "sha256", ""
                    )

                    if (
                        previous_hash
                        and previous_hash != metadata["sha256"]
                    ):
                        raise ValueError(
                            "Cached file checksum mismatch."
                        )

                    retrieval_mode = "CACHE"

                    retrieved_at = previous_record.get(
                        "retrieved_at_utc", ""
                    )

                else:

                    api_fetches += 1

                    facts = client.get_company_facts(cik)

                    cache.save(cik, facts)

                    metadata = cache.metadata(cik)

                    retrieved_at = datetime.now(
                        timezone.utc
                    ).isoformat()

                    retrieval_mode = (
                        "REFRESH" if refresh else "DOWNLOAD"
                    )

                concepts = facts["facts"]["us-gaap"]

                observations = sum(
                    len(records)
                    for concept in concepts.values()
                    for records in concept.get("units", {}).values()
                )

                size_mb = metadata["size_bytes"] / (1024 ** 2)

                output_path = RAW_DIR / metadata["file_name"]

                results.append({
                    "ticker": ticker,
                    "cik": cik,
                    "company_name": facts["entityName"],
                    "sector": company.sector,
                    "source_url": source_url,
                    "retrieved_at_utc": retrieved_at,
                    "processed_at_utc": datetime.now(
                        timezone.utc
                    ).isoformat(),
                    "financial_concepts": len(concepts),
                    "raw_observations": observations,
                    "file_size_mb": round(size_mb, 2),
                    "size_bytes": metadata["size_bytes"],
                    "sha256": metadata["sha256"],
                    "file_path": output_path.relative_to(
                        PROJECT_ROOT
                    ).as_posix(),
                    "retrieval_mode": retrieval_mode,
                    "status": "SUCCESS",
                    "error": ""
                })

                print("Company:", facts["entityName"])
                print("Retrieval mode:", retrieval_mode)
                print("Financial concepts:", len(concepts))
                print("Raw observations:", observations)
                print(f"File size: {size_mb:.2f} MB")
                print("Status: SUCCESS")

            except (
                requests.RequestException,
                ValueError,
                KeyError,
                OSError,
                TypeError
            ) as error:

                results.append({
                    "ticker": ticker,
                    "cik": cik,
                    "company_name": company.company_name,
                    "sector": company.sector,
                    "source_url": source_url,
                    "retrieved_at_utc": "",
                    "processed_at_utc": datetime.now(
                        timezone.utc
                    ).isoformat(),
                    "financial_concepts": None,
                    "raw_observations": None,
                    "file_size_mb": None,
                    "size_bytes": None,
                    "sha256": "",
                    "file_path": "",
                    "retrieval_mode": "FAILED",
                    "status": "FAILED",
                    "error": str(error)
                })

                print("Status: FAILED")
                print("Error:", error)

    manifest = pd.DataFrame(results)

    successful = manifest["status"].eq("SUCCESS").sum()
    failed = manifest["status"].eq("FAILED").sum()

    cached = manifest["retrieval_mode"].eq("CACHE").sum()

    if failed == 0:

        temporary_path = manifest_path.with_suffix(".csv.tmp")

        manifest.to_csv(temporary_path, index=False)

        temporary_path.replace(manifest_path)

    else:

        failure_path = RAW_DIR / "failed_run_manifest.csv"

        manifest.to_csv(failure_path, index=False)

        print("\nFailure report:", failure_path)

        print("Previous successful manifest preserved.")

    print("\n" + "=" * 70)
    print("FINLENS - DATA INGESTION SUMMARY")
    print("=" * 70)

    print(
        manifest[
            [
                "ticker",
                "financial_concepts",
                "raw_observations",
                "retrieval_mode",
                "status"
            ]
        ].to_string(index=False)
    )

    print("\nCompanies requested:", len(companies))
    print("Successful retrievals:", successful)
    print("Failed retrievals:", failed)
    print("Cache hits:", cached)
    print("SEC company fetches initiated:", api_fetches)

    print(
        "Total raw observations:",
        int(manifest["raw_observations"].sum())
    )

    print(
        "Total data size:",
        round(manifest["size_bytes"].sum() / (1024 ** 2), 2),
        "MiB"
    )

    print("Manifest:", manifest_path)

    if failed:
        print("Data ingestion: INCOMPLETE")
        return 1

    print("Data ingestion: PASSED")
    return 0


if __name__ == "__main__":

    parser = argparse.ArgumentParser(
        description="FINLENS SEC EDGAR data ingestion"
    )

    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Retrieve updated financial facts from SEC EDGAR."
    )

    args = parser.parse_args()

    raise SystemExit(
        download_company_facts(refresh=args.refresh)
    )
