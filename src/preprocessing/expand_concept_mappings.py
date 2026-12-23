
import csv
from pathlib import Path

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


CONFIG_DIR = PROJECT_ROOT / "config"
MAPPING_PATH = CONFIG_DIR / "concept_mappings.csv"
CONCEPT_PATH = CONFIG_DIR / "financial_concepts.csv"

INVENTORY_PATH = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "xbrl_concept_inventory.csv"
)

COLUMNS = [
    "concept_code",
    "taxonomy",
    "xbrl_tag",
    "priority",
    "sign_multiplier",
    "mapping_notes",
]

NEW_MAPPINGS = [
    (
        "noncurrent_liabilities",
        "LiabilitiesNoncurrent",
        1,
        "Total noncurrent liabilities",
    ),
    (
        "cash_and_short_term_investments",
        "CashCashEquivalentsAndShortTermInvestments",
        1,
        "Combined cash equivalents and short-term investments",
    ),
    (
        "short_term_borrowings",
        "ShortTermBorrowings",
        1,
        "Verify overlap with commercial paper",
    ),
    (
        "current_long_term_debt",
        "LongTermDebtCurrent",
        1,
        "Current maturities excluding capital leases",
    ),
    (
        "total_long_term_debt",
        "LongTermDebt",
        1,
        "Verify inclusion of current maturities",
    ),
    (
        "commercial_paper",
        "CommercialPaper",
        1,
        "Do not add when already included in borrowings",
    ),
    (
        "current_debt_and_lease_obligations",
        "LongTermDebtAndCapitalLeaseObligationsCurrent",
        1,
        "Combined current long-term debt and lease obligations",
    ),
    (
        "current_finance_lease_liabilities",
        "FinanceLeaseLiabilityCurrent",
        1,
        "Discounted current finance lease liability",
    ),
    (
        "current_finance_lease_liabilities",
        "CapitalLeaseObligationsCurrent",
        2,
        "Historical current capital lease liability",
    ),
    (
        "noncurrent_finance_lease_liabilities",
        "FinanceLeaseLiabilityNoncurrent",
        1,
        "Discounted noncurrent finance lease liability",
    ),
    (
        "noncurrent_finance_lease_liabilities",
        "CapitalLeaseObligationsNoncurrent",
        2,
        "Historical noncurrent capital lease liability",
    ),
    (
        "interest_expense_debt",
        "InterestExpenseDebt",
        1,
        "Interest expense specifically attributable to debt",
    ),
    (
        "short_term_investments",
        "MarketableSecuritiesCurrent",
        2,
        "Conditional use only when equivalent to total short-term investments",
    ),
]


def expand_mappings():
    mappings = pd.read_csv(
        MAPPING_PATH,
        keep_default_na=False,
    )

    concepts = pd.read_csv(
        CONCEPT_PATH,
        keep_default_na=False,
    )

    inventory = pd.read_csv(
        INVENTORY_PATH,
        keep_default_na=False,
    )

    if list(mappings.columns) != COLUMNS:
        raise ValueError("Unexpected mapping columns.")

    original_count = len(mappings)

    additions = pd.DataFrame(
        [
            {
                "concept_code": concept,
                "taxonomy": "us-gaap",
                "xbrl_tag": tag,
                "priority": priority,
                "sign_multiplier": 1,
                "mapping_notes": notes,
            }
            for concept, tag, priority, notes in NEW_MAPPINGS
        ],
        columns=COLUMNS,
    )

    key_columns = [
        "concept_code",
        "taxonomy",
        "xbrl_tag",
    ]

    existing_keys = set(
        mappings[key_columns].itertuples(
            index=False,
            name=None,
        )
    )

    additions = additions.loc[
        [
            key not in existing_keys
            for key in additions[key_columns].itertuples(
                index=False,
                name=None,
            )
        ]
    ]

    updated = pd.concat(
        [mappings, additions],
        ignore_index=True,
    )

    if updated.duplicated(key_columns).any():
        raise ValueError("Duplicate mappings detected.")

    if not updated["concept_code"].isin(
        concepts["concept_code"]
    ).all():
        raise ValueError("Invalid concept references.")

    inventory_keys = set(
        inventory[["taxonomy", "xbrl_tag"]].itertuples(
            index=False,
            name=None,
        )
    )

    for key in updated[
        ["taxonomy", "xbrl_tag"]
    ].itertuples(index=False, name=None):
        if key not in inventory_keys:
            raise ValueError(f"Unknown XBRL tag: {key}")

    if updated.eq("").any().any():
        raise ValueError("Empty mapping fields detected.")

    if not updated["priority"].ge(1).all():
        raise ValueError("Invalid mapping priorities.")

    if not updated["sign_multiplier"].isin([1, -1]).all():
        raise ValueError("Invalid sign multipliers.")

    if set(updated["concept_code"]) != set(
        concepts["concept_code"]
    ):
        raise ValueError("Unmapped financial concepts.")

    temp_path = MAPPING_PATH.with_suffix(".csv.tmp")

    with temp_path.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=COLUMNS,
        )

        writer.writeheader()
        writer.writerows(updated.to_dict("records"))

    verified = pd.read_csv(
        temp_path,
        keep_default_na=False,
    )

    pd.testing.assert_frame_equal(updated, verified)

    temp_path.replace(MAPPING_PATH)

    print(f"Original mappings: {original_count}")
    print(f"New mappings added: {len(additions)}")
    print(f"Total mappings: {len(verified)}")

    print(
        "Mapped financial concepts:",
        verified["concept_code"].nunique(),
    )

    print(
        "Duplicate mappings:",
        verified.duplicated(key_columns).sum(),
    )

    print("Unmapped financial concepts: 0")
    print("Invalid concept references: 0")
    print("Unknown XBRL tags: 0")
    print("Raw files modified: 0")
    print("Database records inserted: 0")
    print("\nMapping expansion: COMPLETED")


if __name__ == "__main__":
    expand_mappings()
