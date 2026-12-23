"""Tests for the isolated expanded FINLENS fiscal calendar builder."""
from datetime import date, timedelta
import unittest

from src.preprocessing.build_expanded_fiscal_calendars import (
    discover_periods, select_annual, construct_full_year, partial_quarters,
    calendar_discontinuities, eligible, find_boundary,
)

COMPANY = {"ticker": "EXAMPLE", "cik": "0000000042", "sector": "Retail"}


def record(start, end, filed, accession, fy, fp, form="10-Q", **extra):
    result = {
        "taxonomy": "us-gaap", "xbrl_tag": "NetIncomeLoss", "unit": "USD",
        "period_start": date.fromisoformat(start),
        "period_end": date.fromisoformat(end),
        "filing_date": date.fromisoformat(filed),
        "form_type": form, "accession_number": accession,
        "reported_fiscal_year": fy, "reported_fiscal_period": fp,
    }
    result.update(extra)
    return result


def regular_year():
    return [
        record("2019-02-01", "2019-04-30", "2019-05-21", "q1", 2019, "Q1"),
        record("2019-02-01", "2019-07-31", "2019-08-22", "q2", 2019, "Q2"),
        record("2019-02-01", "2019-10-31", "2019-11-20", "q3", 2019, "Q3"),
        record("2019-02-01", "2020-01-31", "2020-03-10", "annual", 2019, "FY", "10-K"),
    ]


def process(rows, company=COMPANY, pilot=False):
    annual, periods, evidence = discover_periods(company, rows)
    selected, alternatives, unresolved = select_annual(company, annual, evidence, pilot)
    return selected, alternatives, unresolved, periods, evidence


class TestExpandedFiscalCalendars(unittest.TestCase):
    def test_retail_fiscal_year_and_comparatives(self):
        rows = regular_year()
        rows.append(record("2018-02-01", "2019-01-31", "2020-03-10",
                           "annual", 2019, "FY", "10-K"))
        selected, _, unresolved, periods, evidence = process(rows)
        self.assertEqual([r["fiscal_year"] for r in selected], [2019])
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0]["selection_status"], "no_current_annual_fiscal_year_label")
        quarters, failures, _ = construct_full_year(selected[0], periods, evidence, False)
        self.assertEqual(failures, [])
        self.assertEqual(len(quarters), 4)
        self.assertEqual(sum(r["duration_days"] for r in quarters), 365)
        self.assertEqual(quarters[0]["boundary_available_from"], date(2019, 5, 21))
        self.assertEqual(quarters[3]["boundary_available_from"], date(2020, 3, 10))
        for first, second in zip(quarters, quarters[1:]):
            self.assertEqual(first["period_end"] + timedelta(days=1), second["period_start"])

    def test_legacy_target_convention(self):
        company = dict(COMPANY, ticker="TGT")
        selected, _, unresolved, periods, evidence = process(regular_year(), company, True)
        self.assertEqual(unresolved, [])
        self.assertEqual(selected[0]["fiscal_year"], 2019)
        quarters, failures, _ = construct_full_year(selected[0], periods, evidence, True)
        self.assertEqual(failures, [])
        self.assertEqual(len(quarters), 4)
        self.assertEqual(quarters[2]["boundary_available_from"], date(2019, 11, 20))

    def test_conflicting_annual_year_labels_withheld(self):
        rows = regular_year()
        rows.append(record("2019-02-01", "2020-01-31", "2020-03-20",
                           "annual2", 2020, "FY", "10-K/A"))
        selected, _, unresolved, _, _ = process(rows)
        self.assertEqual(selected, [])
        self.assertEqual(unresolved[0]["selection_status"], "conflicting_current_annual_fiscal_year_labels")

    def test_no_annual_partial_year_retained_only(self):
        selected, _, _, _, evidence = process(regular_year()[:2])
        self.assertEqual(selected, [])
        partial = partial_quarters(COMPANY, evidence, set(), {})
        self.assertEqual([r["fiscal_quarter"] for r in partial], [1, 2])
        self.assertTrue(all(r["status"] == "partial_year_evidence_not_integrated" for r in partial))

    def test_competing_current_quarter_boundaries_withheld(self):
        rows = regular_year()
        rows.append(record("2019-02-01", "2019-05-01", "2019-05-22",
                           "q1-second", 2019, "Q1"))
        selected, _, _, periods, evidence = process(rows)
        quarters, failures, _ = construct_full_year(selected[0], periods, evidence, False)
        self.assertEqual(quarters, [])
        self.assertEqual(failures[0]["status"], "conflicting_current_quarter_boundaries")

    def test_inconsistent_quarter_year_label_withheld(self):
        rows = regular_year()
        rows[0]["reported_fiscal_year"] = 2020
        selected, _, _, periods, evidence = process(rows)
        quarters, failures, _ = construct_full_year(selected[0], periods, evidence, False)
        self.assertEqual(quarters, [])
        self.assertEqual(failures[0]["status"], "conflicting_current_quarter_year_labels")

    def test_unlabelled_boundary_waits_for_annual_label(self):
        rows = regular_year()
        rows[0]["reported_fiscal_period"] = ""
        selected, _, _, periods, evidence = process(rows)
        quarters, failures, _ = construct_full_year(selected[0], periods, evidence, False)
        self.assertEqual(failures, [])
        self.assertEqual(quarters[0]["boundary_available_from"], date(2020, 3, 10))
        self.assertEqual(quarters[1]["boundary_available_from"], date(2020, 3, 10))

    def test_early_filing_and_instant_not_eligible(self):
        row = regular_year()[0]
        self.assertFalse(eligible(dict(row, filing_date=date(2019, 4, 29))))
        self.assertFalse(eligible(dict(row, period_start=None)))
        self.assertFalse(eligible(dict(row, unit="shares")))

    def test_53_week_calendar(self):
        rows = [
            record("2022-09-25", "2022-12-24", "2023-01-30", "q1", 2023, "Q1"),
            record("2022-09-25", "2023-03-25", "2023-04-28", "q2", 2023, "Q2"),
            record("2022-09-25", "2023-06-24", "2023-07-30", "q3", 2023, "Q3"),
            record("2022-09-25", "2023-09-30", "2023-11-02", "annual", 2023, "FY", "10-K"),
        ]
        selected, _, _, periods, evidence = process(rows)
        self.assertEqual(selected[0]["calendar_type"], "53_week")
        quarters, failures, _ = construct_full_year(selected[0], periods, evidence, False)
        self.assertEqual(failures, [])
        self.assertEqual([r["duration_days"] for r in quarters], [91, 91, 91, 98])

    def test_missing_year_discontinuity_preserved(self):
        rows = [
            record("2018-01-01", "2018-12-31", "2019-02-15", "annual18", 2018, "FY", "10-K"),
            record("2020-01-01", "2020-12-31", "2021-02-15", "annual20", 2020, "FY", "10-K"),
        ]
        selected, _, _, _, _ = process(rows)
        gaps = calendar_discontinuities(selected)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["difference_days"], 365)
        self.assertEqual(gaps[0]["discontinuity_type"], "gap")


if __name__ == "__main__":
    unittest.main()
