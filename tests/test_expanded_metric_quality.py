import json
import sys
import unittest
from datetime import date
from pathlib import Path

try:
    from src.preprocessing import audit_expanded_metric_quality as a
except ModuleNotFoundError as exc:
    if exc.name != "src":
        raise
    sys.path.insert(0,str(Path(__file__).resolve().parent/"review_source"))
    import audit_expanded_metric_quality as a

CIK="0000000099"
CK=(CIK,2020,1)
KEY=(*CK,"current_ratio")
REG={CIK:{"ticker":"NEW","sector":"Technology"}}
CAL=a.engine.prepare_calendar([
    dict(cik=CIK,fiscal_year="2020",fiscal_quarter="1",
         period_start="2020-01-01",period_end="2020-03-31",boundary_available_from="2020-04-30")
],REG)
DEF={"current_ratio":dict(category="liquidity",unit="ratio",enabled=True,
                         inputs=["current_assets","current_liabilities"])}
D={"metric_code":"current_ratio","category":"liquidity","unit":"ratio",
   "inputs":["current_assets","current_liabilities"],"formula":lambda v:None,"note":""}


def csvrow(row):
    return {k:"" if v is None else str(v) for k,v in row.items()}


def version(number=1,value="2",start="2020-04-30",stop="",provisional=False,comparison=False):
    lineage=[dict(input_name=name,cik=CIK,concept_code=name,fiscal_year=2020,fiscal_quarter=1,
                  period_end="2020-03-31",value="200",unit="USD",version_number="1",
                  available_from="2020-04-30",available_until="",
                  mapping_status="provisional_candidate" if provisional and i==0 else "strict_accepted")
             for i,name in enumerate(DEF["current_ratio"]["inputs"])]
    return dict(ticker="NEW",cik=CIK,fiscal_year="2020",fiscal_quarter="1",
                period_start="2020-01-01",period_end="2020-03-31",metric_code="current_ratio",
                metric_category="liquidity",metric_unit="ratio",metric_value=value,version_number=str(number),
                available_from=start,available_until=stop,quality_status="flagged" if provisional else "clean",
                quality_reasons=json.dumps(["provisional_financial_input"] if provisional else []),
                contains_provisional_inputs=str(provisional),contains_provisional_comparison_inputs=str(comparison),
                source_count="2",source_lineage=json.dumps(lineage))


def readiness_rows(versions,partial=None):
    partial=partial or set()
    result=[]
    for year in range(2015,2026):
        for quarter in (1,2,3,4):
            ck=(CIK,year,quarter)
            chosen=versions if ck==CK else []
            native=[dict(v,version_number=int(v["version_number"]),available_from=a.day(v["available_from"]),
                         available_until=a.day(v["available_until"]),
                         contains_provisional_inputs=a.boolean(v["contains_provisional_inputs"]),
                         contains_provisional_comparison_inputs=a.boolean(v["contains_provisional_comparison_inputs"]))
                    for v in chosen]
            cal=CAL.get(ck)
            status=("available" if any(not v["available_until"] for v in chosen) else "missing_input:current_assets") if cal else a.calendar_status(ck,CAL,partial)
            row=a.engine.readiness_row(ck,REG[CIK],D,native,status,cal,partial)
            result.append(csvrow(row))
    return result


class TestExpandedMetricQuality(unittest.TestCase):
    def validate(self,rows,mode="strict"):
        return a.validate_history(rows,REG,CAL,DEF,set(),mode)

    def test_full_cohort_keys(self):
        self.assertEqual(len(a.expected_keys(REG,DEF)),44)
        self.assertIn((CIK,2015,1,"current_ratio"),a.expected_keys(REG,DEF))

    def test_version_history_and_snapshots(self):
        v1=version(stop="2020-07-15")
        v2=version(2,"3","2020-07-16")
        groups=self.validate([v1,v2])
        latest=a.validate_snapshots(groups,[v1],[v2])
        self.assertEqual(latest[KEY],v2)
        self.assertEqual(a.as_of(groups[KEY],date(2020,6,29)),v1)

    def test_snapshot_tampering_rejected(self):
        v=version()
        groups=self.validate([v])
        with self.assertRaises(ValueError):a.validate_snapshots(groups,[v],[dict(v,metric_value="3")])

    def test_invalid_overlap_rejected(self):
        with self.assertRaises(ValueError):
            self.validate([version(),version(2,"3","2020-07-16")])

    def test_provisional_mode_isolation(self):
        with self.assertRaises(ValueError):self.validate([version(provisional=True)])
        self.assertTrue(self.validate([version(provisional=True)],"provisional"))
        with self.assertRaises(ValueError):self.validate([version(comparison=True)])

    def test_source_after_metric_rejected(self):
        v=version()
        lineage=json.loads(v["source_lineage"])
        lineage[0]["available_from"]="2020-05-01"
        v["source_lineage"]=json.dumps(lineage)
        with self.assertRaises(ValueError):self.validate([v])

    def test_missing_calendar_denominator_and_cutoff(self):
        v=version()
        groups=self.validate([v])
        latest=a.validate_snapshots(groups,[v],[v])
        partial={(CIK,2020,2)}
        table=readiness_rows([v],partial)
        lookup,cutoff=a.validate_readiness(table,REG,CAL,partial,DEF,groups,latest)
        self.assertEqual(len(lookup),44)
        self.assertEqual(len(cutoff),1)
        metric,overall,_,_,_=a.coverage_reports("strict",REG,DEF,lookup,latest,cutoff)
        self.assertEqual(metric[0]["expected"],44)
        self.assertEqual(metric[0]["complete_calendar"],1)
        self.assertEqual(metric[0]["partial_calendar"],1)
        self.assertEqual(metric[0]["missing_calendar"],42)
        self.assertEqual(metric[0]["cutoff_complete_calendar_pct"],100.0)

    def test_fake_cutoff_version_rejected(self):
        v=version()
        table=readiness_rows([v])
        next(r for r in table if a.metric_key(r)==KEY)["cutoff_version_number"]="99"
        with self.assertRaises(ValueError):a.validate_readiness(table,REG,CAL,set(),DEF,self.validate([v]),{KEY:v})

    def test_missing_calendar_key_rejected(self):
        v=version()
        table=readiness_rows([v])[:-1]
        with self.assertRaises(ValueError):a.validate_readiness(table,REG,CAL,set(),DEF,self.validate([v]),{KEY:v})

    def test_mode_comparison_no_rounding_or_missing_zero(self):
        self.assertEqual(a.transition(None,None),"both_unavailable")
        self.assertEqual(a.transition(version(),None),"strict_only")
        self.assertEqual(a.transition(None,version()),"provisional_only")
        self.assertEqual(a.transition(version(value="2.0"),version(value="2.00")),"both_equal")
        self.assertEqual(a.transition(version(value="2"),version(value="2.00000000001")),"both_different")

    def test_rule_prior_selected_at_current_cutoff(self):
        pck=(CIK,2019,1)
        prior_cal=dict(CAL[CK],period_start=date(2019,1,1),period_end=date(2019,3,31),
                       boundary_available_from=date(2019,4,30))
        calendar={**CAL,pck:prior_cal}
        prior=[version(value="2",start="2019-04-30",stop="2020-05-30"),
               version(2,value="3",start="2020-05-31")]
        rule=next(r for r in a.RULES if r[0]=="VR011")
        status,_,_=a.screen_inputs(CK,rule,calendar,set(),{KEY:[version()],(*pck,"current_ratio"):prior})
        self.assertEqual(status,"assessable")
        prior[-1]["metric_value"]="0"
        self.assertEqual(a.screen_inputs(CK,rule,calendar,set(),{KEY:[version()],(*pck,"current_ratio"):prior})[0],"nonpositive_prior_baseline")

    def test_rule_missing_prior_retained(self):
        rule=next(r for r in a.RULES if r[0]=="VR011")
        self.assertEqual(a.screen_inputs(CK,rule,CAL,set(),{KEY:[version()]})[0],"missing_prior_metric")
        self.assertEqual(a.screen_inputs((CIK,2021,1),rule,CAL,set(),{})[0],"missing_complete_calendar")

    def test_rule_grid_full_expected(self):
        report,quarter=a.screen_coverage("strict",REG,CAL,set(),{KEY:[version()]})
        self.assertEqual(len(quarter),44)
        self.assertEqual(sum(r["combinations"] for r in report),44*13)
        self.assertEqual(sum(r["assessable_rules"] for r in quarter),1)

    def test_coverage_csv_reconciliation(self):
        key=lambda r:r["metric_code"]
        a.reconcile_coverage_file([dict(metric_code="x",coverage_pct="2.50")],[dict(metric_code="x",coverage_pct=2.5)],key)
        with self.assertRaises(ValueError):
            a.reconcile_coverage_file([dict(metric_code="x",coverage_pct="2.51")],[dict(metric_code="x",coverage_pct=2.5)],key)


if __name__=="__main__":unittest.main()
