"""Regression tests for expanded financial versions and pilot isolation."""
import unittest
from datetime import date
from decimal import Decimal

from src.preprocessing.generate_expanded_financial_versions import (
    collect_company, process_groups, validate_row, reconcile_pilot_file,
    canonical_cell, build_candidate,
)
from src.preprocessing.validate_mapping_coverage import load_configuration
from src.preprocessing.verified_mapping import VerifiedMappingEngine, VerifiedMappingDecision, VerifiedMappingStatus
from src.preprocessing.provisional_recovery import RecoveryDecision
from src.preprocessing.point_in_time import PointInTimeSelector

NEW = {"cik":"0000000042","ticker":"NEW","sector":"Technology"}
PILOT = {"cik":"0000320193","ticker":"AAPL","sector":"Technology"}
PILOT_CIKS = {PILOT["cik"]}


def observation(company, tag="Assets", start=None, value="100", filed="2020-04-30", suffix="1"):
    return dict(ticker=company["ticker"],cik=company["cik"],taxonomy="us-gaap",
                xbrl_tag=tag,unit="USD",reported_value=Decimal(value),period_start=start,
                period_end=date(2020,3,31),filing_date=date.fromisoformat(filed),
                accession_number="0000000042-20-00000"+suffix,form_type="10-Q",
                reported_fiscal_year=2020,reported_fiscal_period="Q1",source_record_hash=suffix*64,
                source_file_hash="a"*64)


class Recover:
    def __init__(self):
        self.calls = 0

    def evaluate(self, concept, record):
        self.calls += 1
        return RecoveryDecision("provisional_candidate","PRTEST","representative_sample","fixture")


class TestExpandedFinancialVersions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lookup = load_configuration()[2]
        cls.engine = VerifiedMappingEngine()

    def collect(self, company, rows, recovery=None):
        return collect_company(company,rows,self.lookup,self.engine,recovery or Recover(),PILOT_CIKS)

    def test_new_company_strict_only(self):
        recovery = Recover()
        strict,provisional,counts,pending = self.collect(NEW,[
            observation(NEW),
            observation(NEW,"Revenues",date(2020,1,1),suffix="2"),
        ],recovery)
        self.assertIs(strict,provisional)
        self.assertEqual(recovery.calls,0)
        self.assertEqual(counts["strict_candidates"],1)
        self.assertEqual(counts["new_company_evidence_pending"],1)
        self.assertEqual(sum(pending.values()),1)

    def test_pilot_recovery_does_not_leak_into_strict(self):
        recovery = Recover()
        strict,provisional,counts,pending = self.collect(PILOT,[
            observation(PILOT),
            observation(PILOT,"RevenueFromContractWithCustomerExcludingAssessedTax",
                        date(2020,1,1),suffix="2"),
        ],recovery)
        self.assertEqual(recovery.calls,1)
        self.assertEqual(sum(map(len,strict.values())),1)
        self.assertEqual(sum(map(len,provisional.values())),2)
        self.assertEqual(counts["pilot_provisional_candidates"],1)
        datasets,summary,_ = process_groups(provisional,"provisional",True,PointInTimeSelector())
        self.assertEqual(summary["evidence_provisional_candidate"],1)
        selected = [r for r in datasets["historical_financial_versions.csv"] if r["concept_code"]=="revenue"][0]
        self.assertEqual(selected["recovery_rule_id"],"PRTEST")
        self.assertFalse(selected["individually_verified"])

    def test_equivalent_later_value_not_a_new_historical_version(self):
        strict,_,_,_ = self.collect(NEW,[
            observation(NEW),
            observation(NEW,filed="2021-04-30",suffix="2"),
        ])
        data,summary,_ = process_groups(strict,"strict",False,PointInTimeSelector())
        self.assertEqual(summary["historical_versions"],1)
        self.assertEqual(data["historical_financial_versions.csv"][0]["available_from"],date(2020,4,30))
        self.assertEqual(data["latest_financial_observations.csv"][0]["filing_date"],date(2021,4,30))

    def test_conflict_withheld_then_later_resolution(self):
        strict,_,_,_ = self.collect(NEW,[
            observation(NEW),
            observation(NEW,value="105",filed="2020-05-20",suffix="2"),
            observation(NEW,value="110",filed="2020-05-20",suffix="3"),
            observation(NEW,value="115",filed="2020-07-31",suffix="4"),
        ])
        data,summary,_ = process_groups(strict,"strict",False,PointInTimeSelector())
        versions = data["historical_financial_versions.csv"]
        self.assertEqual([r["selection_status"] for r in versions],["selected","ambiguous","selected"])
        self.assertEqual(versions[0]["available_until"],date(2020,5,19))
        self.assertEqual(versions[1]["available_until"],date(2020,7,30))
        self.assertIsNone(versions[1]["standardized_value"])
        self.assertEqual(versions[2]["standardized_value"],"115")
        self.assertEqual(summary["version_status_ambiguous"],1)

    def test_source_window_and_eligibility_reconciliation(self):
        valid = observation(NEW)
        old = dict(valid,period_end=date(2013,12,31))
        invalid = dict(valid,filing_date=date(2020,3,30))
        strict,_,counts,_ = self.collect(NEW,[valid,old,invalid])
        self.assertEqual(counts["mapping_pairs"],3)
        self.assertEqual(counts["audit_eligible"],2)
        self.assertEqual(counts["eligible_outside_version_window"],1)
        self.assertEqual(counts["audit_invalid_chronology"],1)
        self.assertEqual(sum(map(len,strict.values())),1)

    def test_observation_company_identity_checked(self):
        with self.assertRaises(ValueError):
            self.collect(NEW,[observation(PILOT)])

    def test_reject_provisional_outside_original_pilot(self):
        mapping = self.lookup[("us-gaap","Revenues")][0]
        decision = VerifiedMappingDecision(VerifiedMappingStatus.EVIDENCE_REQUIRED,"conditional",None,"fixture")
        candidate = build_candidate(observation(NEW,"Revenues",date(2020,1,1)),mapping,decision,
                                    RecoveryDecision("provisional_candidate","PRTEST","representative_sample","fixture"))
        with self.assertRaises(ValueError):
            validate_row(candidate,"provisional",False)
        with self.assertRaises(ValueError):
            validate_row(candidate,"strict",True)

    def test_exact_pilot_reconciliation_normalizes_optional_integer_not_values(self):
        groups,_,_,_ = self.collect(PILOT,[observation(PILOT)])
        data,_,_ = process_groups(groups,"strict",True,PointInTimeSelector())
        filename = "historical_financial_versions.csv"
        rows = data[filename]
        old = [{k:"" if v is None else str(v) for k,v in r.items()} for r in rows]
        old[0]["reported_fiscal_year"] = "2020.0"
        self.assertEqual(reconcile_pilot_file(old,rows,filename),1)
        legacy = [{k:v for k,v in old[0].items() if k not in {
            "mapping_status","evidence_level","recovery_rule_id","individually_verified"
        }}]
        self.assertEqual(reconcile_pilot_file(legacy,rows,filename,"strict"),1)
        with self.assertRaises(ValueError):
            reconcile_pilot_file(legacy,rows,filename,"provisional")
        old[0]["standardized_value"] = "999"
        with self.assertRaises(ValueError):
            reconcile_pilot_file(old,rows,filename)


if __name__ == "__main__":
    unittest.main()
