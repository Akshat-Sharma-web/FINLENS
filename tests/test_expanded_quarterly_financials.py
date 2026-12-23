import unittest
import json
import sys
from pathlib import Path
from datetime import date
from decimal import Decimal

try:
    from src.preprocessing import convert_expanded_quarterly_financials as m
    from src.preprocessing import align_expanded_financial_periods as a
except ModuleNotFoundError as exc:
    if exc.name != "src":
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parent / "review_source"))
    import convert_expanded_quarterly_financials as m
    import align_expanded_financial_periods as a

CIK = "0000000099"
REGISTRY = {CIK: dict(ticker="NEW", sector="Technology")}
CONCEPTS = {
    "total_assets": dict(expected_unit="USD", period_type="instant"),
    "revenue": dict(expected_unit="USD", period_type="duration"),
}
CALENDAR = []
for q, start, end, available in [
    (1, "2020-01-01", "2020-03-31", "2020-04-30"),
    (2, "2020-04-01", "2020-06-30", "2020-07-30"),
    (3, "2020-07-01", "2020-09-30", "2020-10-30"),
    (4, "2020-10-01", "2020-12-31", "2021-02-28"),
]:
    CALENDAR.append(dict(cik=CIK, fiscal_year="2020", fiscal_quarter=str(q),
                         period_start=start, period_end=end, fiscal_year_start="2020-01-01",
                         fiscal_year_end="2020-12-31", boundary_available_from=available,
                         annual_calendar_available_from="2021-02-28", calendar_status="provisional"))
CAL = {m.calendar_key(r): r for r in CALENDAR}


def aligned(q=1, role="standalone_quarter", value="100", **kwargs):
    cal = CAL[(CIK, 2020, q)]
    start = "" if role == "instant_balance" else (
        cal["period_start"] if role == "standalone_quarter" else "2020-01-01")
    row = dict(cik=CIK, ticker="NEW", concept_code="total_assets" if role == "instant_balance" else "revenue",
               unit="USD", period_start=start, period_end=cal["period_end"],
               filing_date=cal["boundary_available_from"], available_from=cal["boundary_available_from"],
               available_until="", version_number="1", selection_status="selected",
               alignment_status="matched", alignment_type=role, fiscal_year="2020", fiscal_quarter=str(q),
               quarter_start=cal["period_start"], quarter_end=cal["period_end"],
               fiscal_year_start=cal["fiscal_year_start"], fiscal_year_end=cal["fiscal_year_end"],
               boundary_available_from=cal["boundary_available_from"], calendar_status=cal["calendar_status"],
               alignment_available_from=cal["boundary_available_from"], usable_availability_interval="True",
               taxonomy="us-gaap", xbrl_tag="Assets" if role == "instant_balance" else "Revenues",
               accession_number=f"0000000099-20-00000{q}", source_record_hash=str(q)*64,
               source_file_hash="b"*64, standardized_value=value, reported_value=value,
               mapping_status="strict_accepted", evidence_level="direct_mapping_policy",
               recovery_rule_id="", evidence_id="", individually_verified="False", policy_code="direct")
    row.update(kwargs)
    return row


def recovered(row):
    return dict(row, mapping_status="provisional_candidate", evidence_level="representative_sample",
                recovery_rule_id="ER00001", individually_verified="False", policy_code="conditional")


class TestExpandedQuarterlyConversion(unittest.TestCase):
    def run_conversion(self, rows, mode="strict", calendar=CAL):
        groups, counts = m.load_groups(rows, calendar, CONCEPTS, REGISTRY, mode)
        versions, validated = m.convert(groups, calendar, mode)
        return versions, counts, validated

    def test_instant_remains_direct(self):
        rows, counts, _ = self.run_conversion([aligned(role="instant_balance", value="321.01")])
        self.assertEqual(rows[0]["standardized_value"], "321.01")
        self.assertEqual(rows[0]["calculation_method"], "direct")
        self.assertEqual(counts["eligible_rows"], 1)

    def test_cumulative_differences(self):
        rows, _, _ = self.run_conversion([aligned(value="100.25"),
            aligned(2, "six_month_ytd", "250.75"), aligned(3, "nine_month_ytd", "400.875"),
            aligned(4, "annual_total", "590.9")])
        self.assertEqual([Decimal(r["standardized_value"]) for r in rows],
                         list(map(Decimal, ["100.25","150.50","150.125","190.025"])))
        self.assertEqual([r["calculation_method"] for r in rows],
                         ["direct","ytd_difference","ytd_difference","annual_difference"])

    def test_direct_wins_with_conflict_retained(self):
        rows, _, _ = self.run_conversion([aligned(value="100"), aligned(2, "six_month_ytd", "250"),
                                           aligned(2, value="140", source_record_hash="c"*64)])
        q2 = [r for r in rows if r["fiscal_quarter"] == 2][0]
        self.assertEqual(q2["standardized_value"], "140")
        self.assertEqual(q2["comparison_difference"], "-10")
        self.assertIn("direct_derived_value_conflict", json.loads(q2["quality_reasons"]))
        self.assertEqual(len(json.loads(q2["comparison_lineage"])), 2)

    def test_provisional_propagation(self):
        rows, _, _ = self.run_conversion([aligned(), recovered(aligned(2, "six_month_ytd", "250"))], "provisional")
        q2 = rows[-1]
        self.assertEqual(q2["mapping_status"], "provisional_candidate")
        self.assertEqual(q2["provisional_source_count"], 1)
        self.assertFalse(q2["all_sources_individually_verified"])

    def test_provisional_comparison_identified(self):
        rows, _, _ = self.run_conversion([aligned(), recovered(aligned(2, "six_month_ytd", "250")),
                                          aligned(2, value="150", source_record_hash="c"*64)], "provisional")
        self.assertEqual(rows[-1]["mapping_status"], "strict_accepted")
        self.assertTrue(rows[-1]["comparison_contains_provisional_inputs"])

    def test_strict_rejects_recovery(self):
        with self.assertRaises(ValueError):
            self.run_conversion([recovered(aligned())])

    def test_expired_preserved_not_converted(self):
        row = aligned(available_from="2020-04-20", filing_date="2020-04-20", available_until="2020-04-29",
                      usable_availability_interval="False")
        rows, counts, _ = self.run_conversion([row])
        self.assertEqual(rows, [])
        self.assertEqual(counts["expired_rows"], 1)

    def test_missing_prior_not_imputed(self):
        rows, _, _ = self.run_conversion([aligned(2, "six_month_ytd", "250")])
        self.assertEqual(rows, [])

    def test_expiry_gap_and_restated_version(self):
        rows, _, _ = self.run_conversion([aligned(available_until="2020-05-10"),
            aligned(value="101", version_number="2", available_from="2020-06-01",
                    filing_date="2020-06-01", alignment_available_from="2020-06-01", source_record_hash="c"*64)])
        self.assertEqual(rows[0]["available_until"], date(2020, 5, 10))
        self.assertEqual(rows[1]["available_from"], date(2020, 6, 1))
        self.assertEqual(rows[1]["version_number"], 2)
        self.assertEqual(len(m.snapshots(rows)[m.FILES[2]]), 1)

    def test_duplicate_and_partial_rejected(self):
        with self.assertRaises(ValueError):
            self.run_conversion([aligned(), aligned()])
        with self.assertRaises(ValueError):
            self.run_conversion([aligned()], calendar={})

    def test_invalid_role_rejected(self):
        with self.assertRaises(ValueError):
            self.run_conversion([aligned(2, "nine_month_ytd")])
        with self.assertRaises(ValueError):
            self.run_conversion([aligned(period_start="2020-01-02")])

    def test_legacy_pilot_comparison(self):
        rows, _, _ = self.run_conversion([aligned()])
        old = dict(rows[0])
        old.pop("comparison_contains_provisional_inputs")
        lineage = json.loads(old["source_lineage"])
        lineage[0].pop("evidence_level")
        old["source_lineage"] = json.dumps(lineage)
        self.assertEqual(m.compare_pilot([old], rows), 1)
        old["standardized_value"] = "99"
        with self.assertRaises(ValueError):
            m.compare_pilot([old], rows)

    def test_coverage_retains_missing_company_concepts(self):
        rows, _, _ = self.run_conversion([aligned()])
        company, summary = m.coverage(rows, CAL, CONCEPTS, REGISTRY)
        self.assertEqual(len(company), 2)
        revenue = next(r for r in summary if r["concept_code"] == "revenue")
        assets = next(r for r in summary if r["concept_code"] == "total_assets")
        self.assertEqual(revenue["available_quarters"], 1)
        self.assertEqual(revenue["expected_quarters"], 44)
        self.assertEqual(assets["available_quarters"], 0)

    def test_high_precision_exact(self):
        rows, _, _ = self.run_conversion([aligned(value="0.00000000000000000000000000001"),
            aligned(2, "six_month_ytd", "123456789012345678901234567890.123456789")])
        self.assertEqual(rows[-1]["standardized_value"],
                         "123456789012345678901234567890.12345678899999999999999999999")


if __name__ == "__main__":
    unittest.main()
