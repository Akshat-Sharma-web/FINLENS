"""Synthetic tests of the expanded mapping candidate audit."""
import csv
import tempfile
import unittest
from collections import defaultdict
from datetime import date
from pathlib import Path

from src.preprocessing.audit_expanded_mapping_coverage import (
    add_roles, coverage_counts, eligibility, load_mappings, parse_bool,
    period_index, unique_index,
)

CIK = "0000000042"


def quarter(q, start, end, filed, fy_start="2020-01-01"):
    return {"cik": CIK, "fiscal_year": "2020", "fiscal_quarter": str(q),
            "period_start": start, "period_end": end,
            "fiscal_year_start": fy_start, "boundary_available_from": filed}


def record(**changes):
    r = {"unit": "USD", "period_start": date(2020, 1, 1),
         "period_end": date(2020, 3, 31), "filing_date": date(2020, 4, 30),
         "form_type": "10-Q"}
    r.update(changes)
    return r


class TestExpandedMappingCoverage(unittest.TestCase):
    def test_exact_roles_and_opening_balance(self):
        index, keys = period_index([
            quarter(1,"2020-01-01","2020-03-31","2020-04-30"),
            quarter(2,"2020-04-01","2020-06-30","2020-07-30"),
        ])
        self.assertEqual(len(keys), 2)
        self.assertEqual(index[(CIK,None,date(2019,12,31))][0][2], "opening_balance")
        self.assertEqual(index[(CIK,date(2020,1,1),date(2020,6,30))][0][2], "six_month_ytd")
        self.assertEqual(index[(CIK,date(2020,4,1),date(2020,6,30))][0][2], "standalone_quarter")
        self.assertNotIn((CIK,date(2020,4,2),date(2020,6,30)), index)

    def test_chronology_and_duplicate_checks(self):
        q = quarter(1,"2020-01-01","2020-03-31","2020-04-30")
        with self.assertRaises(ValueError):
            period_index([q,q])
        with self.assertRaises(ValueError):
            period_index([dict(q,boundary_available_from="2020-03-30")])
        with self.assertRaises(ValueError):
            period_index([quarter(4,"2020-10-01","2020-12-31","2021-02-10")],partial=True)

    def test_candidate_eligibility(self):
        mapping = {"expected_unit":"USD","period_type":"duration"}
        self.assertEqual(eligibility(record(),mapping),"eligible")
        self.assertEqual(eligibility(record(unit="shares"),mapping),"unit_mismatch")
        self.assertEqual(eligibility(record(period_start=None),mapping),"period_type_mismatch")
        self.assertEqual(eligibility(record(form_type="8-K"),mapping),"unsupported_form")
        self.assertEqual(eligibility(record(filing_date=date(2020,3,30)),mapping),"invalid_chronology")

    def test_repeated_disclosure_not_extra_coverage(self):
        groups = defaultdict(set)
        role = [(2020,1,"standalone_quarter",date(2020,3,31),date(2020,4,30))]
        for filed in (date(2020,4,30),date(2021,4,30)):
            add_roles(groups,role,{"direct_policy_candidate":True},filed)
        self.assertEqual(coverage_counts(groups)["direct_role_quarters"],1)
        self.assertEqual(coverage_counts(groups)["direct_policy_role_quarters_by_90d"],1)

    def test_calendar_availability_and_evidence_policy_kept_separate(self):
        groups = defaultdict(set)
        role = [(2020,1,"instant_balance",date(2020,3,31),date(2020,8,5))]
        add_roles(groups,role,{"direct_policy_candidate":False},date(2020,4,30))
        counts = coverage_counts(groups)
        self.assertEqual(counts["direct_role_quarters"],1)
        self.assertEqual(counts["direct_role_quarters_by_90d"],0)
        self.assertEqual(counts["direct_policy_role_quarters"],0)

    def test_cumulative_and_opening_not_direct_quarters(self):
        groups = defaultdict(set)
        roles = [(2020,4,"annual_total",date(2020,12,31),date(2021,2,10)),
                 (2020,1,"opening_balance",date(2020,3,31),date(2020,4,30))]
        add_roles(groups,roles,{"direct_policy_candidate":True},date(2021,2,10))
        counts = coverage_counts(groups)
        self.assertEqual(counts["direct_role_quarters"],0)
        self.assertEqual(counts["cumulative_input_quarters"],1)
        self.assertEqual(counts["opening_balance_quarters"],1)

    def test_partial_calendar_does_not_inflate_main_coverage(self):
        groups = defaultdict(set)
        add_roles(groups,[(2020,1,"instant_balance",date(2020,3,31),date(2020,4,30))],
                  {"direct_policy_candidate":True},date(2020,4,30),partial=True)
        counts = coverage_counts(groups)
        self.assertEqual(counts["direct_role_quarters"],0)
        self.assertEqual(counts["partial_direct_role_quarters_not_integrated"],1)

    def test_config_join_and_direct_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = {
                "financial_concepts.csv": [{"concept_code":"assets","period_type":"instant","expected_unit":"USD"}],
                "concept_mappings.csv": [{"concept_code":"assets","taxonomy":"us-gaap","xbrl_tag":"Assets"}],
                "mapping_policy_assignments.csv": [{"concept_code":"assets","taxonomy":"us-gaap","xbrl_tag":"Assets","policy_code":"direct"}],
                "mapping_policies.csv": [{"policy_code":"direct","automatic_selection":"true","requires_scope_verification":"false"}],
            }
            for name, rows in data.items():
                with (root/name).open("w",newline="") as f:
                    writer = csv.DictWriter(f,fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)
            concepts, index, count = load_mappings(root)
            self.assertEqual(count,1)
            self.assertTrue(index[("us-gaap","Assets")][0]["direct_policy_candidate"])
            self.assertIn("assets",concepts)
            (root/"mapping_policy_assignments.csv").write_text("concept_code,taxonomy,xbrl_tag,policy_code\n")
            with self.assertRaises(ValueError):
                load_mappings(root)


if __name__ == "__main__":
    unittest.main()
