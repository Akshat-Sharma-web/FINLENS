
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from src.preprocessing.derived_financials import (
    DerivedFinancialEngine,
    DerivationStatus,
    FinancialValue,
)


@pytest.fixture
def engine():
    return DerivedFinancialEngine()


def make_value(
    concept,
    value,
    fact_id=1,
    period_start=None,
):
    return FinancialValue(
        cik="0000000001",
        concept_code=concept,
        value=Decimal(str(value)),
        unit="USD",
        period_start=period_start,
        period_end=date(2025, 12, 31),
        available_from=date(2026, 2, 15),
        source_fact_ids=(fact_id,),
    )


@pytest.fixture
def liabilities():
    return (
        make_value("current_liabilities", 2500, 1),
        make_value("noncurrent_liabilities", 4500, 2),
    )


@pytest.mark.parametrize(
    "rule_id,concept_a,value_a,concept_b,value_b,expected,start",
    [
        (
            "DF001",
            "current_liabilities", 2500,
            "noncurrent_liabilities", 4500,
            7000, None,
        ),
        (
            "DF002",
            "revenue", 10000,
            "cost_of_revenue", 6500,
            3500, date(2025, 10, 1),
        ),
        (
            "DF003",
            "total_equity", 5000,
            "noncontrolling_interest", 800,
            4200, None,
        ),
        (
            "DF004",
            "cash_and_short_term_investments", 3000,
            "cash_and_equivalents", 1200,
            1800, None,
        ),
        (
            "DF005",
            "cash_and_short_term_investments", 3000,
            "short_term_investments", 1800,
            1200, None,
        ),
    ],
)
def test_all_calculation_rules(
    engine,
    rule_id,
    concept_a,
    value_a,
    concept_b,
    value_b,
    expected,
    start,
):
    a = make_value(concept_a, value_a, 1, start)
    b = make_value(concept_b, value_b, 2, start)

    result = engine.calculate(
        rule_id, a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.value == Decimal(str(expected))
    assert result.financial_value.concept_code == (
        engine.rules[rule_id]["target_concept"]
    )
    assert result.financial_value.period_start == start
    assert result.financial_value.period_end == a.period_end
    assert result.financial_value.unit == "USD"
    assert result.financial_value.cik == a.cik


def test_unverified_scope(engine, liabilities):
    result = engine.calculate("DF001", *liabilities)

    assert result.status == (
        DerivationStatus.SCOPE_VERIFICATION_REQUIRED
    )
    assert result.financial_value is None


@pytest.mark.parametrize("missing_index", [0, 1])
def test_missing_input(engine, liabilities, missing_index):
    inputs = list(liabilities)
    inputs[missing_index] = None

    result = engine.calculate(
        "DF001", *inputs, scope_verified=True
    )

    assert result.status == DerivationStatus.MISSING_INPUT
    assert result.financial_value is None


def test_unknown_rule(engine, liabilities):
    result = engine.calculate(
        "DF999", *liabilities, scope_verified=True
    )

    assert result.status == DerivationStatus.UNKNOWN_RULE


def test_wrong_input_concept(engine, liabilities):
    a, b = liabilities
    b = replace(b, concept_code="total_assets")

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_different_companies(engine, liabilities):
    a, b = liabilities
    b = replace(b, cik="0000000002")

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_different_reporting_dates(engine, liabilities):
    a, b = liabilities
    b = replace(b, period_end=date(2025, 9, 30))

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_different_duration_periods(engine):
    a = make_value(
        "revenue", 1000, 1, date(2025, 1, 1)
    )

    b = make_value(
        "cost_of_revenue", 600, 2, date(2025, 10, 1)
    )

    result = engine.calculate(
        "DF002", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_invalid_unit(engine, liabilities):
    a, b = liabilities
    b = replace(b, unit="EUR")

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_instant_concept_with_start_date(engine, liabilities):
    a, b = liabilities

    a = replace(a, period_start=date(2025, 1, 1))
    b = replace(b, period_start=date(2025, 1, 1))

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_duration_without_start_date(engine):
    a = make_value("revenue", 1000, 1)
    b = make_value("cost_of_revenue", 600, 2)

    result = engine.calculate(
        "DF002", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_invalid_reporting_chronology(engine):
    start = date(2026, 1, 1)

    a = make_value("revenue", 1000, 1, start)
    b = make_value("cost_of_revenue", 600, 2, start)

    result = engine.calculate(
        "DF002", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_early_availability(engine, liabilities):
    a, b = liabilities

    b = replace(
        b, available_from=date(2025, 12, 1)
    )

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_latest_availability_preserved(engine, liabilities):
    a, b = liabilities

    b = replace(
        b, available_from=date(2026, 3, 1)
    )

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.available_from == (
        date(2026, 3, 1)
    )


def test_missing_lineage(engine, liabilities):
    a, b = liabilities
    b = replace(b, source_fact_ids=())

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


def test_lineage_preserved(engine, liabilities):
    a, b = liabilities

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.source_fact_ids == (1, 2)


def test_lineage_deduplication(engine, liabilities):
    a, b = liabilities

    a = replace(a, source_fact_ids=(1, 2))
    b = replace(b, source_fact_ids=(2, 3))

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.source_fact_ids == (1, 2, 3)


def test_decimal_precision(engine):
    a = make_value("current_liabilities", "0.1", 1)
    b = make_value("noncurrent_liabilities", "0.2", 2)

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.value == Decimal("0.3")


def test_non_decimal_input(engine, liabilities):
    a, b = liabilities
    b = replace(b, value=4500.0)

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INCOMPATIBLE_INPUT


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_nonfinite_values(engine, liabilities, value):
    a, b = liabilities
    b = replace(b, value=Decimal(value))

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INVALID_RESULT


def test_negative_investment_balance(engine):
    a = make_value(
        "cash_and_short_term_investments", 1000, 1
    )
    b = make_value("cash_and_equivalents", 1500, 2)

    result = engine.calculate(
        "DF004", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.INVALID_RESULT


def test_negative_gross_profit_allowed(engine):
    start = date(2025, 10, 1)

    a = make_value("revenue", 1000, 1, start)
    b = make_value("cost_of_revenue", 1500, 2, start)

    result = engine.calculate(
        "DF002", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.value == Decimal("-500")


def test_negative_parent_equity_allowed(engine):
    a = make_value("total_equity", -1000, 1)
    b = make_value("noncontrolling_interest", 200, 2)

    result = engine.calculate(
        "DF003", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.value == Decimal("-1200")


def test_zero_is_valid_input(engine):
    a = make_value("current_liabilities", 0, 1)
    b = make_value("noncurrent_liabilities", 500, 2)

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.value == Decimal("500")


def test_dependencies_preserved(engine, liabilities):
    a, b = liabilities

    result = engine.calculate(
        "DF001", a, b, scope_verified=True
    )

    assert result.status == DerivationStatus.CALCULATED
    assert result.financial_value.dependencies == frozenset({
        "current_liabilities",
        "noncurrent_liabilities",
    })


def test_circular_derivation_blocked(engine):
    combined = make_value(
        "cash_and_short_term_investments", 3000, 1
    )

    cash = make_value(
        "cash_and_equivalents", 1200, 2
    )

    investments = engine.calculate(
        "DF004",
        combined,
        cash,
        scope_verified=True,
    )

    assert investments.status == DerivationStatus.CALCULATED

    circular = engine.calculate(
        "DF005",
        combined,
        investments.financial_value,
        scope_verified=True,
    )

    assert circular.status == (
        DerivationStatus.CIRCULAR_DEPENDENCY
    )
    assert circular.financial_value is None


@pytest.mark.parametrize(
    "invalid_flag", ["true", 1, None]
)
def test_invalid_scope_flag(
    engine, liabilities, invalid_flag
):
    with pytest.raises(TypeError):
        engine.calculate(
            "DF001",
            *liabilities,
            scope_verified=invalid_flag,
        )
