import argparse
import json

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT
from src.preprocessing.align_financial_periods import (
    load_calendar,
)


PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"


def divide(numerator, denominator):

    if denominator <= 0:

        raise ValueError(
            "Non-positive denominator."
        )

    return numerator / denominator


def nonnegative(value):

    if value < 0:

        raise ValueError(
            "Expected non-negative financial input."
        )

    return value


def average_balance(values, concept):

    return (
        nonnegative(values[concept])
        + nonnegative(values[concept + "@prev"])
    ) / Decimal("2")


def free_cash_flow(values):

    return (
        values["operating_cash_flow"]
        - nonnegative(values["capital_expenditure"])
    )


def metric(
    code,
    category,
    unit,
    inputs,
    formula,
    note="",
):

    return {
        "metric_code": code,
        "category": category,
        "unit": unit,
        "inputs": inputs,
        "formula": formula,
        "note": note,
    }


METRICS = [

    # PROFITABILITY

    metric(
        "gross_margin",
        "profitability",
        "ratio",
        ["gross_profit", "revenue"],
        lambda v: divide(
            v["gross_profit"],
            v["revenue"],
        ),
    ),

    metric(
        "operating_margin",
        "profitability",
        "ratio",
        ["operating_income", "revenue"],
        lambda v: divide(
            v["operating_income"],
            v["revenue"],
        ),
    ),

    metric(
        "net_profit_margin",
        "profitability",
        "ratio",
        ["net_income", "revenue"],
        lambda v: divide(
            v["net_income"],
            v["revenue"],
        ),
    ),

    # LIQUIDITY

    metric(
        "current_ratio",
        "liquidity",
        "ratio",
        ["current_assets", "current_liabilities"],
        lambda v: divide(
            nonnegative(v["current_assets"]),
            v["current_liabilities"],
        ),
    ),

    metric(
        "quick_ratio",
        "liquidity",
        "ratio",
        [
            "cash_and_equivalents",
            "short_term_investments",
            "accounts_receivable",
            "current_liabilities",
        ],
        lambda v: divide(
            nonnegative(v["cash_and_equivalents"])
            + nonnegative(v["short_term_investments"])
            + nonnegative(v["accounts_receivable"]),
            v["current_liabilities"],
        ),
    ),

    metric(
        "cash_ratio",
        "liquidity",
        "ratio",
        [
            "cash_and_equivalents",
            "short_term_investments",
            "current_liabilities",
        ],
        lambda v: divide(
            nonnegative(v["cash_and_equivalents"])
            + nonnegative(v["short_term_investments"]),
            v["current_liabilities"],
        ),
    ),

    metric(
        "working_capital",
        "liquidity",
        "USD",
        ["current_assets", "current_liabilities"],
        lambda v: (
            nonnegative(v["current_assets"])
            - nonnegative(v["current_liabilities"])
        ),
    ),

    # LEVERAGE

    metric(
        "debt_to_equity",
        "leverage",
        "ratio",
        [
            "short_term_debt",
            "long_term_debt",
            "stockholders_equity",
        ],
        None,
        "Complete debt scope not independently established.",
    ),

    metric(
        "debt_to_assets",
        "leverage",
        "ratio",
        [
            "short_term_debt",
            "long_term_debt",
            "total_assets",
        ],
        None,
        "Complete debt scope not independently established.",
    ),

    metric(
        "interest_coverage",
        "leverage",
        "ratio",
        ["operating_income", "interest_expense"],
        lambda v: divide(
            v["operating_income"],
            v["interest_expense"],
        ),
    ),

    metric(
        "equity_ratio",
        "leverage",
        "ratio",
        ["stockholders_equity", "total_assets"],
        lambda v: divide(
            v["stockholders_equity"],
            v["total_assets"],
        ),
    ),

    metric(
        "liabilities_to_assets",
        "leverage",
        "ratio",
        ["total_liabilities", "total_assets"],
        lambda v: divide(
            nonnegative(v["total_liabilities"]),
            v["total_assets"],
        ),
    ),

    # CASH FLOW

    metric(
        "free_cash_flow",
        "cash_flow",
        "USD",
        ["operating_cash_flow", "capital_expenditure"],
        free_cash_flow,
    ),

    metric(
        "cash_conversion_ratio",
        "cash_flow",
        "ratio",
        ["operating_cash_flow", "net_income"],
        lambda v: divide(
            v["operating_cash_flow"],
            v["net_income"],
        ),
        "Reported net income and operating cash flow "
        "may have different ownership scopes.",
    ),

    metric(
        "operating_cash_flow_margin",
        "cash_flow",
        "ratio",
        ["operating_cash_flow", "revenue"],
        lambda v: divide(
            v["operating_cash_flow"],
            v["revenue"],
        ),
    ),

    metric(
        "free_cash_flow_margin",
        "cash_flow",
        "ratio",
        [
            "operating_cash_flow",
            "capital_expenditure",
            "revenue",
        ],
        lambda v: divide(
            free_cash_flow(v),
            v["revenue"],
        ),
    ),

    # EARNINGS QUALITY

    metric(
        "earnings_cash_divergence",
        "earnings_quality",
        "ratio",
        [
            "net_income",
            "operating_cash_flow",
            "revenue",
        ],
        lambda v: divide(
            v["net_income"]
            - v["operating_cash_flow"],
            v["revenue"],
        ),
        "Reported income and cash flow scopes "
        "may differ.",
    ),

    metric(
        "accrual_ratio",
        "earnings_quality",
        "ratio",
        [
            "net_income",
            "operating_cash_flow",
            "total_assets",
            "total_assets@prev",
        ],
        lambda v: divide(
            v["net_income"]
            - v["operating_cash_flow"],
            average_balance(v, "total_assets"),
        ),
        "Quarterly cash-flow-based accrual proxy; "
        "income ownership scope may differ.",
    ),

    # EFFICIENCY

    metric(
        "asset_turnover",
        "efficiency",
        "ratio",
        [
            "revenue",
            "total_assets",
            "total_assets@prev",
        ],
        lambda v: divide(
            nonnegative(v["revenue"]),
            average_balance(v, "total_assets"),
        ),
    ),

    metric(
        "inventory_turnover",
        "efficiency",
        "ratio",
        [
            "cost_of_revenue",
            "inventory",
            "inventory@prev",
        ],
        lambda v: divide(
            nonnegative(v["cost_of_revenue"]),
            average_balance(v, "inventory"),
        ),
    ),

    metric(
        "receivables_turnover",
        "efficiency",
        "ratio",
        [
            "revenue",
            "accounts_receivable",
            "accounts_receivable@prev",
        ],
        lambda v: divide(
            nonnegative(v["revenue"]),
            average_balance(v, "accounts_receivable"),
        ),
    ),

    metric(
        "cash_conversion_cycle",
        "efficiency",
        "days",
        [
            "cost_of_revenue",
            "revenue",
            "inventory",
            "inventory@prev",
            "accounts_receivable",
            "accounts_receivable@prev",
            "accounts_payable",
            "accounts_payable@prev",
        ],
        lambda v: (
            divide(
                average_balance(v, "inventory"),
                v["cost_of_revenue"],
            ) * v["_days"]
            + divide(
                average_balance(v, "accounts_receivable"),
                v["revenue"],
            ) * v["_days"]
            - divide(
                average_balance(v, "accounts_payable"),
                v["cost_of_revenue"],
            ) * v["_days"]
        ),
        "Cost of revenue used as a proxy for purchases; "
        "revenue used as a proxy for credit sales.",
    ),
]


SUPPLEMENTAL_METRICS = [

    metric(
        "borrowings_proxy_to_equity",
        "supplemental_leverage",
        "ratio",
        [
            "reported_borrowings_proxy",
            "stockholders_equity",
        ],
        lambda v: divide(
            nonnegative(v["reported_borrowings_proxy"]),
            v["stockholders_equity"],
        ),
        "Not comprehensive debt-to-equity.",
    ),

    metric(
        "borrowings_proxy_to_assets",
        "supplemental_leverage",
        "ratio",
        [
            "reported_borrowings_proxy",
            "total_assets",
        ],
        lambda v: divide(
            nonnegative(v["reported_borrowings_proxy"]),
            v["total_assets"],
        ),
        "Not comprehensive debt-to-assets.",
    ),

    metric(
        "term_debt_leases_proxy_to_equity",
        "supplemental_leverage",
        "ratio",
        [
            "reported_term_debt_and_leases_proxy",
            "stockholders_equity",
        ],
        lambda v: divide(
            nonnegative(
                v["reported_term_debt_and_leases_proxy"]
            ),
            v["stockholders_equity"],
        ),
        "Combined term-debt and lease measure.",
    ),

    metric(
        "term_debt_leases_proxy_to_assets",
        "supplemental_leverage",
        "ratio",
        [
            "reported_term_debt_and_leases_proxy",
            "total_assets",
        ],
        lambda v: divide(
            nonnegative(
                v["reported_term_debt_and_leases_proxy"]
            ),
            v["total_assets"],
        ),
        "Combined term-debt and lease measure.",
    ),
]


def parse_date(value):

    return date.fromisoformat(value) if value else None


def load_financial_versions(provisional):

    folder = (
        "quarterly_financials_provisional"
        if provisional
        else "quarterly_financials"
    )

    paths = [
        PROCESSED_DIR
        / folder
        / "quarterly_financial_versions.csv"
    ]

    if provisional:

        paths.append(
            PROCESSED_DIR
            / "debt_recovery"
            / "historical_debt_versions.csv"
        )

    index = defaultdict(list)

    count = 0

    for path in paths:

        print(f"Loading {path.name}...")

        dataframe = pd.read_csv(
            path,
            dtype=str,
            keep_default_na=False,
        )

        for row in dataframe.to_dict("records"):

            if row["unit"] != "USD":
                continue

            row["value"] = Decimal(
                row["standardized_value"]
            )

            if not row["value"].is_finite():

                raise ValueError(
                    "Non-finite financial input."
                )

            row["fiscal_year"] = int(
                row["fiscal_year"]
            )

            row["fiscal_quarter"] = int(
                row["fiscal_quarter"]
            )

            row["valid_from"] = parse_date(
                row["available_from"]
            )

            row["valid_until"] = parse_date(
                row["available_until"]
            )

            if row["valid_from"] is None:

                raise ValueError(
                    "Missing financial availability date."
                )

            if (
                row["valid_until"] is not None
                and row["valid_until"] < row["valid_from"]
            ):

                raise ValueError(
                    "Invalid input availability interval."
                )

            key = (
                row["cik"],
                row["fiscal_year"],
                row["fiscal_quarter"],
                row["concept_code"],
            )

            index[key].append(row)

            count += 1

    for key, rows in index.items():

        rows.sort(
            key=lambda row: row["valid_from"]
        )

        for previous, current in zip(
            rows,
            rows[1:],
        ):

            if (
                previous["valid_until"] is None
                or previous["valid_until"]
                >= current["valid_from"]
            ):

                raise ValueError(
                    f"Overlapping financial inputs: {key}"
                )

    return index, count


def build_calendar():

    calendar = {}

    for row in load_calendar():

        key = (
            row["cik"],
            row["fiscal_year"],
            row["fiscal_quarter"],
        )

        if key in calendar:

            raise ValueError(
                "Duplicate fiscal quarter."
            )

        calendar[key] = row

    return calendar


def previous_quarter_key(key):

    cik, year, quarter = key

    if quarter == 1:

        return (
            cik,
            year - 1,
            4,
        )

    return (
        cik,
        year,
        quarter - 1,
    )


def resolve_input_series(
    key,
    inputs,
    financial_index,
    calendar,
):

    resolved = {}

    current = calendar[key]

    previous_key = previous_quarter_key(key)

    for name in inputs:

        previous = name.endswith("@prev")

        concept = name.removesuffix("@prev")

        source_key = (
            previous_key
            if previous
            else key
        )

        if previous:

            previous_calendar = calendar.get(
                previous_key
            )

            if previous_calendar is None:

                return None, "missing_previous_quarter"

            if (
                previous_calendar["period_end"]
                + timedelta(days=1)
                != current["period_start"]
            ):

                return None, "noncontinuous_calendar"

        rows = financial_index.get(
            (*source_key, concept),
            [],
        )

        if not rows:

            return None, f"missing_input:{name}"

        source_calendar = calendar[source_key]

        for row in rows:

            if (
                row["period_end"]
                != source_calendar["period_end"].isoformat()
            ):

                raise ValueError(
                    "Financial input period mismatch."
                )

        resolved[name] = rows

    return resolved, ""


def select_as_of(rows, cutoff):

    matches = [
        row
        for row in rows
        if row["valid_from"] <= cutoff
        and (
            row["valid_until"] is None
            or cutoff <= row["valid_until"]
        )
    ]

    if len(matches) > 1:

        raise ValueError(
            "Ambiguous point-in-time input selection."
        )

    return matches[0] if matches else None


def input_lineage(name, row):

    return {
        "input_name": name,
        "cik": row["cik"],
        "concept_code": row["concept_code"],
        "fiscal_year": row["fiscal_year"],
        "fiscal_quarter": row["fiscal_quarter"],
        "period_end": row["period_end"],
        "value": str(row["value"]),
        "unit": row["unit"],
        "version_number": row["version_number"],
        "available_from": row["available_from"],
        "available_until": row["available_until"],
        "mapping_status": row.get(
            "mapping_status",
            "strict_accepted",
        ),
        "quality_status": row.get(
            "quality_status",
            "",
        ),
        "quality_reasons": json.loads(
            row.get("quality_reasons") or "[]"
        ),
        "source_lineage": json.loads(
            row.get("source_lineage") or "[]"
        ),
        "recovery_rule_ids": json.loads(
            row.get("recovery_rule_ids") or "[]"
        ),
    }


def calculate_metric_versions(
    key,
    definition,
    financial_index,
    calendar,
):

    quarter = calendar[key]

    if definition["formula"] is None:

        return [], "scope_verification_required"

    inputs, reason = resolve_input_series(
        key,
        definition["inputs"],
        financial_index,
        calendar,
    )

    if inputs is None:

        return [], reason

    earliest = max(
        quarter["period_end"],
        quarter["boundary_available_from"],
    )

    events = {earliest}

    for rows in inputs.values():

        for row in rows:

            if row["valid_from"] >= earliest:

                events.add(row["valid_from"])

            if row["valid_until"] is not None:

                expiration = (
                    row["valid_until"]
                    + timedelta(days=1)
                )

                if expiration >= earliest:
                    events.add(expiration)

    versions = []
    active = None
    active_signature = None
    final_status = "not_yet_available"

    days = Decimal(
        (
            quarter["period_end"]
            - quarter["period_start"]
        ).days + 1
    )

    for cutoff in sorted(events):

        selected = {}
        status = "available"

        for name, rows in inputs.items():

            source = select_as_of(
                rows,
                cutoff,
            )

            if source is None:

                status = f"missing_as_of_input:{name}"
                break

            selected[name] = source

        result = None
        signature = None
        lineage = []
        quality_reasons = set()

        if status == "available":

            values = {
                name: row["value"]
                for name, row in selected.items()
            }

            values["_days"] = days

            try:

                with localcontext() as context:

                    context.prec = 28

                    result = definition["formula"](
                        values
                    )

                if not result.is_finite():

                    raise ValueError(
                        "Non-finite metric."
                    )

            except (ValueError, ArithmeticError):

                status = "invalid_calculation"

        if status == "available":

            lineage = [
                input_lineage(name, row)
                for name, row in selected.items()
            ]

            for source in lineage:

                quality_reasons.update(
                    source["quality_reasons"]
                )

                if source["quality_status"] == "flagged":

                    quality_reasons.add(
                        "flagged_financial_input"
                    )

            provisional = any(
                "provisional" in source["mapping_status"]
                for source in lineage
            )

            if provisional:

                quality_reasons.add(
                    "provisional_financial_input"
                )

            if definition["note"]:

                quality_reasons.add(
                    "methodology_scope_limitation"
                )

            signature = (
                str(result),
                json.dumps(lineage, sort_keys=True),
                tuple(sorted(quality_reasons)),
            )

        if (
            active is not None
            and signature == active_signature
            and status == "available"
        ):

            final_status = status
            continue

        if active is not None:

            active["available_until"] = (
                cutoff - timedelta(days=1)
            )

            active = None
            active_signature = None

        final_status = status

        if status != "available":
            continue

        row = {
            "ticker": quarter["ticker"],
            "cik": key[0],
            "fiscal_year": key[1],
            "fiscal_quarter": key[2],
            "period_start": quarter["period_start"],
            "period_end": quarter["period_end"],
            "metric_code": definition["metric_code"],
            "metric_category": definition["category"],
            "metric_unit": definition["unit"],
            "metric_value": format(result, "f"),
            "version_number": len(versions) + 1,
            "available_from": cutoff,
            "available_until": None,
            "quality_status": (
                "flagged"
                if quality_reasons
                else "clean"
            ),
            "quality_reasons": json.dumps(
                sorted(quality_reasons)
            ),
            "contains_provisional_inputs": provisional,
            "methodology_note": definition["note"],
            "source_count": len(lineage),
            "source_lineage": json.dumps(
                lineage,
                sort_keys=True,
            ),
            "methodology_version": "1.0",
        }

        versions.append(row)

        active = row
        active_signature = signature

    return versions, final_status


def validate_metric_versions(rows):

    groups = defaultdict(list)

    for row in rows:

        key = (
            row["cik"],
            row["fiscal_year"],
            row["fiscal_quarter"],
            row["metric_code"],
        )

        groups[key].append(row)

        if not Decimal(
            row["metric_value"]
        ).is_finite():

            raise ValueError(
                "Invalid metric value."
            )

        if row["available_from"] < row["period_end"]:

            raise ValueError(
                "Metric available before quarter-end."
            )

        if (
            row["available_until"] is not None
            and row["available_until"]
            < row["available_from"]
        ):

            raise ValueError(
                "Invalid metric availability interval."
            )

        for source in json.loads(
            row["source_lineage"]
        ):

            if source["cik"] != row["cik"]:

                raise ValueError(
                    "Cross-company metric lineage."
                )

            if parse_date(
                source["available_from"]
            ) > row["available_from"]:

                raise ValueError(
                    "Future financial information detected."
                )

            until = parse_date(
                source["available_until"]
            )

            if until is not None:

                if (
                    row["available_until"] is None
                    or row["available_until"] > until
                ):

                    raise ValueError(
                        "Metric outlives its source inputs."
                    )

    for versions in groups.values():

        versions.sort(
            key=lambda row: row["version_number"]
        )

        for index, current in enumerate(versions):

            if current["version_number"] != index + 1:

                raise ValueError(
                    "Invalid metric version numbering."
                )

            if index == 0:
                continue

            previous = versions[index - 1]

            if (
                previous["available_until"] is None
                or previous["available_until"]
                >= current["available_from"]
            ):

                raise ValueError(
                    "Overlapping metric versions."
                )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--provisional",
        action="store_true",
    )

    args = parser.parse_args()

    mode = (
        "PROVISIONAL"
        if args.provisional
        else "STRICT"
    )

    definitions = list(METRICS)

    if args.provisional:

        definitions.extend(
            SUPPLEMENTAL_METRICS
        )

    print("=" * 70)
    print("FINLENS FINANCIAL METRIC ENGINE")
    print("=" * 70)
    print(f"Execution mode: {mode}")

    calendar = build_calendar()

    financial_index, input_count = (
        load_financial_versions(
            args.provisional
        )
    )

    historical = []
    readiness = []

    for key, quarter in sorted(calendar.items()):

        for definition in definitions:

            versions, status = (
                calculate_metric_versions(
                    key,
                    definition,
                    financial_index,
                    calendar,
                )
            )

            historical.extend(versions)

            readiness.append({
                "ticker": quarter["ticker"],
                "cik": key[0],
                "fiscal_year": key[1],
                "fiscal_quarter": key[2],
                "metric_code": definition["metric_code"],
                "status": status,
                "historical_versions": len(versions),
            })

    if not historical:

        raise ValueError(
            "No financial metrics calculated."
        )

    validate_metric_versions(historical)

    report = pd.DataFrame(historical)

    latest = report[
        report["available_until"].isna()
    ].copy()

    original = report[
        report["version_number"] == 1
    ].copy()

    unique_fields = [
        "cik",
        "fiscal_year",
        "fiscal_quarter",
        "metric_code",
    ]

    if latest.duplicated(unique_fields).any():

        raise ValueError(
            "Duplicate latest metric values."
        )

    readiness_report = pd.DataFrame(readiness)

    if readiness_report.duplicated(
        unique_fields
    ).any():

        raise ValueError(
            "Duplicate metric readiness rows."
        )

    expected = (
        len(calendar)
        * len(definitions)
    )

    if len(readiness_report) != expected:

        raise ValueError(
            "Metric readiness reconciliation failed."
        )

    readiness_report["available"] = (
        readiness_report["status"] == "available"
    )

    if (
        readiness_report["available"].sum()
        != len(latest)
    ):

        raise ValueError(
            "Latest metric reconciliation failed."
        )

    coverage = (
        readiness_report.groupby("metric_code")
        .agg(
            available_quarters=("available", "sum"),
            expected_quarters=("available", "size"),
        )
        .reset_index()
    )

    coverage["coverage_pct"] = (
        coverage["available_quarters"]
        / coverage["expected_quarters"]
        * 100
    ).round(2)

    company_summary = pd.pivot_table(
        readiness_report,
        index="metric_code",
        columns="ticker",
        values="available",
        aggfunc="sum",
        fill_value=0,
    ).astype(int)

    definition_report = pd.DataFrame([
        {
            "metric_code": definition["metric_code"],
            "category": definition["category"],
            "unit": definition["unit"],
            "required_inputs": json.dumps(
                definition["inputs"]
            ),
            "methodology_note": definition["note"],
            "enabled": (
                definition["formula"] is not None
            ),
        }
        for definition in definitions
    ])

    output_dir = (
        PROCESSED_DIR
        / (
            "financial_metrics_provisional"
            if args.provisional
            else "financial_metrics"
        )
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    outputs = {
        "historical_financial_metrics.csv": report,
        "latest_financial_metrics.csv": latest,
        "original_financial_metrics.csv": original,
        "metric_readiness.csv": readiness_report,
        "metric_coverage.csv": coverage,
        "company_metric_coverage.csv": (
            company_summary.reset_index()
        ),
        "metric_definitions.csv": definition_report,
    }

    for filename, dataframe in outputs.items():

        dataframe.to_csv(
            output_dir / filename,
            index=False,
        )

    print("\nCALCULATION SUMMARY")

    print(f"Fiscal quarters: {len(calendar):,}")
    print(f"Financial input versions: {input_count:,}")
    print(f"Core metric definitions: {len(METRICS)}")

    print(
        f"Supplemental metrics: "
        f"{len(definitions) - len(METRICS)}"
    )

    print(f"Expected metric combinations: {expected:,}")

    print(
        f"Historical metric versions: {len(report):,}"
    )

    print(
        f"Original metric observations: {len(original):,}"
    )

    print(
        f"Latest metric observations: {len(latest):,}"
    )

    print(
        f"Unavailable latest combinations: "
        f"{expected - len(latest):,}"
    )

    print(
        f"Flagged latest metrics: "
        f"{latest['quality_status'].eq('flagged').sum():,}"
    )

    print("\nMETRIC COVERAGE")
    print(coverage.to_string(index=False))

    print("\nCOMPANY METRIC COVERAGE")
    print(company_summary.to_string())

    print("\nAVAILABILITY STATUS")

    print(
        readiness_report["status"]
        .value_counts()
        .to_string()
    )

    print("\nREPORTS GENERATED")

    for filename in outputs:

        print(output_dir / filename)

    print("\nVALIDATION SUMMARY")
    print("Point-in-time input selection: PASSED")
    print("Metric availability intervals: PASSED")
    print("Cross-company lineage protection: PASSED")
    print("Metric version numbering: PASSED")
    print("Metric coverage reconciliation: PASSED")
    print("Missing values imputed: 0")
    print("Existing datasets modified: 0")
    print("Database records inserted: 0")
    print("Network requests: 0")

    print("\nFinancial metric calculation: COMPLETED")


if __name__ == "__main__":
    main()