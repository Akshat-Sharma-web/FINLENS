import unittest
from datetime import date
from decimal import Decimal

try:
    from src.preprocessing import align_expanded_financial_periods as a
except ModuleNotFoundError as exc:
    if exc.name!="src":
        raise
    import align_expanded_financial_periods as a

CIK="0000000099"
PILOT="0000320193"


def calendar(cik=CIK,year=2020,quarter=1,start="2020-01-01",end="2020-03-31",
             fs="2020-01-01",fe="2020-12-31",available="2020-04-30",annual="2021-02-28"):
    return dict(cik=cik,fiscal_year=str(year),fiscal_quarter=str(quarter),period_start=start,period_end=end,
                fiscal_year_start=fs,fiscal_year_end=fe,boundary_available_from=available,
                annual_calendar_available_from=annual,calendar_status="provisional",
                calendar_method="expanded_evidence_calendar")


def source(**kw):
    r=dict(cik=CIK,ticker="NEW",concept_code="total_assets",taxonomy="us-gaap",xbrl_tag="Assets",
           unit="USD",period_start="",period_end="2020-03-31",version_number="1",available_from="2020-04-20",
           available_until="",filing_date="2020-04-20",accession_number="0000000099-20-000001",
           source_record_hash="a"*64,source_file_hash="b"*64,standardized_value="100",reported_value="100",
           mapping_status="strict_accepted",evidence_level="direct_mapping_policy",evidence_id="",
           recovery_rule_id="",individually_verified="False",selection_status="selected",policy_code="direct")
    r.update(kw)
    return r


class TestExpandedFinancialAlignment(unittest.TestCase):
    def match(self,row,cal=None,partial=None,mode="strict",pilots=None,rules=None,trace=None):
        idx,_=a.build_index(cal or [calendar()])
        return a.align_source(row,idx,partial or {},mode,pilots or set(),rules or {},trace or {})

    def test_instant_cutoff_later_than_source(self):
        matched,status=self.match(source())
        self.assertEqual(status,"matched")
        self.assertEqual(matched[0]["alignment_available_from"],date(2020,4,30))
        self.assertEqual(matched[0]["alignment_type"],"instant_balance")
        self.assertTrue(matched[0]["usable_availability_interval"])

    def test_expired_preserved(self):
        matched,_=self.match(source(available_until="2020-04-29"))
        self.assertFalse(matched[0]["usable_availability_interval"])
        matched,_=self.match(source(available_until="2020-04-30"))
        self.assertTrue(matched[0]["usable_availability_interval"])

    def test_standalone_and_ytd_exact_dates(self):
        q2=calendar(quarter=2,start="2020-04-01",end="2020-06-30",available="2020-07-30")
        common=dict(concept_code="revenue",xbrl_tag="Revenues",period_end="2020-06-30",filing_date="2020-07-20",available_from="2020-07-20")
        m,_=self.match(source(**common,period_start="2020-01-01"),[q2])
        self.assertEqual(m[0]["alignment_type"],"six_month_ytd")
        m,_=self.match(source(**common,period_start="2020-04-01"),[q2])
        self.assertEqual(m[0]["alignment_type"],"standalone_quarter")
        m,s=self.match(source(**common,period_start="2020-04-02"),[q2])
        self.assertEqual((m,s),([],"no_exact_calendar_match"))

    def test_partial_candidate_not_used(self):
        row=source(period_end="2020-09-30",filing_date="2020-11-01",available_from="2020-11-01")
        key=(CIK,None,date(2020,9,30))
        self.assertEqual(self.match(row,partial={key:[(2020,3,"instant_balance",date(2020,9,30),date(2020,11,1))]}),
                         ([],"partial_calendar_not_integrated"))

    def test_unresolved_preserved(self):
        r=source(selection_status="ambiguous",mapping_status="unresolved",standardized_value="",filing_date="")
        self.assertEqual(self.match(r),([],"unresolved_selection"))

    def test_strict_provisional_separation(self):
        row=source(mapping_status="provisional_candidate",evidence_level="representative_sample",
                   recovery_rule_id="ER00001",policy_code="conditional")
        with self.assertRaises(ValueError):
            self.match(row,mode="strict")

    def test_recovered_role_trace_and_opening_reuse(self):
        q4=calendar(year=2019,quarter=4,start="2019-10-01",end="2019-12-31",fs="2019-01-01",
                    fe="2019-12-31",available="2020-02-20",annual="2020-02-20")
        row=source(period_end="2019-12-31",filing_date="2020-02-20",available_from="2020-02-20",
                   mapping_status="provisional_candidate",evidence_level="representative_sample",
                   recovery_rule_id="ER00001",policy_code="conditional")
        rule={k:row[k] for k in ("cik","ticker","concept_code","taxonomy","xbrl_tag","policy_code")}
        rule.update(valid_period_end_from="2015-12-31",valid_period_end_to="2025-12-31",alignment_type="instant_balance")
        detail=dict(row,rule_id="ER00001",alignment_type="instant_balance",fiscal_year="2019",fiscal_quarter="4",
                    standardized_candidate_value="100")
        tr={a.trace_key(detail,"rule_id"):detail}
        m,s=self.match(row,[q4,calendar()],mode="provisional",rules={"ER00001":rule},trace=tr)
        self.assertEqual(s,"matched")
        self.assertEqual({r["alignment_type"] for r in m},{"instant_balance","opening_balance"})
        self.assertEqual({r["recovery_scope_use"] for r in m},{"exact_recovery_role","opening_balance_reuse"})
        detail["fiscal_year"]="2020"
        with self.assertRaises(ValueError):
            self.match(row,[q4,calendar()],mode="provisional",rules={"ER00001":rule},trace=tr)

    def test_invalid_availability_rejected(self):
        with self.assertRaises(ValueError):
            self.match(source(filing_date="2020-05-01"))
        with self.assertRaises(ValueError):
            self.match(source(available_until="2020-04-01"))

    def test_ambiguous_calendars_quarantined(self):
        idx,_=a.build_index([calendar()])
        key=(CIK,None,date(2020,3,31))
        idx[key].append(dict(idx[key][0],fiscal_year=2021))
        self.assertEqual(a.align_source(source(),idx,{},"strict",set(),{},{}),([],"ambiguous_calendar_match"))

    def test_duplicate_source_version_rejected(self):
        idx,_=a.build_index([calendar()])
        row=source()
        with self.assertRaises(ValueError):
            a.report_mode([row,row],idx,{},"strict",set(),{},{})

    def test_pilot_comparison_numeric_format(self):
        row=source(cik=PILOT)
        m,_=self.match(row,[calendar(cik=PILOT)],pilots={PILOT})
        old=[{k: str(v) if v is not None else "" for k,v in m[0].items() if k not in {"calendar_method","recovery_scope_role","recovery_scope_use"}}]
        old[0]["version_number"]="1.0"
        self.assertEqual(a.compare_pilot(old,m,True),1)
        old[0]["standardized_value"]="101"
        with self.assertRaises(ValueError):
            a.compare_pilot(old,m,True)

    def test_counts_and_expired_rows(self):
        idx,_=a.build_index([calendar()])
        rows=[source(available_until="2020-04-29"),
              source(version_number="2",available_from="2020-04-30",filing_date="2020-04-30"),
              source(concept_code="revenue",period_start="2020-01-01",selection_status="ambiguous",
                     mapping_status="unresolved",standardized_value="",filing_date="")]
        aligned,unmatched,c,_,_=a.report_mode(rows,idx,{},"strict",set(),{}, {})
        self.assertEqual((len(aligned),len(unmatched)),(2,1))
        self.assertEqual(c["expired_before_alignment"],1)
        self.assertEqual(c["usable_rows"],1)


if __name__=="__main__":
    unittest.main()
