import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

try:
    from src.preprocessing import build_expanded_recovery_rules as v
except ModuleNotFoundError as exc:
    if exc.name != "src":
        raise
    import build_expanded_recovery_rules as v


ROLE = "http://issuer.test/role/ConsolidatedStatementsOfOperations"
ROOT = "us-gaap_IncomeStatementAbstract"
REVENUE = "us-gaap_Revenues"
COST = "us-gaap_CostOfRevenue"
GROSS = "us-gaap_GrossProfit"


def row(concept="revenue", tag="Revenues", parent=ROOT, role=ROLE, preferred=""):
    return dict(concept_code=concept,xbrl_tag=tag,match_status="exact_match",
                scope_status="primary_statement_candidate",source_same_day_conflict="False",
                primary_statement_evidence=json.dumps([dict(role=role,parent=parent,
                                                            preferred_label=preferred,order="1")]))


def evidence_for(r, text):
    e = v.PackageEvidence()
    arc = json.loads(r["primary_statement_evidence"])[0]
    f = "us-gaap_"+r["xbrl_tag"]
    e.presentation[arc["role"]].add((arc["parent"],f,arc["preferred_label"],arc["order"]))
    e.presentation[arc["role"]].add((arc["parent"],GROSS,"","2"))
    e.labels[(f,arc["preferred_label"] or v.LABEL)].add(text)
    e.names[f].add(v.label_normalize(text))
    return e


class TestExpandedRecoveryRules(unittest.TestCase):
    def test_actual_label_required(self):
        r=row()
        e=evidence_for(r,"Net sales")
        e.labels.clear()
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"withheld")

    def test_revenue_total_candidate(self):
        r=row()
        e=evidence_for(r,"Net sales")
        result=v.sample_assessment(r,e)
        self.assertEqual(result["semantic_status"],"sample_scope_candidate")
        self.assertEqual(result["actual_statement_label"],"Net sales")

    def test_revenue_competing_finance_income(self):
        r=row()
        e=evidence_for(r,"Net sales")
        e.presentation[ROLE].add((ROOT,"issuer_FinanceAndInterestIncome","","3"))
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"withheld")

    def test_calculated_revenue_components(self):
        r=row()
        e=evidence_for(r,"Total revenue")
        p="issuer_ProductRevenue"
        s="issuer_ServiceRevenue"
        e.presentation[ROLE].update({(ROOT,p,"","3"),(ROOT,s,"","4"),(ROOT,COST,"","5")})
        e.calculation[(ROLE,REVENUE)]={p:{Decimal(1)},s:{Decimal(1)}}
        e.calculation[(ROLE,GROSS)]={REVENUE:{Decimal(1)},COST:{Decimal(-1)}}
        result=v.sample_assessment(r,e)
        self.assertEqual(result["semantic_status"],"sample_scope_candidate")
        self.assertTrue(result["gross_profit_calculation"])
        e.calculation[(ROLE,REVENUE)][s]={Decimal(-1)}
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"withheld")

    def test_cost_component_not_total(self):
        r=row("cost_of_revenue","CostOfRevenue")
        e=evidence_for(r,"Cost of sales")
        e.presentation[ROLE].add((ROOT,"issuer_CostOfServices","","4"))
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"withheld")

    def test_interest_net_and_competing_expense(self):
        r=row("interest_expense","InterestExpense")
        self.assertEqual(v.sample_assessment(r,evidence_for(r,"Interest expense, net"))["semantic_status"],"withheld")
        e=evidence_for(r,"Interest expense")
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"sample_scope_candidate")
        e.presentation[ROLE].add((ROOT,"issuer_InterestExpenseOnDebt","","3"))
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"withheld")

    def test_cash_combined_label_and_debt_lease(self):
        r=row("cash_and_equivalents","CashAndCashEquivalentsAtCarryingValue","us-gaap_AssetsCurrentAbstract")
        self.assertEqual(v.sample_assessment(r,evidence_for(r,"Cash and cash equivalents"))["semantic_status"],"sample_scope_candidate")
        self.assertEqual(v.sample_assessment(r,evidence_for(r,"Cash and cash equivalents and restricted cash"))["semantic_status"],"withheld")
        r=row("long_term_debt","LongTermDebtNoncurrent","us-gaap_LiabilitiesNoncurrentAbstract")
        self.assertEqual(v.sample_assessment(r,evidence_for(r,"Long-term debt, less current portion"))["semantic_status"],"sample_scope_candidate")
        self.assertEqual(v.sample_assessment(r,evidence_for(r,"Long-term debt and finance leases"))["semantic_status"],"withheld")

    def test_short_term_debt_requires_total_scope(self):
        r=row("short_term_debt","DebtCurrent","us-gaap_LiabilitiesCurrentAbstract")
        self.assertEqual(v.sample_assessment(r,evidence_for(r,"Short-term borrowings"))["semantic_status"],"withheld")
        e=evidence_for(r,"Total current debt")
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"sample_scope_candidate")
        e.presentation[ROLE].add(("us-gaap_LiabilitiesCurrentAbstract","us-gaap_LongTermDebtCurrent","","3"))
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"withheld")

    def test_scope_gate_and_preferred_label(self):
        r=row(preferred=v.TOTAL_LABEL)
        e=evidence_for(r,"Total revenues")
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"sample_scope_candidate")
        r["match_status"]="ambiguous_match"
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"withheld")
        r["match_status"]="exact_match"
        r["source_same_day_conflict"]="True"
        self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"withheld")

    def test_xml_linkbase_and_cache_checksum(self):
        xml = f'''<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
            xmlns:xlink="http://www.w3.org/1999/xlink">
          <link:labelLink>
            <link:loc xlink:label="r" xlink:href="gaap.xsd#{REVENUE}"/>
            <link:label xlink:label="l" xlink:role="{v.TOTAL_LABEL}" xml:lang="en-US">Total revenues</link:label>
            <link:labelArc xlink:from="r" xlink:to="l"/>
          </link:labelLink>
          <link:presentationLink xlink:role="{ROLE}">
            <link:loc xlink:label="a" xlink:href="gaap.xsd#{ROOT}"/>
            <link:loc xlink:label="r" xlink:href="gaap.xsd#{REVENUE}"/>
            <link:loc xlink:label="g" xlink:href="gaap.xsd#{GROSS}"/>
            <link:presentationArc xlink:from="a" xlink:to="r" order="1" preferredLabel="{v.TOTAL_LABEL}"/>
            <link:presentationArc xlink:from="a" xlink:to="g" order="2"/>
          </link:presentationLink>
          <link:calculationLink xlink:role="{ROLE}">
            <link:loc xlink:label="g" xlink:href="gaap.xsd#{GROSS}"/>
            <link:loc xlink:label="r" xlink:href="gaap.xsd#{REVENUE}"/>
            <link:loc xlink:label="c" xlink:href="gaap.xsd#{COST}"/>
            <link:calculationArc xlink:from="g" xlink:to="r" xlink:arcrole="http://www.xbrl.org/2003/arcrole/summation-item" weight="1"/>
            <link:calculationArc xlink:from="g" xlink:to="c" xlink:arcrole="http://www.xbrl.org/2003/arcrole/summation-item" weight="-1"/>
          </link:calculationLink>
        </link:linkbase>'''.encode()
        import hashlib
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"test.zip"
            with ZipFile(path,"w") as archive:
                archive.writestr("embedded.xsd",xml)
            r=row(preferred=v.TOTAL_LABEL)
            r["presentation_package_sha256"]=v.digest(path)
            r["presentation_documents"]=json.dumps([dict(filename="embedded.xsd",sha256=hashlib.sha256(xml).hexdigest())])
            e=v.read_package(path,[r],ET.fromstring)
            self.assertTrue(e.gross_profit_pair(ROLE,REVENUE,"revenue"))
            self.assertEqual(v.sample_assessment(r,e)["semantic_status"],"sample_scope_candidate")
            r["presentation_package_sha256"]="bad"
            with self.assertRaises(ValueError):
                v.read_package(path,[r],ET.fromstring)

    def test_three_samples_and_rule_isolation(self):
        group=dict(scope_group_id="XG00001",cik="0000000099",ticker="NEW",sector="Retail",
                   concept_code="revenue",taxonomy="us-gaap",xbrl_tag="Revenues",policy_code="conditional",
                   alignment_type="annual_total",priority="1",status="scheduled")
        samples=[dict(review_id=f"XR{i}",period_end=f"202{i}-12-31",source_record_hash=str(i),
                      match_status="exact_match",scope_status="primary_statement_candidate") for i in range(1,4)]
        results={r["review_id"]:dict(semantic_status="sample_scope_candidate",semantic_reason="test") for r in samples}
        decisions={"XG00001":{"evidence_status":"all_exact_primary_candidates"}}
        out=v.build_rules([group],{"XG00001":samples},decisions,results,"hash")[0]
        self.assertEqual(out["recovery_status"],"provisional")
        self.assertEqual(out["individually_verified"],"false")
        self.assertEqual(out["valid_period_end_from"],"2021-12-31")
        results["XR2"]=dict(semantic_status="withheld",semantic_reason="test failure")
        self.assertEqual(v.build_rules([group],{"XG00001":samples},decisions,results,"hash")[0]["recovery_status"],"withheld")


if __name__ == "__main__":
    unittest.main()
