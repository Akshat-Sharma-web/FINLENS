import json
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

try:
    from src.preprocessing import generate_recovered_financial_versions as r
except ModuleNotFoundError as exc:
    if exc.name != "src":
        raise
    import generate_recovered_financial_versions as r

# The local development environment can use the provided source-only archive.
# In the installed project, these imports resolve to the user's actual modules.
try:
    from src.preprocessing import generate_expanded_financial_versions as base
except ModuleNotFoundError as exc:
    if exc.name != "src":
        raise
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parent/"review_source"))
    from src.preprocessing import generate_expanded_financial_versions as base
from src.preprocessing.provisional_recovery import RecoveryDecision
from src.preprocessing.verified_mapping import VerifiedMappingStatus

CIK="0000000099"
COMPANY=dict(cik=CIK,ticker="NEW",sector="Technology")
PILOT="0000320193"
DAY=date(2020,3,31)


def rule(**overrides):
    data=dict(**COMPANY,rule_id="ER00001",concept_code="revenue",taxonomy="us-gaap",xbrl_tag="Revenues",
              policy_code="conditional",alignment_type="standalone_quarter",recovery_status="provisional",
              evidence_level="representative_sample",technical_scope_status="all_exact_primary_candidates",
              sample_count="3",semantic_candidate_count="3",exact_matches="3",primary_statement_count="3",
              sample_review_ids=json.dumps(["1","2","3"]),valid_period_end_from="2015-03-31",
              valid_period_end_to="2025-03-31",individually_verified="false",scope_verified_individually="false",
              requires_conflict_check="true",decision_reason="test")
    data.update(overrides)
    return data


def observation(**kw):
    d=dict(ticker="NEW",cik=CIK,taxonomy="us-gaap",xbrl_tag="Revenues",unit="USD",
           reported_value=Decimal("100"),period_start=date(2020,1,1),period_end=DAY,
           filing_date=date(2020,4,30),accession_number="0000000099-20-000001",form_type="10-Q",
           reported_fiscal_year=2020,reported_fiscal_period="Q1",source_record_hash="a"*64,source_file_hash="b"*64)
    d.update(kw)
    return d


def index_for(o, role="standalone_quarter"):
    return {(o["cik"],o["period_start"],o["period_end"]):[(2020,1,role,o["period_end"],o["filing_date"])]}


def candidate(o, strict=False, priority=1):
    return dict(o,concept_code="revenue",mapping_priority=priority,
                standardized_candidate_value=o["reported_value"],
                evidence_id=None,policy_code="conditional",
                mapping_status="strict_accepted" if strict else "provisional_candidate",
                evidence_level="direct_mapping_policy" if strict else "representative_sample",
                recovery_rule_id=None if strict else "ER00001",individually_verified=False)


class TestRecoveredFinancialVersions(unittest.TestCase):
    def engine(self,*rules):
        return r.ExpandedRecoveryRules(list(rules) or [rule()],{CIK:COMPANY},{PILOT})

    def test_role_and_identity(self):
        o=observation()
        engine=self.engine()
        self.assertEqual(engine.evaluate(o,"revenue","conditional",index_for(o))[0],"provisional_candidate")
        self.assertEqual(engine.evaluate(o,"revenue","conditional",index_for(o,"annual_total"))[0],"no_scoped_rule")
        self.assertEqual(engine.evaluate(o,"revenue","conditional",{})[0],"no_complete_calendar_role")
        self.assertEqual(engine.evaluate(o,"revenue","direct",index_for(o))[0],"nonconditional_policy")

    def test_pilot_isolation(self):
        engine=self.engine()
        o=observation(cik=PILOT)
        self.assertEqual(engine.evaluate(o,"revenue","conditional",index_for(o))[0],"pilot_isolated")
        with self.assertRaises(ValueError):
            self.engine(rule(cik=PILOT))

    def test_out_of_range(self):
        o=observation(period_end=date(2025,6,30),filing_date=date(2025,8,1))
        self.assertEqual(self.engine().evaluate(o,"revenue","conditional",index_for(o))[0],"outside_sample_period_range")

    def test_ambiguous_role(self):
        o=observation()
        idx=index_for(o)
        next(iter(idx.values())).append((2020,2,"annual_total",DAY,DAY))
        self.assertEqual(self.engine().evaluate(o,"revenue","conditional",idx)[0],"ambiguous_calendar_role")

    def test_opening_only_not_recovered(self):
        o=observation(period_start=None)
        self.assertEqual(self.engine().evaluate(o,"revenue","conditional",index_for(o,"opening_balance"))[0],"no_complete_calendar_role")

    def test_withheld_rule(self):
        o=observation()
        self.assertEqual(self.engine(rule(recovery_status="withheld")).evaluate(o,"revenue","conditional",index_for(o))[0],"rule_withheld")

    def test_bad_rule_evidence(self):
        for bad in (rule(semantic_candidate_count="2"),rule(individually_verified="true"),rule(valid_period_end_from="2026-01-01")):
            with self.assertRaises(ValueError):
                self.engine(bad)
        with self.assertRaises(ValueError):
            self.engine(rule(),rule(rule_id="another"))

    def test_overlay_preserves_unrelated_baseline(self):
        a=dict(cik=CIK,concept_code="revenue",unit="USD",period_start="2020-01-01",period_end="2020-03-31",standardized_value="100")
        b=dict(a,concept_code="total_assets")
        fresh=dict(a,standardized_value="120")
        self.assertEqual(r.overlay_rows([a,b],[fresh],{r.csv_group(a)}),[b,fresh])
        with self.assertRaises(ValueError):
            r.overlay_rows([a,b],[fresh],{r.csv_group(b)})

    def test_same_date_cross_tag_conflict_unresolved(self):
        a=observation()
        b=observation(xbrl_tag="SalesRevenueNet",reported_value=Decimal("99"),source_record_hash="c"*64)
        engine=self.engine(rule(),rule(rule_id="ER00002",xbrl_tag="SalesRevenueNet"))
        x=candidate(a); y=dict(candidate(b),recovery_rule_id="ER00002")
        group=base.PointInTimeSelector.group_key(x)
        datasets,conflicts=r.generate_affected({}, {group:[x,y]},engine,index_for(a),base,base.PointInTimeSelector())
        self.assertEqual(datasets["historical_financial_versions.csv"][0]["selection_status"],"ambiguous")
        self.assertIsNone(datasets["historical_financial_versions.csv"][0]["standardized_value"])
        self.assertEqual(len(conflicts),1)
        self.assertFalse(conflicts[0]["strict_precedence"])
        self.assertEqual(len(datasets["unresolved_selections.csv"]),2)

    def test_strict_precedence_after_availability(self):
        a=observation()
        b=observation(reported_value=Decimal("101"),filing_date=date(2021,4,30),source_record_hash="c"*64)
        x=candidate(a); y=candidate(b,strict=True)
        key=base.PointInTimeSelector.group_key(x)
        data,_=r.generate_affected({key:[y]},{key:[x]},self.engine(),index_for(a),base,base.PointInTimeSelector())
        history=data["historical_financial_versions.csv"]
        self.assertEqual(len(history),2)
        self.assertEqual(history[0]["mapping_status"],"provisional_candidate")
        self.assertEqual(history[0]["available_until"],date(2021,4,29))
        self.assertEqual(history[1]["mapping_status"],"strict_accepted")
        self.assertEqual(history[1]["standardized_value"],"101")
        self.assertEqual(data["latest_financial_observations.csv"][0]["mapping_status"],"strict_accepted")
        self.assertEqual(r.summarize_company(data,2)["reporting_groups"],1)

    def test_no_value_change_but_evidence_change_versioned(self):
        a=observation()
        b=observation(filing_date=date(2021,4,30),source_record_hash="c"*64)
        x=candidate(a); y=candidate(b,strict=True)
        key=base.PointInTimeSelector.group_key(x)
        data,_=r.generate_affected({key:[y]},{key:[x]},self.engine(),index_for(a),base,base.PointInTimeSelector())
        self.assertEqual(len(data["historical_financial_versions.csv"]),2)
        self.assertEqual(data["historical_financial_versions.csv"][0]["standardized_value"],
                         data["historical_financial_versions.csv"][1]["standardized_value"])

    def test_unresolved_source_role_and_range(self):
        a=observation()
        x=candidate(a)
        row=base.serialize_observation(x)
        row["recovery_rule_id"]="wrong"
        with self.assertRaises(ValueError):
            r.validate_recovered_row(row,self.engine(),index_for(a),base)


if __name__=="__main__":
    unittest.main()
