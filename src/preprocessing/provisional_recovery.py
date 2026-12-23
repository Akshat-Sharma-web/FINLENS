
from dataclasses import dataclass
from pathlib import Path
from decimal import Decimal, InvalidOperation
from hashlib import sha256

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[2]

RULES_PATH = (
    PROJECT_ROOT
    / "config/provisional_recovery_rules.csv"
)

MATRIX_PATH = (
    PROJECT_ROOT
    / "reports/data_quality/mapping_verification"
    / "financial_mapping_recovery_matrix.csv"
)

COMPANIES_PATH = (
    PROJECT_ROOT
    / "config/pilot_companies.csv"
)


@dataclass(frozen=True)
class RecoveryDecision:

    status: str
    rule_id: str | None
    evidence_level: str
    reason: str

    @property
    def is_provisional(self):

        return self.status == "provisional_candidate"


class ProvisionalRecoveryEngine:

    def __init__(
        self,
        rules_path=RULES_PATH,
        matrix_path=MATRIX_PATH,
        companies_path=COMPANIES_PATH,
    ):

        self.rules_path = Path(rules_path)

        rules = pd.read_csv(
            self.rules_path,
            dtype=str,
            keep_default_na=False,
        )

        companies = pd.read_csv(
            companies_path,
            dtype=str,
            keep_default_na=False,
        )

        self.company_registry = {
            row["ticker"]: row["cik"].zfill(10)
            for row in companies.to_dict("records")
        }

        required = {
            "rule_id",
            "ticker",
            "concept_code",
            "taxonomy",
            "xbrl_tag",
            "recovery_status",
            "evidence_level",
            "sample_count",
            "exact_matches",
            "primary_statement_count",
            "source_matrix_sha256",
            "methodology_version",
            "requires_conflict_check",
            "individually_verified",
            "decision_reason",
        }

        missing = required - set(rules.columns)

        if missing:

            raise ValueError(
                f"Missing recovery fields: {sorted(missing)}"
            )

        if rules.empty:

            raise ValueError(
                "Recovery configuration is empty."
            )

        matrix_hash = sha256(
            Path(matrix_path).read_bytes()
        ).hexdigest()

        if set(
            rules["source_matrix_sha256"]
        ) != {matrix_hash}:

            raise ValueError(
                "Recovery matrix checksum mismatch."
            )

        if rules["rule_id"].duplicated().any():

            raise ValueError(
                "Duplicate recovery rule IDs."
            )

        keys = [
            "ticker",
            "concept_code",
            "taxonomy",
            "xbrl_tag",
        ]

        if rules.duplicated(keys).any():

            raise ValueError(
                "Duplicate recovery mapping keys."
            )

        self.rules = {}

        for row in rules.to_dict("records"):

            self.validate_rule(row)

            key = tuple(
                row[field] for field in keys
            )

            self.rules[key] = row

    def validate_rule(self, row):

        if row["ticker"] not in self.company_registry:

            raise ValueError(
                "Unknown company in recovery rules."
            )

        if row["taxonomy"] != "us-gaap":

            raise ValueError(
                "Unsupported recovery taxonomy."
            )

        if row["recovery_status"] not in {
            "provisional",
            "withheld",
        }:

            raise ValueError(
                "Invalid recovery status."
            )

        if row["methodology_version"] != "1.0":

            raise ValueError(
                "Unsupported methodology version."
            )

        if row["individually_verified"] != "false":

            raise ValueError(
                "Provisional rules cannot claim "
                "individual verification."
            )

        if row["requires_conflict_check"] != "true":

            raise ValueError(
                "Conflict checking must remain enabled."
            )

        samples = int(row["sample_count"])
        exact = int(row["exact_matches"])
        primary = int(row["primary_statement_count"])

        if (
            samples < 1
            or not 0 <= exact <= samples
            or not 0 <= primary <= samples
        ):

            raise ValueError(
                "Invalid representative evidence counts."
            )

        if row["recovery_status"] == "provisional":

            if (
                samples < 3
                or exact != samples
                or primary != samples
                or row["evidence_level"]
                != "representative_sample"
            ):

                raise ValueError(
                    "Insufficient provisional evidence."
                )

    def evaluate(self, concept_code, observation):

        ticker = observation.get("ticker", "")

        cik = str(
            observation.get("cik", "")
        ).zfill(10)

        if self.company_registry.get(ticker) != cik:

            return RecoveryDecision(
                "invalid_observation",
                None,
                "none",
                "Company identity mismatch.",
            )

        key = (
            ticker,
            concept_code,
            observation.get("taxonomy", ""),
            observation.get("xbrl_tag", ""),
        )

        rule = self.rules.get(key)

        if rule is None:

            return RecoveryDecision(
                "no_recovery_rule",
                None,
                "none",
                "No company-specific recovery rule.",
            )

        if rule["recovery_status"] == "withheld":

            return RecoveryDecision(
                "withheld",
                rule["rule_id"],
                rule["evidence_level"],
                rule["decision_reason"],
            )

        if observation.get("unit") != "USD":

            return RecoveryDecision(
                "invalid_observation",
                rule["rule_id"],
                "none",
                "Unexpected measurement unit.",
            )

        try:

            value = Decimal(
                str(observation["reported_value"])
            )

            if not value.is_finite():

                raise ValueError(
                    "Non-finite financial value."
                )

        except (
            KeyError,
            ValueError,
            InvalidOperation,
        ):

            return RecoveryDecision(
                "invalid_observation",
                rule["rule_id"],
                "none",
                "Invalid financial value.",
            )

        return RecoveryDecision(
            "provisional_candidate",
            rule["rule_id"],
            "representative_sample",
            rule["decision_reason"],
        )

    @property
    def provisional_count(self):

        return sum(
            rule["recovery_status"] == "provisional"
            for rule in self.rules.values()
        )

    @property
    def withheld_count(self):

        return sum(
            rule["recovery_status"] == "withheld"
            for rule in self.rules.values()
        )


def main():

    engine = ProvisionalRecoveryEngine()

    print("=" * 70)
    print("PROVISIONAL RECOVERY ENGINE")
    print("=" * 70)

    print(f"Loaded rules: {len(engine.rules)}")

    print(
        f"Provisional rules: "
        f"{engine.provisional_count}"
    )

    print(
        f"Withheld rules: "
        f"{engine.withheld_count}"
    )

    tests = [
        (
            "Apple revenue",
            "revenue",
            {
                "ticker": "AAPL",
                "cik": "0000320193",
                "taxonomy": "us-gaap",
                "xbrl_tag":
                    "RevenueFromContractWithCustomerExcludingAssessedTax",
                "unit": "USD",
                "reported_value": "416161000000",
            },
            "provisional_candidate",
        ),
        (
            "Walmart consolidated revenue",
            "revenue",
            {
                "ticker": "WMT",
                "cik": "0000104169",
                "taxonomy": "us-gaap",
                "xbrl_tag": "Revenues",
                "unit": "USD",
                "reported_value": "1000000",
            },
            "provisional_candidate",
        ),
        (
            "Walmart sales-only revenue",
            "revenue",
            {
                "ticker": "WMT",
                "cik": "0000104169",
                "taxonomy": "us-gaap",
                "xbrl_tag": "SalesRevenueNet",
                "unit": "USD",
                "reported_value": "1000000",
            },
            "withheld",
        ),
        (
            "Deere revenue",
            "revenue",
            {
                "ticker": "DE",
                "cik": "0000315189",
                "taxonomy": "us-gaap",
                "xbrl_tag": "Revenues",
                "unit": "USD",
                "reported_value": "1000000",
            },
            "withheld",
        ),
        (
            "Invalid measurement unit",
            "revenue",
            {
                "ticker": "AAPL",
                "cik": "0000320193",
                "taxonomy": "us-gaap",
                "xbrl_tag": "Revenues",
                "unit": "shares",
                "reported_value": "1000000",
            },
            "invalid_observation",
        ),
        (
            "Company identity mismatch",
            "revenue",
            {
                "ticker": "AAPL",
                "cik": "0000789019",
                "taxonomy": "us-gaap",
                "xbrl_tag": "Revenues",
                "unit": "USD",
                "reported_value": "1000000",
            },
            "invalid_observation",
        ),
        (
            "Non-finite value",
            "revenue",
            {
                "ticker": "AAPL",
                "cik": "0000320193",
                "taxonomy": "us-gaap",
                "xbrl_tag": "Revenues",
                "unit": "USD",
                "reported_value": "NaN",
            },
            "invalid_observation",
        ),
        (
            "Unknown mapping",
            "revenue",
            {
                "ticker": "AAPL",
                "cik": "0000320193",
                "taxonomy": "us-gaap",
                "xbrl_tag": "UnknownRevenueTag",
                "unit": "USD",
                "reported_value": "1000000",
            },
            "no_recovery_rule",
        ),
    ]

    print("\nENGINE SMOKE TESTS")

    passed = 0

    for name, concept, observation, expected in tests:

        result = engine.evaluate(
            concept,
            observation,
        )

        if result.status != expected:

            raise AssertionError(
                f"{name}: expected {expected}, "
                f"received {result.status}"
            )

        passed += 1

        print(
            f"PASSED | {name} | {result.status}"
        )

    print("\nVALIDATION SUMMARY")

    print("Recovery matrix integrity: PASSED")
    print("Rule uniqueness: PASSED")
    print("Company identity validation: PASSED")

    print(
        f"Smoke tests passed: "
        f"{passed}/{len(tests)}"
    )

    print("Existing mapping policies modified: 0")
    print("Individual evidence approvals: 0")
    print("Database modifications: 0")
    print("Network requests: 0")

    print(
        "\nProvisional recovery engine: READY"
    )


if __name__ == "__main__":
    main()
