"""Regression tests for extended first-quarter recovery, without real SEC data."""
import unittest
from datetime import date

from src.preprocessing.build_expanded_fiscal_calendars_v2 import (
    discover_periods, select_annual, construct_full_year,
    verify_baseline_quarters, partial_quarters,
)

COMPANY = {"ticker": "TEST", "cik": "0000000042", "sector": "Retail"}


def row(start, end, filed, accession, fy, fp, form="10-Q"):
    return {
        "taxonomy": "us-gaap", "xbrl_tag": "NetIncomeLoss", "unit": "USD",
        "period_start": date.fromisoformat(start), "period_end": date.fromisoformat(end),
        "filing_date": date.fromisoformat(filed), "form_type": form,
        "accession_number": accession, "reported_fiscal_year": fy,
        "reported_fiscal_period": fp,
    }


def extended_year():
    # A synthetic 52-week year: 16 + 12 + 12 + 12 weeks.
    return [
        row("2014-09-29", "2015-01-18", "2015-02-18", "q1", 2015, "Q1"),
        row("2014-09-29", "2015-04-12", "2015-05-14", "q2", 2015, "Q2"),
        row("2014-09-29", "2015-07-05", "2015-08-06", "q3", 2015, "Q3"),
        row("2014-09-29", "2015-09-27", "2015-11-19", "annual", 2015, "FY", "10-K"),
    ]


def construct(records, pilot=False):
    annual, periods, evidence = discover_periods(COMPANY, records)
    selected, _, _ = select_annual(COMPANY, annual, evidence, pilot)
    assert len(selected) == 1
    quarters, failures, _ = construct_full_year(selected[0], periods, evidence, pilot)
    return quarters, failures, evidence, selected[0]


class TestExtendedQuarterRecovery(unittest.TestCase):
    def test_16_week_first_quarter(self):
        quarters, failures, evidence, annual = construct(extended_year())
        self.assertEqual(failures, [])
        self.assertEqual([r["duration_days"] for r in quarters], [112, 84, 84, 84])
        self.assertEqual(sum(r["duration_days"] for r in quarters), 364)
        self.assertEqual(quarters[0]["boundary_available_from"], date(2015, 2, 18))
        self.assertEqual(quarters[0]["calendar_method"], "extended_first_quarter_evidence")
        self.assertTrue(quarters[0]["standalone_boundary_confirmed"])
        self.assertEqual(len(partial_quarters(COMPANY, evidence, {2015}, {2015: annual})), 0)

    def test_53_week_extended_year(self):
        rows = extended_year()
        rows[-1] = row("2014-09-29", "2015-10-04", "2015-11-19", "annual", 2015, "FY", "10-K")
        quarters, failures, _, _ = construct(rows)
        self.assertEqual(failures, [])
        self.assertEqual([r["duration_days"] for r in quarters], [112, 84, 84, 91])

    def test_without_current_q1_evidence_no_recovery(self):
        rows = extended_year()
        rows[0]["reported_fiscal_period"] = ""
        quarters, failures, _, _ = construct(rows)
        self.assertEqual(quarters, [])
        self.assertEqual(failures[0]["status"], "missing_boundary")

    def test_without_current_q2_evidence_no_recovery(self):
        rows = extended_year()
        rows[1]["reported_fiscal_period"] = ""
        quarters, failures, _, _ = construct(rows)
        self.assertEqual(quarters, [])
        self.assertTrue(failures)

    def test_conflicting_fiscal_label_no_recovery(self):
        rows = extended_year()
        rows[0]["reported_fiscal_year"] = 2014
        quarters, failures, _, _ = construct(rows)
        self.assertEqual(quarters, [])
        self.assertTrue(failures)

    def test_competing_first_quarter_dates_no_recovery(self):
        rows = extended_year()
        rows.append(row("2014-09-29", "2015-01-25", "2015-02-19", "q1b", 2015, "Q1"))
        quarters, failures, _, _ = construct(rows)
        self.assertEqual(quarters, [])
        self.assertTrue(failures)

    def test_pilot_preserves_original_restriction(self):
        quarters, failures, _, _ = construct(extended_year(), pilot=True)
        self.assertEqual(quarters, [])
        self.assertTrue(failures)

    def test_baseline_exact_comparison(self):
        quarters, _, _, _ = construct(extended_year())
        baseline = [{key: str(value) for key, value in quarters[0].items()}]
        self.assertEqual(len(verify_baseline_quarters(baseline, quarters)), 3)
        changed = [dict(quarters[0], duration_days=111), *quarters[1:]]
        with self.assertRaises(ValueError):
            verify_baseline_quarters(baseline, changed)
        with self.assertRaises(ValueError):
            verify_baseline_quarters(baseline, quarters[1:])


if __name__ == "__main__":
    unittest.main()
