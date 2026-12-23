
import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


REPORT_DIR = PROJECT_ROOT / "reports" / "data_quality"
CONFIG_DIR = PROJECT_ROOT / "config"

AUDIT_PATH = REPORT_DIR / "mapping_policy_audit.csv"

ASSIGNMENT_PATH = (
    CONFIG_DIR / "mapping_policy_assignments.csv"
)

OUTPUT_PATH = REPORT_DIR / "scope_verification_worklist.csv"
SUMMARY_PATH = REPORT_DIR / "scope_verification_summary.csv"

KEY_COLUMNS = [
    "concept_code",
    "taxonomy",
    "xbrl_tag",
]

CRITICAL_CONCEPTS = {
    "revenue",
    "cost_of_revenue",
    "cash_and_equivalents",
    "short_term_debt",
    "long_term_debt",
    "interest_expense",
}

HIGH_PRIORITY_CONCEPTS = {
    "accounts_receivable",
    "accounts_payable",
    "short_term_investments",
    "income_before_tax",
    "temporary_equity",
    "noncontrolling_interest",
    "noncurrent_liabilities",
    "cash_and_short_term_investments",
    "short_term_borrowings",
    "current_long_term_debt",
    "total_long_term_debt",
    "current_debt_and_lease_obligations",
    "current_finance_lease_liabilities",
    "noncurrent_finance_lease_liabilities",
    "interest_expense_debt",
    "commercial_paper",
}


def assign_priority(concept):
    if concept in CRITICAL_CONCEPTS:
        return 1

    if concept in HIGH_PRIORITY_CONCEPTS:
        return 2

    return 3


def generate_worklist():
    audit = pd.read_csv(
        AUDIT_PATH,
        keep_default_na=False,
    )

    assignments = pd.read_csv(
        ASSIGNMENT_PATH,
        keep_default_na=False,
    )

    pending = audit.loc[
        audit["decision_status"]
        == "scope_verification_required"
    ].copy()

    if pending.empty:
        raise ValueError(
            "No pending scope verification observations."
        )

    if not pending["policy_code"].isin(
        ["conditional", "component"]
    ).all():
        raise ValueError(
            "Unexpected policy in pending observations."
        )

    if pending["observation_count"].le(0).any():
        raise ValueError("Invalid observation count.")

    if pending.duplicated(
        ["ticker"] + KEY_COLUMNS
    ).any():
        raise ValueError("Duplicate worklist keys.")

    worklist = pending.merge(
        assignments[
            KEY_COLUMNS
            + ["policy_code", "policy_reason"]
        ],
        on=KEY_COLUMNS + ["policy_code"],
        how="left",
        validate="many_to_one",
        indicator=True,
    )

    if not worklist["_merge"].eq("both").all():
        raise ValueError(
            "Missing mapping policy assignment."
        )

    worklist = worklist.drop(columns="_merge")

    worklist["review_priority"] = (
        worklist["concept_code"].map(assign_priority)
    )

    worklist["verification_status"] = "pending"

    worklist["evidence_accession"] = ""
    worklist["evidence_reference"] = ""
    worklist["verified_period_start"] = ""
    worklist["verified_period_end"] = ""
    worklist["review_notes"] = ""

    worklist = worklist.sort_values(
        [
            "review_priority",
            "observation_count",
            "ticker",
            "concept_code",
            "xbrl_tag",
        ],
        ascending=[True, False, True, True, True],
    ).reset_index(drop=True)

    worklist.insert(
        0,
        "review_id",
        [
            f"SV{i:04d}"
            for i in range(1, len(worklist) + 1)
        ],
    )

    if (
        worklist["observation_count"].sum()
        != pending["observation_count"].sum()
    ):
        raise ValueError(
            "Worklist observation reconciliation failed."
        )

    summary = (
        worklist.groupby(
            ["review_priority", "policy_code"],
            as_index=False,
        )
        .agg(
            review_items=("review_id", "count"),
            observations=("observation_count", "sum"),
        )
    )

    # Preserve any manually reviewed worklist.
    if OUTPUT_PATH.exists():
        raise FileExistsError(
            f"Worklist already exists: {OUTPUT_PATH}. "
            "Archive it before generating a replacement."
        )

    worklist.to_csv(OUTPUT_PATH, index=False)
    summary.to_csv(SUMMARY_PATH, index=False)

    print("=" * 75)
    print("SCOPE VERIFICATION WORKLIST")
    print("=" * 75)

    print(
        worklist[
            [
                "review_id",
                "ticker",
                "concept_code",
                "xbrl_tag",
                "policy_code",
                "review_priority",
                "observation_count",
            ]
        ].head(25).to_string(index=False)
    )

    print("\nPRIORITY SUMMARY")
    print(summary.to_string(index=False))

    print("\nCOMPANY-LEVEL REVIEW SUMMARY")

    print(
        worklist.groupby("ticker")
        .agg(
            review_items=("review_id", "count"),
            observations=("observation_count", "sum"),
        )
        .to_string()
    )

    print("\nVALIDATION SUMMARY")

    print(f"Review items generated: {len(worklist)}")

    print(
        "Observations requiring verification:",
        f"{worklist['observation_count'].sum():,}",
    )

    print(
        "Conditional observations:",
        f"{worklist.loc[worklist['policy_code'] == 'conditional', 'observation_count'].sum():,}",
    )

    print(
        "Component observations:",
        f"{worklist.loc[worklist['policy_code'] == 'component', 'observation_count'].sum():,}",
    )

    print(
        "Pending review items:",
        worklist["verification_status"].eq("pending").sum(),
    )

    print("Approved review items: 0")
    print("Raw files modified: 0")
    print("SEC API requests made: 0")
    print("Database records inserted: 0")

    print("\nReports generated:")
    print(OUTPUT_PATH)
    print(SUMMARY_PATH)

    print("\nScope verification worklist: COMPLETED")


if __name__ == "__main__":
    generate_worklist()
