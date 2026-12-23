
"""Inspect candidate XBRL mappings for FINLENS metrics."""

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


INVENTORY_PATH = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "xbrl_concept_inventory.csv"
)

OUTPUT_PATH = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "mapping_candidates.csv"
)


CANDIDATE_GROUPS = {

    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "SalesRevenueGoodsNet",
        "SalesRevenueServicesNet"
    ],

    "cost_of_revenue": [
        "CostOfRevenue",
        "CostOfGoodsAndServicesSold",
        "CostOfGoodsSold",
        "CostOfServices"
    ],

    "gross_profit": [
        "GrossProfit"
    ],

    "operating_income": [
        "OperatingIncomeLoss"
    ],

    "net_income": [
        "NetIncomeLoss",
        "ProfitLoss",
        "NetIncomeLossAvailableToCommonStockholdersBasic"
    ],

    "income_tax": [
        "IncomeTaxExpenseBenefit"
    ],

    "interest_expense": [
        "InterestExpense",
        "InterestExpenseDebt",
        "InterestAndDebtExpense",
        "InterestExpenseNonOperating",
        "InterestIncomeExpenseNonoperatingNet"
    ],

    "total_assets": [
        "Assets"
    ],

    "current_assets": [
        "AssetsCurrent"
    ],

    "total_liabilities": [
        "Liabilities"
    ],

    "current_liabilities": [
        "LiabilitiesCurrent"
    ],

    "stockholders_equity": [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    ],

    "cash_and_equivalents": [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        "Cash"
    ],

    "short_term_investments": [
        "ShortTermInvestments",
        "MarketableSecuritiesCurrent",
        "AvailableForSaleSecuritiesCurrent",
        "AvailableForSaleDebtSecuritiesCurrent"
    ],

    "accounts_receivable": [
        "AccountsReceivableNetCurrent",
        "ReceivablesNetCurrent",
        "AccountsNotesAndOtherReceivablesNetCurrent"
    ],

    "inventory": [
        "InventoryNet",
        "InventoryFinishedGoodsNetOfReserves"
    ],

    "accounts_payable": [
        "AccountsPayableCurrent",
        "AccountsPayableAndAccruedLiabilitiesCurrent"
    ],

    "short_term_debt": [
        "ShortTermBorrowings",
        "ShortTermDebtCurrent",
        "DebtCurrent",
        "CommercialPaper",
        "LongTermDebtCurrent",
        "LongTermDebtAndCapitalLeaseObligationsCurrent"
    ],

    "long_term_debt": [
        "LongTermDebtNoncurrent",
        "LongTermDebt",
        "LongTermDebtAndCapitalLeaseObligationsNoncurrent",
        "LongTermDebtAndFinanceLeaseObligationsNoncurrent"
    ],

    "retained_earnings": [
        "RetainedEarningsAccumulatedDeficit"
    ],

    "operating_cash_flow": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"
    ],

    "investing_cash_flow": [
        "NetCashProvidedByUsedInInvestingActivities",
        "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations"
    ],

    "financing_cash_flow": [
        "NetCashProvidedByUsedInFinancingActivities",
        "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations"
    ],

    "capital_expenditure": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
        "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets"
    ],

    "depreciation_amortization": [
        "DepreciationDepletionAndAmortization",
        "DepreciationDepletionAndAmortizationPropertyPlantAndEquipment",
        "Depreciation",
        "DepreciationAndAmortization"
    ],

    "property_plant_equipment": [
        "PropertyPlantAndEquipmentNet"
    ],

    "income_before_tax": [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"
    ]
}


def inspect_candidates():

    inventory = pd.read_csv(
        INVENTORY_PATH,
        keep_default_na=False
    )

    results = []

    for concept, candidates in CANDIDATE_GROUPS.items():

        print("\n" + "=" * 75)
        print(concept.upper())
        print("=" * 75)

        matches = inventory[
            inventory["xbrl_tag"].isin(candidates)
        ].copy()

        matches = matches.sort_values(
            [
                "target_company_count",
                "target_observations"
            ],
            ascending=False
        )

        if matches.empty:

            print("No exact candidate tags found.")

            continue

        for _, row in matches.iterrows():

            results.append({
                "standardized_concept": concept,
                "xbrl_tag": row["xbrl_tag"],
                "labels": row["labels"],
                "descriptions": row["descriptions"],
                "units": row["units"],
                "company_count": row["company_count"],
                "target_company_count": row[
                    "target_company_count"
                ],
                "target_companies": row[
                    "target_companies"
                ],
                "target_observations": row[
                    "target_observations"
                ],
                "instant_observations": row[
                    "instant_observations"
                ],
                "duration_observations": row[
                    "duration_observations"
                ]
            })

            print(row["xbrl_tag"])

            print(
                f"  Companies: "
                f"{row['target_company_count']}/6"
                f" | Observations: "
                f"{row['target_observations']}"
                f" | Units: {row['units']}"
            )

            print(
                f"  Coverage: "
                f"{row['target_companies']}"
            )

    result_df = pd.DataFrame(results)

    result_df.to_csv(
        OUTPUT_PATH,
        index=False,
        encoding="utf-8"
    )

    print("\n" + "=" * 75)
    print("MAPPING CANDIDATE SUMMARY")
    print("=" * 75)

    print(
        "Standardized concept groups:",
        len(CANDIDATE_GROUPS)
    )

    print(
        "Candidate mappings found:",
        len(result_df)
    )

    print(
        "Concept groups with available candidates:",
        result_df["standardized_concept"].nunique()
    )

    print(
        "Concept groups without candidates:",
        len(CANDIDATE_GROUPS)
        - result_df["standardized_concept"].nunique()
    )

    print("\nReport saved to:", OUTPUT_PATH)

    print("Database records inserted: 0")
    print("Raw files modified: 0")

    print("\nMapping candidate inspection: COMPLETED")


if __name__ == "__main__":
    inspect_candidates()
