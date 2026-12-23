import json
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

try:
    from src.preprocessing import calculate_expanded_financial_metrics as m
except ModuleNotFoundError as exc:
    if exc.name != "src":
        raise
    sys.path.insert(0,str(Path(__file__).resolve().parent/"review_source"))
    import calculate_expanded_financial_metrics as m

CIK="0000000099"
REG={CIK:dict(ticker="NEW",sector="Technology")}
Q1=(CIK,2020,1)
Q2=(CIK,2020,2)
CAL=m.prepare_calendar([
    dict(cik=CIK,fiscal_year="2020",fiscal_quarter="1",period_start="2020-01-01",
         period_end="2020-03-31",boundary_available_from="2020-04-30"),
    dict(cik=CIK,fiscal_year="2020",fiscal_quarter="2",period_start="2020-04-01",
         period_end="2020-06-30",boundary_available_from="2020-07-30")
],REG)


def financial(concept,value,q=1,provisional=False,**kw):
    cal=CAL[(CIK,2020,q)]
    status="provisional_candidate" if provisional else "strict_accepted"
    row=dict(ticker="NEW",cik=CIK,fiscal_year="2020",fiscal_quarter=str(q),concept_code=concept,
             unit="USD",period_start=cal["period_start"].isoformat(),period_end=cal["period_end"].isoformat(),
             version_number="1",standardized_value=str(value),available_from=cal["boundary_available_from"].isoformat(),
             available_until="",mapping_status=status,quality_status="flagged" if provisional else "unverified",
             quality_reasons=json.dumps(["provisional_mapping_evidence"] if provisional else []),
             source_lineage=json.dumps([{"mapping_status":status}]),
             recovery_rule_ids=json.dumps(["ER00001"] if provisional else []))
    row.update(kw)
    return row


def definition(code,mode="strict"):
    return next(d for d in m.definitions_for(mode) if d["metric_code"]==code)


def calculate(financials,code="current_ratio",key=Q1,mode="strict",flags=None,calendar=CAL):
    flags=flags or {}
    idx,exact=m.build_financial_index(financials,calendar,mode,flags)
    d=definition(code,mode)
    rows,status=m.base.calculate_metric_versions(key,d,idx,calendar)
    for r in rows:m.validate_and_annotate(r,d,exact,calendar,mode,flags)
    return rows,status


class TestExpandedFinancialMetrics(unittest.TestCase):
    def test_definition_modes_and_disabled_debt(self):
        self.assertEqual(len(m.definitions_for("strict")),22)
        self.assertEqual(len(m.definitions_for("provisional")),26)
        self.assertIsNone(definition("debt_to_assets")["formula"])
        self.assertIsNone(definition("debt_to_equity")["formula"])

    def test_direct_ratio(self):
        rows,status=calculate([financial("current_assets",200),financial("current_liabilities",80)])
        self.assertEqual(status,"available")
        self.assertEqual(Decimal(rows[0]["metric_value"]),Decimal("2.5"))
        self.assertEqual(rows[0]["source_count"],2)

    def test_missing_inputs_not_imputed(self):
        rows,status=calculate([financial("current_assets",200)])
        self.assertEqual(rows,[])
        self.assertEqual(status,"missing_input:current_liabilities")

    def test_nonpositive_denominator(self):
        rows,status=calculate([financial("current_assets",200),financial("current_liabilities",0)])
        self.assertEqual(rows,[])
        self.assertEqual(status,"invalid_calculation")

    def test_debt_scope_withheld(self):
        rows,status=calculate([],code="debt_to_assets")
        self.assertEqual((rows,status),([],"scope_verification_required"))

    def test_provisional_primary_and_comparison_separate(self):
        a=financial("current_assets",200,provisional=True)
        b=financial("current_liabilities",80)
        rows,status=calculate([a,b],mode="provisional",flags={m.financial_key(b):True})
        self.assertTrue(rows[0]["contains_provisional_inputs"])
        self.assertTrue(rows[0]["contains_provisional_comparison_inputs"])
        self.assertEqual(rows[0]["quality_status"],"flagged")

    def test_strict_refuses_provisional_sources_and_comparisons(self):
        a=financial("current_assets",200)
        b=financial("current_liabilities",80,provisional=True)
        with self.assertRaises(ValueError):calculate([a,b])
        with self.assertRaises(ValueError):calculate([a],flags={m.financial_key(a):True})

    def test_previous_quarter_average(self):
        rows,status=calculate([financial("revenue",100,q=2),financial("total_assets",300,q=2),
                               financial("total_assets",100,q=1)],code="asset_turnover",key=Q2)
        self.assertEqual(Decimal(rows[0]["metric_value"]),Decimal("0.5"))
        self.assertEqual(json.loads(rows[0]["source_lineage"])[-1]["fiscal_quarter"],1)

    def test_missing_previous_calendar(self):
        rows,status=calculate([financial("revenue",100,q=2),financial("total_assets",300,q=2)],
                               code="asset_turnover",key=Q2,calendar={Q2:CAL[Q2]})
        self.assertEqual((rows,status),([],"missing_previous_quarter"))

    def test_restatement_and_cutoff_selection(self):
        version1=financial("current_assets",200,available_until="2020-07-15")
        version2=financial("current_assets",300,version_number="2",available_from="2020-07-16")
        rows,status=calculate([version1,version2,financial("current_liabilities",100)])
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["available_until"],date(2020,7,15))
        ready=m.readiness_row(Q1,REG[CIK],definition("current_ratio"),rows,status,CAL[Q1],set())
        self.assertEqual(ready["evaluation_date"],date(2020,6,29))
        self.assertEqual(ready["cutoff_version_number"],1)

    def test_missing_at_cutoff_later_available(self):
        rows,status=calculate([financial("current_assets",200,available_from="2020-07-15"),
                               financial("current_liabilities",100)])
        ready=m.readiness_row(Q1,REG[CIK],definition("current_ratio"),rows,status,CAL[Q1],set())
        self.assertTrue(ready["available"])
        self.assertFalse(ready["available_at_cutoff"])
        self.assertEqual(ready["cutoff_status"],"unavailable_at_cutoff")

    def test_missing_calendar_readiness_full_denominator(self):
        d=definition("current_ratio")
        idx,exact=m.build_financial_index([financial("current_assets",200),financial("current_liabilities",100)],CAL,"strict",{})
        rows,readiness=m.run_metrics(REG,CAL,{(CIK,2020,3)},[d],idx,exact,"strict",{})
        self.assertEqual(len(readiness),44)
        self.assertEqual(len(rows),1)
        self.assertEqual(sum(r["calendar_coverage_status"]=="partial_calendar_not_integrated" for r in readiness),1)
        company,metric,sector=m.summarize(readiness,REG,[d])
        self.assertEqual(metric[0]["expected_quarters"],44)
        self.assertEqual(metric[0]["complete_calendar_quarters"],2)
        self.assertEqual(metric[0]["available_at_cutoff_quarters"],1)

    def test_formula_tamper_detected(self):
        idx,exact=m.build_financial_index([financial("current_assets",200),financial("current_liabilities",100)],CAL,"strict",{})
        d=definition("current_ratio")
        rows,_=m.base.calculate_metric_versions(Q1,d,idx,CAL)
        rows[0]["metric_value"]="3"
        with self.assertRaises(ValueError):m.validate_and_annotate(rows[0],d,exact,CAL,"strict",{})

    def test_out_of_period_and_duplicate_inputs(self):
        a=financial("current_assets",200)
        with self.assertRaises(ValueError):m.build_financial_index([a,a],CAL,"strict",{})
        with self.assertRaises(ValueError):m.build_financial_index([dict(a,period_start="2020-01-02")],CAL,"strict",{})

    def test_legacy_metric_comparison(self):
        rows,_=calculate([financial("current_assets",200),financial("current_liabilities",100)])
        archived=dict(rows[0])
        archived.pop("contains_provisional_comparison_inputs")
        self.assertEqual(m.compare_pilot([archived],rows,True),1)
        archived["metric_value"]="5"
        with self.assertRaises(ValueError):m.compare_pilot([archived],rows,True)

    def test_out_of_pilot_debt_rejected(self):
        # An otherwise eligible concept can never activate a rule for another issuer.
        row=dict(cik=CIK,ticker="NEW",fiscal_year="2020",fiscal_quarter="1",recovery_rule_id="DR0001")
        with self.assertRaises(ValueError):m.validate_pilot_debt([row],set(),CAL)


if __name__=="__main__":unittest.main()
