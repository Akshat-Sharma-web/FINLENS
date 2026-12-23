"""Tests for deterministic, company-scoped expanded filing worklists."""
import unittest
from datetime import date

from src.preprocessing.build_expanded_verification_worklist import (
    remember_period, select_samples, qualifying_roles, scope_disposition, build_filing_queue,
)


def row(year, accession, *, month=12, filing_day=10, value="100", source_hash="a"):
    return dict(cik="0000000042",ticker="TEST",sector="Technology",concept_code="revenue",
                period_start=date(year,1,1),period_end=date(year,month,28),
                filing_date=date(year+1,2,filing_day),accession_number=accession,
                source_record_hash=source_hash*64,source_file_hash="f"*64,reported_value=value,
                priority=1,filing_index_url="https://www.sec.gov/fixture")


class TestExpandedVerificationWorklist(unittest.TestCase):
    def test_three_samples_distinct_filings_and_periods(self):
        periods={}
        for y in range(2015,2024):
            remember_period(periods,row(y,str(y)))
        selected,n=select_samples(periods)
        self.assertEqual(n,9)
        self.assertEqual([r["period_end"].year for r in selected],[2015,2019,2023])
        self.assertEqual(len({r["accession_number"] for r in selected}),3)

    def test_distinct_filings_despite_duplicate_accessions(self):
        periods={}
        for y,a in zip(range(2015,2020),["A","A","B","C","A"]):
            remember_period(periods,row(y,a))
        selected,n=select_samples(periods)
        self.assertEqual(n,3)
        self.assertEqual([r["accession_number"] for r in selected],["A","B","C"])

    def test_insufficient_distinct_filings_never_scheduled(self):
        periods={}
        for y,a in zip(range(2015,2020),["A","B","B","A","B"]):
            remember_period(periods,row(y,a))
        self.assertEqual(select_samples(periods),([],2))

    def test_prefer_earliest_disclosure_keep_conflict_flag(self):
        periods={}
        remember_period(periods,row(2015,"late",filing_day=20,value="100"))
        remember_period(periods,row(2015,"early",filing_day=10,value="99"))
        remember_period(periods,row(2015,"early2",filing_day=10,value="101",source_hash="b"))
        remember_period(periods,row(2016,"B"))
        remember_period(periods,row(2017,"C"))
        selected,_=select_samples(periods)
        self.assertEqual(selected[0]["accession_number"],"early")
        self.assertTrue(selected[0]["source_same_day_conflict"])

    def test_equal_decimals_are_not_conflicts(self):
        periods={}
        remember_period(periods,row(2015,"A",value="100"))
        remember_period(periods,row(2015,"A",value="100.0",source_hash="b"))
        remember_period(periods,row(2016,"B"))
        remember_period(periods,row(2017,"C"))
        selected,_=select_samples(periods)
        self.assertFalse(selected[0]["source_same_day_conflict"])

    def test_opening_and_ambiguous_roles_excluded(self):
        end=date(2020,3,31)
        available=date(2020,5,1)
        normal,ambiguous=qualifying_roles([
            (2020,1,"instant_balance",end,available),
            (2021,1,"instant_balance",end,available),
            (2020,1,"opening_balance",end,available),
            (2020,1,"standalone_quarter",end,available),
        ])
        self.assertEqual(normal,[("standalone_quarter",2020,1)])
        self.assertEqual(ambiguous,1)

    def test_policy_dispositions(self):
        self.assertEqual(scope_disposition("revenue","conditional"),"priority_conditional")
        self.assertEqual(scope_disposition("income_before_tax","conditional"),"nonpriority_concept_not_scheduled")
        self.assertEqual(scope_disposition("short_term_borrowings","component"),"supporting_or_other_policy_not_scheduled")

    def test_deduplicate_filings_by_cik_accession_not_ticker(self):
        first=row(2015,"A")
        second=dict(first,concept_code="cash_and_equivalents",priority=2)
        third=dict(first,cik="0000000043",ticker="OTHER")
        queue=build_filing_queue([first,second,third])
        self.assertEqual(len(queue),2)
        self.assertEqual(queue[0]["representative_observations"],2)
        self.assertEqual(sum(r["representative_observations"] for r in queue),3)


if __name__=="__main__":
    unittest.main()
