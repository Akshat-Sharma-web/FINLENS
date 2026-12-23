
"""Investigate additional XBRL tags for incomplete mappings."""

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


REPORT_DIR = PROJECT_ROOT / "reports" / "data_quality"

INVENTORY_PATH = REPORT_DIR / "xbrl_concept_inventory.csv"

OUTPUT_PATH = REPORT_DIR / "additional_mapping_candidates.csv"


SEARCH_GROUPS = {

    "revenue": (
        r"Revenue|NetSales"
    ),

    "cost_of_revenue": (
        r"CostOfRevenue|CostOfGoods|CostOfSales|CostOfServices"
    ),

    "interest_expense": (
        r"InterestExpense|InterestAndDebt|InterestPaid"
    ),

    "liabilities_and_equity": (
        r"^Liabilities|^StockholdersEquity|NoncontrollingInterest"
    ),

    "current_assets": (
        r"AssetsCurrent|CurrentAssets"
    ),

    "current_liabilities": (
        r"LiabilitiesCurrent|CurrentLiabilities"
    ),

    "receivables": (
        r"Receivable"
    ),

    "payables": (
        r"Payable"
    ),

    "short_term_investments": (
        r"ShortTermInvestment|MarketableSecurit|"
        r"AvailableForSale|TradingSecurit"
    ),

    "debt": (
        r"Debt|Borrowing|CommercialPaper|"
        r"FinanceLeaseLiabilit|CapitalLeaseObligation"
    ),

    "depreciation_amortization": (
        r"Depreciation|Amortization|Depletion"
    )
}


def inspect_additional_candidates():

    inventory = pd.read_csv(
        INVENTORY_PATH,
        keep_default_na=False
    )

    # Retain monetary concepts with target-period coverage.

    inventory = inventory[
        inventory["units"].str.split(", ").apply(
            lambda units: "USD" in units
        )
        & (inventory["target_observations"] > 0)
    ].copy()

    results = []

    for group, pattern in SEARCH_GROUPS.items():

        matches = inventory[
            inventory["xbrl_tag"].str.contains(
                pattern,
                case=False,
                regex=True,
                na=False
            )
        ].copy()

        matches = matches.sort_values(
            [
                "target_company_count",
                "target_observations"
            ],
            ascending=False
        )

        matches.insert(
            0,
            "search_group",
            group
        )

        results.append(matches)

        print("\n" + "=" * 75)
        print(group.upper())
        print("=" * 75)

        print(f"Matching concepts: {len(matches)}")

        print(
            matches[[
                "xbrl_tag",
                "target_companies",
                "target_observations"
            ]].head(20).to_string(index=False)
        )

    report = pd.concat(
        results,
        ignore_index=True
    )

    report.to_csv(
        OUTPUT_PATH,
        index=False,
        encoding="utf-8"
    )

    print("\n" + "=" * 75)
    print("ADDITIONAL CANDIDATE SUMMARY")
    print("=" * 75)

    print("Search groups:", len(SEARCH_GROUPS))

    print("Candidate group-tag combinations:", len(report))

    print(
        "Distinct candidate tags:",
        report["xbrl_tag"].nunique()
    )

    print("\nReport saved to:", OUTPUT_PATH)

    print("Raw files modified: 0")
    print("SEC API requests made: 0")
    print("Database records inserted: 0")

    print("\nAdditional candidate inspection: COMPLETED")

    return report


if __name__ == "__main__":
    inspect_additional_candidates()
