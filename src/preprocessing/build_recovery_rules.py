
from pathlib import Path
from hashlib import sha256

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[2]

INPUT_PATH = (
    PROJECT_ROOT
    / "reports/data_quality/mapping_verification"
    / "financial_mapping_recovery_matrix.csv"
)

OUTPUT_PATH = (
    PROJECT_ROOT
    / "config/provisional_recovery_rules.csv"
)


REVENUE_TAGS = {
    "AAPL": {
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
    },
    "MSFT": {
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
    },
    "WMT": {
        "Revenues",
    },
    "CAT": {
        "Revenues",
    },
    "TGT": {
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
    },
    "DE": {
        "Revenues",
    },
}


def assess_mapping(row):

    ticker = row["ticker"]
    concept = row["concept_code"]
    tag = row["xbrl_tag"]

    samples = int(row["sample_count"])
    exact = int(row["exact_matches"])
    primary = int(row["primary_statement_count"])

    if samples < 3:

        return (
            "withheld",
            "Insufficient representative observations.",
        )

    if concept == "revenue":

        if tag not in REVENUE_TAGS.get(
            ticker, set()
        ):

            return (
                "withheld",
                "Potential revenue component rather "
                "than consolidated total revenue.",
            )

        if ticker == "DE":

            return (
                "withheld",
                "Insufficient primary statement evidence "
                "for provisional consolidated revenue.",
            )

    if (
        ticker == "CAT"
        and concept == "cost_of_revenue"
        and tag != "CostOfRevenue"
    ):

        return (
            "withheld",
            "Potential supplementary cost component.",
        )

    if (
        ticker == "TGT"
        and concept in {
            "cash_and_equivalents",
            "short_term_investments",
        }
    ):

        return (
            "withheld",
            "Cash classification and investment overlap "
            "require additional reconciliation.",
        )

    if exact != samples:

        return (
            "withheld",
            "Unresolved technical ambiguity within "
            "representative observations.",
        )

    if primary != samples:

        return (
            "withheld",
            "Incomplete primary statement evidence.",
        )

    return (
        "provisional",
        "All representative observations matched "
        "technically and appeared in expected "
        "primary statement roles. Historical "
        "observations require provisional labelling.",
    )


def main():

    matrix = pd.read_csv(
        INPUT_PATH,
        dtype=str,
        keep_default_na=False,
    )

    required = {
        "ticker",
        "concept_code",
        "xbrl_tag",
        "sample_count",
        "exact_matches",
        "primary_statement_count",
        "total_label_count",
    }

    missing = required - set(matrix.columns)

    if missing:

        raise ValueError(
            f"Missing required columns: {sorted(missing)}"
        )

    keys = [
        "ticker",
        "concept_code",
        "xbrl_tag",
    ]

    if matrix.duplicated(keys).any():

        raise ValueError(
            "Duplicate company-concept-tag combinations."
        )

    matrix_hash = sha256(
        INPUT_PATH.read_bytes()
    ).hexdigest()

    records = []

    matrix = matrix.sort_values(keys)

    for number, row in enumerate(
        matrix.to_dict("records"),
        start=1,
    ):

        status, reason = assess_mapping(row)

        records.append({
            "rule_id": f"PR{number:04d}",
            "ticker": row["ticker"],
            "concept_code": row["concept_code"],
            "taxonomy": "us-gaap",
            "xbrl_tag": row["xbrl_tag"],
            "recovery_status": status,
            "evidence_level": (
                "representative_sample"
                if status == "provisional"
                else "insufficient_scope_evidence"
            ),
            "sample_count": row["sample_count"],
            "exact_matches": row["exact_matches"],
            "primary_statement_count": (
                row["primary_statement_count"]
            ),
            "total_label_count": (
                row["total_label_count"]
            ),
            "source_matrix_sha256": matrix_hash,
            "methodology_version": "1.0",
            "requires_conflict_check": "true",
            "individually_verified": "false",
            "decision_reason": reason,
        })

    result = pd.DataFrame(records)

    if len(result) != len(matrix):

        raise ValueError(
            "Recovery rule count mismatch."
        )

    if result["rule_id"].duplicated().any():

        raise ValueError(
            "Duplicate recovery rule IDs."
        )

    OUTPUT_PATH.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    result.to_csv(
        OUTPUT_PATH,
        index=False,
    )

    provisional = result[
        result["recovery_status"] == "provisional"
    ]

    withheld = result[
        result["recovery_status"] == "withheld"
    ]

    print("=" * 70)
    print("PROVISIONAL FINANCIAL RECOVERY RULES")
    print("=" * 70)

    print(f"Total mapping rules: {len(result)}")
    print(f"Provisional rules: {len(provisional)}")
    print(f"Withheld rules: {len(withheld)}")

    print("\nCOMPANY SUMMARY")

    print(
        pd.crosstab(
            result["ticker"],
            result["recovery_status"],
            margins=True,
        ).to_string()
    )

    print("\nCONCEPT SUMMARY")

    print(
        pd.crosstab(
            result["concept_code"],
            result["recovery_status"],
            margins=True,
        ).to_string()
    )

    print("\nPROVISIONAL MAPPINGS")

    for row in provisional.to_dict("records"):

        print(
            f"{row['rule_id']} | "
            f"{row['ticker']} | "
            f"{row['concept_code']} | "
            f"{row['xbrl_tag']}"
        )

    print("\nWITHHELD MAPPINGS")

    for row in withheld.to_dict("records"):

        print(
            f"{row['rule_id']} | "
            f"{row['ticker']} | "
            f"{row['concept_code']} | "
            f"{row['xbrl_tag']}"
        )

        print(
            f"  Reason: {row['decision_reason']}"
        )

    print("\nVALIDATION SUMMARY")

    print("Rule count validation: PASSED")
    print("Rule ID uniqueness: PASSED")
    print("Existing mapping policies modified: 0")
    print("Individual evidence approvals: 0")
    print("Database modifications: 0")
    print("Network requests: 0")

    print(f"\nConfiguration generated: {OUTPUT_PATH}")

    print(
        "\nProvisional recovery rule generation: COMPLETED"
    )


if __name__ == "__main__":
    main()
