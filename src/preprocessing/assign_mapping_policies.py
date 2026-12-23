
import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


CONFIG_DIR = PROJECT_ROOT / "config"

MAPPING_PATH = CONFIG_DIR / "concept_mappings.csv"
POLICY_PATH = CONFIG_DIR / "mapping_policies.csv"
OUTPUT_PATH = CONFIG_DIR / "mapping_policy_assignments.csv"

KEY_COLUMNS = [
    "concept_code",
    "taxonomy",
    "xbrl_tag",
]

SUPPORTING_CONCEPTS = {
    "noncurrent_liabilities",
    "cash_and_short_term_investments",
    "short_term_borrowings",
    "current_long_term_debt",
    "total_long_term_debt",
    "commercial_paper",
    "current_debt_and_lease_obligations",
    "current_finance_lease_liabilities",
    "noncurrent_finance_lease_liabilities",
    "interest_expense_debt",
}

DIRECT_MAPPINGS = {
    ("gross_profit", "GrossProfit"),
    ("operating_income", "OperatingIncomeLoss"),
    ("net_income", "NetIncomeLoss"),
    ("income_tax", "IncomeTaxExpenseBenefit"),
    ("total_assets", "Assets"),
    ("current_assets", "AssetsCurrent"),
    ("total_liabilities", "Liabilities"),
    ("current_liabilities", "LiabilitiesCurrent"),
    ("stockholders_equity", "StockholdersEquity"),
    ("inventory", "InventoryNet"),
    ("retained_earnings", "RetainedEarningsAccumulatedDeficit"),
    ("operating_cash_flow", "NetCashProvidedByUsedInOperatingActivities"),
    ("investing_cash_flow", "NetCashProvidedByUsedInInvestingActivities"),
    ("financing_cash_flow", "NetCashProvidedByUsedInFinancingActivities"),
    ("capital_expenditure", "PaymentsToAcquirePropertyPlantAndEquipment"),
    ("property_plant_equipment", "PropertyPlantAndEquipmentNet"),
    ("total_equity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    ("consolidated_net_income", "ProfitLoss"),
}

CONDITIONAL_REASONS = {
    "revenue":
        "Verify complete consolidated revenue scope",

    "cost_of_revenue":
        "Verify complete consolidated revenue cost scope",

    "interest_expense":
        "Verify gross interest expense and financing scope",

    "cash_and_equivalents":
        "Verify unrestricted cash and cash equivalent scope",

    "short_term_investments":
        "Verify complete investments excluding cash equivalents",

    "accounts_receivable":
        "Verify current trade receivables scope",

    "accounts_payable":
        "Verify current trade payables scope",

    "short_term_debt":
        "Verify complete current debt including finance leases",

    "long_term_debt":
        "Verify noncurrent debt and finance lease inclusion",

    "depreciation_amortization":
        "Verify complete depreciation and amortization scope",

    "income_before_tax":
        "Verify continuing operations and equity method scope",

    "temporary_equity":
        "Verify complete separately classified temporary equity",

    "noncontrolling_interest":
        "Verify permanent equity excluding temporary equity",
}


def classify_mapping(row):
    concept = row["concept_code"]
    tag = row["xbrl_tag"]

    if row["taxonomy"] != "us-gaap":
        return (
            "excluded",
            "Taxonomy not approved",
        )

    if concept in SUPPORTING_CONCEPTS:
        return (
            "component",
            "Supporting input requiring scope and overlap verification",
        )

    if (concept, tag) in DIRECT_MAPPINGS:
        return (
            "direct",
            "Compatible candidate subject to standard reconciliation",
        )

    if concept in CONDITIONAL_REASONS:
        return (
            "conditional",
            CONDITIONAL_REASONS[concept],
        )

    return (
        "excluded",
        "Unclassified mapping blocked by default",
    )


def assign_policies():
    mappings = pd.read_csv(
        MAPPING_PATH,
        keep_default_na=False,
    )

    policies = pd.read_csv(
        POLICY_PATH,
        keep_default_na=False,
    )

    if mappings.duplicated(KEY_COLUMNS).any():
        raise ValueError("Duplicate mapping keys.")

    if policies["policy_code"].duplicated().any():
        raise ValueError("Duplicate policy codes.")

    assignments = []

    for row in mappings.to_dict("records"):
        policy, reason = classify_mapping(row)

        assignments.append({
            "concept_code": row["concept_code"],
            "taxonomy": row["taxonomy"],
            "xbrl_tag": row["xbrl_tag"],
            "policy_code": policy,
            "policy_reason": reason,
        })

    result = pd.DataFrame(assignments)

    if len(result) != len(mappings):
        raise ValueError("Assignment count mismatch.")

    if result.duplicated(KEY_COLUMNS).any():
        raise ValueError("Duplicate policy assignments.")

    if not result["policy_code"].isin(
        policies["policy_code"]
    ).all():
        raise ValueError("Unknown policy code.")

    if result.eq("").any().any():
        raise ValueError("Empty policy assignment fields.")

    merged = result.merge(
        policies,
        on="policy_code",
        how="left",
        validate="many_to_one",
    )

    temp_path = OUTPUT_PATH.with_suffix(".csv.tmp")

    result.to_csv(
        temp_path,
        index=False,
        encoding="utf-8",
    )

    verified = pd.read_csv(
        temp_path,
        keep_default_na=False,
    )

    pd.testing.assert_frame_equal(result, verified)

    temp_path.replace(OUTPUT_PATH)

    print("=" * 70)
    print("MAPPING POLICY ASSIGNMENTS")
    print("=" * 70)

    print(
        result[
            ["concept_code", "xbrl_tag", "policy_code"]
        ].to_string(index=False)
    )

    print("\nPOLICY DISTRIBUTION")

    print(
        result["policy_code"]
        .value_counts()
        .reindex(
            ["direct", "conditional", "component", "excluded"],
            fill_value=0,
        )
        .to_string()
    )

    print("\nVALIDATION SUMMARY")

    print(f"Configured mappings: {len(mappings)}")
    print(f"Policy assignments: {len(result)}")

    print(
        "Automatic selection candidates:",
        merged["automatic_selection"].eq(True).sum(),
    )

    print(
        "Mappings requiring scope verification:",
        merged["requires_scope_verification"].eq(True).sum(),
    )

    print("Unassigned mappings: 0")
    print("Duplicate assignments: 0")
    print("Invalid policy codes: 0")
    print("Raw files modified: 0")
    print("Database records inserted: 0")

    print(f"\nConfiguration generated:\n{OUTPUT_PATH}")

    print("\nPolicy assignment: COMPLETED")


if __name__ == "__main__":
    assign_policies()
