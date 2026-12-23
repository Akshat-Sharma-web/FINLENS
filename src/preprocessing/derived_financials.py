
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


CONFIG_DIR = PROJECT_ROOT / "config"

RULE_PATH = CONFIG_DIR / "derived_financial_rules.csv"
CONCEPT_PATH = CONFIG_DIR / "financial_concepts.csv"


class DerivationStatus(str, Enum):
    CALCULATED = "calculated"
    MISSING_INPUT = "missing_input"
    INCOMPATIBLE_INPUT = "incompatible_input"
    SCOPE_VERIFICATION_REQUIRED = "scope_verification_required"
    CIRCULAR_DEPENDENCY = "circular_dependency"
    INVALID_RESULT = "invalid_result"
    UNKNOWN_RULE = "unknown_rule"


@dataclass(frozen=True)
class FinancialValue:
    cik: str
    concept_code: str
    value: Decimal
    unit: str
    period_start: date | None
    period_end: date
    available_from: date
    source_fact_ids: tuple[int, ...]
    dependencies: frozenset[str] = frozenset()


@dataclass(frozen=True)
class DerivationResult:
    status: DerivationStatus
    rule_id: str
    reason: str
    financial_value: FinancialValue | None = None


class DerivedFinancialEngine:

    def __init__(self):
        rules = pd.read_csv(
            RULE_PATH,
            keep_default_na=False,
        )

        concepts = pd.read_csv(
            CONCEPT_PATH,
            keep_default_na=False,
        )

        self._validate_configuration(rules, concepts)

        self.rules = {
            row["rule_id"]: row
            for row in rules.to_dict("records")
        }

        self.concepts = {
            row["concept_code"]: row
            for row in concepts.to_dict("records")
        }

    @staticmethod
    def _validate_configuration(rules, concepts):
        if rules.empty or concepts.empty:
            raise ValueError("Configuration cannot be empty.")

        if rules.eq("").any().any():
            raise ValueError("Empty rule fields.")

        if rules["rule_id"].duplicated().any():
            raise ValueError("Duplicate rule IDs.")

        if concepts["concept_code"].duplicated().any():
            raise ValueError("Duplicate financial concepts.")

        if not rules["operator"].isin(
            ["add", "subtract"]
        ).all():
            raise ValueError("Unsupported operator.")

        if not rules["priority"].ge(1).all():
            raise ValueError("Invalid rule priority.")

        concept_lookup = {
            row["concept_code"]: row
            for row in concepts.to_dict("records")
        }

        for rule in rules.to_dict("records"):
            codes = [
                rule["target_concept"],
                rule["input_concept_a"],
                rule["input_concept_b"],
            ]

            if not all(c in concept_lookup for c in codes):
                raise ValueError("Unknown concept reference.")

            if len(set(codes)) != 3:
                raise ValueError("Invalid self-referencing rule.")

            if rule["requires_scope_verification"] is not True:
                raise ValueError(
                    "All current rules require scope verification."
                )

            definitions = [
                concept_lookup[c] for c in codes
            ]

            if len({
                d["expected_unit"] for d in definitions
            }) != 1:
                raise ValueError("Rule unit mismatch.")

            if len({
                d["period_type"] for d in definitions
            }) != 1:
                raise ValueError("Rule period type mismatch.")

    def calculate(
        self,
        rule_id: str,
        input_a: FinancialValue | None,
        input_b: FinancialValue | None,
        *,
        scope_verified: bool = False,
    ) -> DerivationResult:

        if not isinstance(scope_verified, bool):
            raise TypeError(
                "scope_verified must be a boolean."
            )

        def reject(status, reason):
            return DerivationResult(
                status,
                rule_id,
                reason,
            )

        rule = self.rules.get(rule_id)

        if rule is None:
            return reject(
                DerivationStatus.UNKNOWN_RULE,
                "Rule is not configured.",
            )

        if input_a is None or input_b is None:
            return reject(
                DerivationStatus.MISSING_INPUT,
                "Both financial inputs are required.",
            )

        if (
            input_a.concept_code != rule["input_concept_a"]
            or input_b.concept_code != rule["input_concept_b"]
        ):
            return reject(
                DerivationStatus.INCOMPATIBLE_INPUT,
                "Input concepts do not match rule.",
            )

        if input_a.cik != input_b.cik:
            return reject(
                DerivationStatus.INCOMPATIBLE_INPUT,
                "Inputs belong to different companies.",
            )

        if (
            input_a.period_start != input_b.period_start
            or input_a.period_end != input_b.period_end
        ):
            return reject(
                DerivationStatus.INCOMPATIBLE_INPUT,
                "Reporting periods do not match.",
            )

        target = rule["target_concept"]
        definition = self.concepts[target]

        for item in (input_a, input_b):
            if item.unit != definition["expected_unit"]:
                return reject(
                    DerivationStatus.INCOMPATIBLE_INPUT,
                    "Unexpected measurement unit.",
                )

            if (
                definition["period_type"] == "instant"
                and item.period_start is not None
            ):
                return reject(
                    DerivationStatus.INCOMPATIBLE_INPUT,
                    "Instant concept has a start date.",
                )

            if (
                definition["period_type"] == "duration"
                and item.period_start is None
            ):
                return reject(
                    DerivationStatus.INCOMPATIBLE_INPUT,
                    "Duration concept requires a start date.",
                )

            if (
                item.period_start is not None
                and item.period_start > item.period_end
            ):
                return reject(
                    DerivationStatus.INCOMPATIBLE_INPUT,
                    "Invalid reporting chronology.",
                )

            if item.available_from < item.period_end:
                return reject(
                    DerivationStatus.INCOMPATIBLE_INPUT,
                    "Availability precedes reporting end.",
                )

            if not item.source_fact_ids:
                return reject(
                    DerivationStatus.INCOMPATIBLE_INPUT,
                    "Missing source lineage.",
                )

            if not isinstance(item.value, Decimal):
                return reject(
                    DerivationStatus.INCOMPATIBLE_INPUT,
                    "Financial values must use Decimal.",
                )

            if not item.value.is_finite():
                return reject(
                    DerivationStatus.INVALID_RESULT,
                    "Nonfinite financial input.",
                )

        dependencies = (
            input_a.dependencies
            | input_b.dependencies
            | frozenset({
                input_a.concept_code,
                input_b.concept_code,
            })
        )

        if target in dependencies:
            return reject(
                DerivationStatus.CIRCULAR_DEPENDENCY,
                "Circular financial derivation detected.",
            )

        if not scope_verified:
            return reject(
                DerivationStatus.SCOPE_VERIFICATION_REQUIRED,
                "Accounting scope must be verified.",
            )

        if rule["operator"] == "add":
            value = input_a.value + input_b.value
        else:
            value = input_a.value - input_b.value

        if not value.is_finite():
            return reject(
                DerivationStatus.INVALID_RESULT,
                "Nonfinite calculated value.",
            )

        nonnegative_concepts = {
            "total_liabilities",
            "short_term_investments",
            "cash_and_equivalents",
        }

        if target in nonnegative_concepts and value < 0:
            return reject(
                DerivationStatus.INVALID_RESULT,
                "Unexpected negative financial balance.",
            )

        source_ids = tuple(sorted(
            set(input_a.source_fact_ids)
            | set(input_b.source_fact_ids)
        ))

        financial_value = FinancialValue(
            cik=input_a.cik,
            concept_code=target,
            value=value,
            unit=input_a.unit,
            period_start=input_a.period_start,
            period_end=input_a.period_end,
            available_from=max(
                input_a.available_from,
                input_b.available_from,
            ),
            source_fact_ids=source_ids,
            dependencies=dependencies,
        )

        return DerivationResult(
            DerivationStatus.CALCULATED,
            rule_id,
            "Derived financial candidate calculated.",
            financial_value,
        )


def main():
    engine = DerivedFinancialEngine()

    current = FinancialValue(
        cik="0000000001",
        concept_code="current_liabilities",
        value=Decimal("2500000000"),
        unit="USD",
        period_start=None,
        period_end=date(2025, 12, 31),
        available_from=date(2026, 2, 15),
        source_fact_ids=(1,),
    )

    noncurrent = FinancialValue(
        cik="0000000001",
        concept_code="noncurrent_liabilities",
        value=Decimal("4500000000"),
        unit="USD",
        period_start=None,
        period_end=date(2025, 12, 31),
        available_from=date(2026, 2, 20),
        source_fact_ids=(2,),
    )

    print("=" * 70)
    print("DERIVED FINANCIAL CALCULATION ENGINE")
    print("=" * 70)

    blocked = engine.calculate(
        "DF001",
        current,
        noncurrent,
    )

    assert blocked.status == (
        DerivationStatus.SCOPE_VERIFICATION_REQUIRED
    )

    print("PASS | Unverified calculation blocked")

    result = engine.calculate(
        "DF001",
        current,
        noncurrent,
        scope_verified=True,
    )

    assert result.status == DerivationStatus.CALCULATED

    financial = result.financial_value

    assert financial.value == Decimal("7000000000")
    assert financial.available_from == date(2026, 2, 20)
    assert financial.source_fact_ids == (1, 2)

    print("PASS | Total liabilities calculation")
    print("PASS | Availability date preservation")
    print("PASS | Source lineage preservation")

    missing = engine.calculate(
        "DF001",
        current,
        None,
        scope_verified=True,
    )

    assert missing.status == DerivationStatus.MISSING_INPUT

    print("PASS | Missing input rejected")

    print("\nVALIDATION SUMMARY")
    print(f"Loaded calculation rules: {len(engine.rules)}")
    print(f"Synthetic calculated value: {financial.value:,}")
    print(f"Available from: {financial.available_from}")
    print(f"Source fact IDs: {financial.source_fact_ids}")
    print("Scenarios passed: 5/5")
    print("Raw files modified: 0")
    print("Database records inserted: 0")
    print("\nDerived financial engine: PASSED")


if __name__ == "__main__":
    main()
