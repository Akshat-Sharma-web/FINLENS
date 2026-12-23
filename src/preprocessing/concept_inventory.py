
"""Generate an inventory of available SEC XBRL concepts."""

import hashlib
import json

from collections import defaultdict

import pandas as pd

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT,
    RAW_DIR,
    load_manifest
)


REPORT_DIR = PROJECT_ROOT / "reports" / "data_quality"

OUTPUT_PATH = REPORT_DIR / "xbrl_concept_inventory.csv"

START_YEAR = 2015
END_YEAR = 2025


def generate_inventory():

    inventory = defaultdict(lambda: {
        "labels": set(),
        "descriptions": set(),
        "companies": set(),
        "target_companies": set(),
        "units": set(),
        "observations": 0,
        "target_observations": 0,
        "instant_observations": 0,
        "duration_observations": 0,
        "earliest_end": None,
        "latest_end": None
    })

    total_observations = 0

    for company in load_manifest():

        ticker = company["ticker"]
        cik = company["cik"]

        path = RAW_DIR / f"CIK{cik}.json"

        content = path.read_bytes()

        actual_hash = hashlib.sha256(
            content
        ).hexdigest()

        if actual_hash != company["sha256"].lower():
            raise ValueError(
                f"Checksum mismatch: {ticker}"
            )

        payload = json.loads(content)

        concepts = payload["facts"]["us-gaap"]

        company_observations = 0

        for tag, details in concepts.items():

            item = inventory[tag]

            if details.get("label"):
                item["labels"].add(details["label"])

            if details.get("description"):
                item["descriptions"].add(
                    details["description"]
                )

            for unit, observations in details["units"].items():

                if not observations:
                    continue

                item["companies"].add(ticker)
                item["units"].add(unit)

                for observation in observations:

                    item["observations"] += 1
                    company_observations += 1

                    end = observation["end"]
                    year = int(end[:4])

                    if observation.get("start") is None:
                        item["instant_observations"] += 1
                    else:
                        item["duration_observations"] += 1

                    if (
                        item["earliest_end"] is None
                        or end < item["earliest_end"]
                    ):
                        item["earliest_end"] = end

                    if (
                        item["latest_end"] is None
                        or end > item["latest_end"]
                    ):
                        item["latest_end"] = end

                    if START_YEAR <= year <= END_YEAR:

                        item["target_observations"] += 1

                        item["target_companies"].add(
                            ticker
                        )

        expected = int(company["raw_observations"])

        if company_observations != expected:
            raise ValueError(
                f"{ticker}: observation count mismatch."
            )

        total_observations += company_observations

        print(
            f"{ticker:5} | "
            f"{len(concepts):>4} concepts | "
            f"{company_observations:>7,} observations"
        )

    rows = []

    for tag, item in inventory.items():

        rows.append({
            "taxonomy": "us-gaap",
            "xbrl_tag": tag,
            "labels": " | ".join(
                sorted(item["labels"])
            ),
            "descriptions": " | ".join(
                sorted(item["descriptions"])
            ),
            "company_count": len(item["companies"]),
            "companies": ", ".join(
                sorted(item["companies"])
            ),
            "target_company_count": len(
                item["target_companies"]
            ),
            "target_companies": ", ".join(
                sorted(item["target_companies"])
            ),
            "units": ", ".join(
                sorted(item["units"])
            ),
            "observations": item["observations"],
            "target_observations": item[
                "target_observations"
            ],
            "instant_observations": item[
                "instant_observations"
            ],
            "duration_observations": item[
                "duration_observations"
            ],
            "earliest_period_end": item["earliest_end"],
            "latest_period_end": item["latest_end"]
        })

    df = pd.DataFrame(rows)

    df = df.sort_values(
        by=[
            "target_company_count",
            "target_observations",
            "xbrl_tag"
        ],
        ascending=[False, False, True]
    ).reset_index(drop=True)

    if int(df["observations"].sum()) != total_observations:
        raise ValueError("Inventory observation count mismatch.")

    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    df.to_csv(
        OUTPUT_PATH,
        index=False,
        encoding="utf-8"
    )

    print("\nCONCEPT INVENTORY SUMMARY")
    print("-" * 65)

    print(f"Distinct XBRL concepts: {len(df):,}")

    print(
        f"Total observations: "
        f"{df['observations'].sum():,}"
    )

    print(
        f"Target-period observations: "
        f"{df['target_observations'].sum():,}"
    )

    print(
        "Concepts available in all six companies:",
        int((df["company_count"] == 6).sum())
    )

    print(
        "Concepts available in all six companies "
        "during target period:",
        int((df["target_company_count"] == 6).sum())
    )

    print(
        "Concepts with both instant and duration observations:",
        int((
            (df["instant_observations"] > 0)
            & (df["duration_observations"] > 0)
        ).sum())
    )

    print("\nTOP 25 CONCEPTS BY TARGET COVERAGE")

    print(
        df[[
            "xbrl_tag",
            "target_company_count",
            "target_observations",
            "units"
        ]].head(25).to_string(index=False)
    )

    print("\nInventory saved to:", OUTPUT_PATH)

    print("Raw files modified: 0")
    print("SEC API requests made: 0")
    print("Database records inserted: 0")

    print("\nXBRL concept inventory: COMPLETED")

    return df


if __name__ == "__main__":
    generate_inventory()
