import csv
import importlib.util
import json
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

try:
    from src.database import load_expanded_database as m
except ModuleNotFoundError as exc:
    if exc.name != "src":
        raise
    spec=importlib.util.spec_from_file_location("load_expanded_database", Path(__file__).resolve().parents[1]/"src"/"database"/"load_expanded_database.py")
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)


def write_rows(path, rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


CIK="0000000099"
CK=(CIK,2020,1)


class ExpandedDatabaseLoaderTests(unittest.TestCase):
    def test_database_guard(self):
        self.assertEqual(m.validate_database_name("finlens_expanded","finlens"),"finlens_expanded")
        for unsafe in ("finlens","postgres","template0","finlens_expanded;drop database x","finlens_expanded"):
            with self.assertRaises(ValueError):m.validate_database_name(unsafe,"finlens_expanded")

    def test_copy_preserves_null_and_empty(self):
        with m.csv_copy_buffer([(None,"","a,b","quote\"here",Decimal("123.00001"))]) as b:
            self.assertEqual(next(csv.reader(b)),[r"\N","","a,b",'quote"here',"123.00001"])

    def test_copy_preserves_newline_json(self):
        text='{"v":"line1\\nline2","number":9223372036854775807}'
        with m.csv_copy_buffer([(text, "one\ntwo")]) as b:
            self.assertEqual(next(csv.reader(b)),[text,"one\ntwo"])

    def test_copy_sentinel_rejected(self):
        with self.assertRaises(ValueError):m.csv_copy_buffer([(r"\N",)])

    def test_needed_source_keys_include_comparisons(self):
        a={k:"a" for k in m.SOURCE_KEYS}; b={k:"b" for k in m.SOURCE_KEYS}
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"versions.csv"
            write_rows(p,[{"source_lineage":json.dumps([a]),"comparison_lineage":json.dumps([b,a])}])
            self.assertEqual(m.collect_needed_keys([("strict",p)]),{m.fact_key(a),m.fact_key(b)})

    def test_grid_missing_calendar_not_fabricated(self):
        with patch.object(m,"insert_rows",create=True) as insert:
            n=m.insert_cohort_grid(None,{CIK:{}},{CIK:91},{CK:{"period_id":42}},{(CIK,2020,2)})
            self.assertEqual(n,44)
            rows=insert.call_args.args[-1]
            self.assertEqual(sum(r[-1]=="complete" for r in rows),1)
            self.assertEqual(sum(r[-1]=="partial_calendar_not_integrated" for r in rows),1)
            self.assertEqual(sum(r[-1]=="missing_complete_calendar" for r in rows),42)
            self.assertEqual([r[3] for r in rows if r[-1]!="complete"],[None]*43)

    def test_precise_decimal_and_empty_dates(self):
        self.assertEqual(m.decimal_value("1234567890.123456789"),Decimal("1234567890.123456789"))
        self.assertIsNone(m.parse_date(""))
        self.assertEqual(m.parse_date("2020-03-31"),date(2020,3,31))
        with self.assertRaises(ValueError):m.decimal_value("NaN")

    def test_source_date_and_mode_helpers(self):
        self.assertTrue(m.parse_bool("True"));self.assertFalse(m.parse_bool("False"))
        with self.assertRaises(ValueError):m.parse_bool("")
        self.assertEqual(m.period_key(dict(cik=CIK,fiscal_year="2020",fiscal_quarter="1")),CK)

    def test_financial_comparison_lineage_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"q.csv"
            source={"mapping_status":"strict_accepted"}
            comp={"mapping_status":"provisional_candidate"}
            row=dict(cik=CIK,fiscal_year="2020",fiscal_quarter="1",period_start="2020-01-01",period_end="2020-03-31",
                     concept_code="revenue",version_number="1",available_from="2020-04-30",available_until="",
                     source_lineage=json.dumps([source]),source_count="1",mapping_status="strict_accepted",
                     evidence_level="direct_mapping_policy",comparison_lineage=json.dumps([comp]),comparison_difference="1",
                     comparison_contains_provisional_inputs="True",provisional_source_count="0",
                     quality_status="flagged",calculation_method="direct",standardized_value="10",unit="USD",methodology_version="1.0")
            write_rows(p,[row])
            periods={CK:dict(period_id=10,period_start=date(2020,1,1),period_end=date(2020,3,31))}
            def insert(cur,table,cols,rows,suffix="",fetch=False):
                self.assertEqual(len(cols.split(",")),len(rows[0]))
                if table=="standardized.quarterly_financials":
                    self.assertTrue(rows[0][-1])
                    return [(99,10,11,"provisional",1,Decimal("10"))]
                return []
            with patch.object(m,"legacy_financial_format",return_value=False,create=True), \
                 patch.object(m,"resolve_financial_lineage",return_value=[(1,"direct",Decimal(1),"{}")],create=True) as resolve, \
                 patch.object(m,"insert_rows",side_effect=insert,create=True),patch.object(m,"Json",side_effect=lambda x:x,create=True):
                ix=m.load_financial_versions(None,periods,{"revenue":11},{},[("provisional",p)])
                self.assertTrue(ix[("provisional",*CK,"revenue",1)]["comparison_provisional"])
                self.assertEqual(resolve.call_args_list[1].args[0]["standardized_value"],"9")
                with self.assertRaises(ValueError):m.load_financial_versions(None,periods,{"revenue":11},{},[("strict",p)])

    def test_metric_full_readiness_keeps_missing_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            md=Path(tmp)
            common=dict(cik=CIK,fiscal_year="2020",fiscal_quarter="1",metric_code="current_ratio",period_start="2020-01-01",
                        period_end="2020-03-31",methodology_version="1.0",version_number="1",source_count="1",
                        available_from="2020-04-30",available_until="",metric_value="2",quality_status="clean",
                        quality_reasons="[]",contains_provisional_inputs="False",contains_provisional_comparison_inputs="False")
            source=dict(cik=CIK,fiscal_year=2020,fiscal_quarter=1,concept_code="current_assets",version_number="1",
                        value="2",available_from="2020-04-30",available_until="",input_name="current_assets")
            common["source_lineage"]=json.dumps([source])
            ready=dict(cik=CIK,fiscal_year="2020",fiscal_quarter="1",metric_code="current_ratio",status="available",
                       historical_versions="1",available="True",calendar_coverage_status="complete",evaluation_date="2020-06-29",
                       available_at_cutoff="True",cutoff_version_number="1",cutoff_status="available")
            missing=dict(ready,fiscal_quarter="2",status="missing_complete_calendar",historical_versions="0",available="False",
                         calendar_coverage_status="missing_complete_calendar",evaluation_date="",available_at_cutoff="False",
                         cutoff_version_number="",cutoff_status="missing_complete_calendar")
            for mode in m.MODES:
                write_rows(md/mode/"historical_financial_metrics.csv",[common])
                write_rows(md/mode/"metric_readiness.csv",[ready,missing])
            periods={CK:dict(period_id=10,period_start=date(2020,1,1),period_end=date(2020,3,31))}
            ix={(mode,*CK,"current_assets",1):dict(financial_id=i+1,row={"available_from":"2020-04-30","available_until":""},
                                                   value=Decimal("2"),provisional=False,comparison_provisional=False)
                for i,mode in enumerate(m.MODES)}
            captured={}
            def insert(cur,table,cols,rows,suffix="",fetch=False):
                self.assertEqual(len(cols.split(",")),len(rows[0]))
                captured[table]=rows
                if table=="analytics.financial_metric_versions":
                    return [(i+90,row[0],row[1],row[2],row[4],row[3]) for i,row in enumerate(rows)]
                return []
            with patch.object(m,"load_metric_definitions",return_value={"current_ratio":11}), \
                 patch.object(m,"insert_rows",side_effect=insert,create=True),patch.object(m,"Json",side_effect=lambda x:x,create=True):
                n=m.load_metrics(None,periods,ix,md,{CIK:{}},{CIK:91})
            self.assertEqual(n,4)
            self.assertEqual(len(captured["analytics.metric_readiness"]),2)
            self.assertEqual(len(captured["analytics.expanded_metric_readiness"]),4)
            self.assertEqual(sum(r[-2] is None for r in captured["analytics.expanded_metric_readiness"]),2)


if __name__=="__main__":unittest.main()
