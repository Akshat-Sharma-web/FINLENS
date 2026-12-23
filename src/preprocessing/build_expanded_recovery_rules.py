"""Offline semantic assessment and role-restricted provisional recovery rules.

Inputs are the completed expanded verification worklist and its checksum-bound
reports. All XML is read from existing SEC ZIPs; this module has no network
client. Rules are research-sample evidence, not individual scope approvals.
"""
import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
LINK = "{http://www.xbrl.org/2003/linkbase}"
XLINK = "{http://www.w3.org/1999/xlink}"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
LABEL = "http://www.xbrl.org/2003/role/label"
TOTAL_LABEL = "http://www.xbrl.org/2003/role/totalLabel"
METHOD = "expanded_semantic_recovery_v1"
PILOT = {"0000320193", "0000789019", "0000104169", "0000027419", "0000018230", "0000315189"}
KEY = ("cik", "ticker", "sector", "concept_code", "taxonomy", "xbrl_tag", "policy_code", "alignment_type", "priority")
TAGS = {
    "revenue": {"Revenues", "SalesRevenueNet", "RevenueFromContractWithCustomerExcludingAssessedTax"},
    "cost_of_revenue": {"CostOfRevenue", "CostOfGoodsAndServicesSold"},
    "interest_expense": {"InterestExpense"},
    "accounts_payable": {"AccountsPayableCurrent"},
    "accounts_receivable": {"AccountsReceivableNetCurrent"},
    "cash_and_equivalents": {"CashAndCashEquivalentsAtCarryingValue"},
    "long_term_debt": {"LongTermDebtNoncurrent"},
    "short_term_debt": {"DebtCurrent"},
    "short_term_investments": {"ShortTermInvestments", "MarketableSecuritiesCurrent"},
}
ASSET_PARENTS = {"AssetsCurrentAbstract", "AssetsAbstract", "StatementLineItems", "StatementOfFinancialPositionAbstract"}
LIABILITY_PARENTS = {"LiabilitiesCurrentAbstract", "LiabilitiesAbstract", "LiabilitiesAndStockholdersEquityAbstract",
                     "StatementLineItems", "StatementOfFinancialPositionAbstract"}
DEBT_PARENTS = (LIABILITY_PARENTS - {"LiabilitiesCurrentAbstract"}) | {"LiabilitiesNoncurrentAbstract"}
INCOME_ROOTS = {"IncomeStatementAbstract", "StatementLineItems", "StatementOfIncomeAndComprehensiveIncomeAbstract",
                "StatementOfIncomeAbstract", "StatementOfOperationsAbstract"}
REVENUE_ROOTS = INCOME_ROOTS | {"RevenuesAbstract", "SalesRevenueNetAbstract", "RevenueFromContractWithCustomerAbstract"}
COST_ROOTS = INCOME_ROOTS | {"CostOfRevenueAbstract", "CostOfGoodsAndServicesSoldAbstract", "CostsAndExpensesAbstract",
                            "OperatingCostsAndExpensesAbstract", "OperatingExpensesAbstract"}
INTEREST_ROOTS = INCOME_ROOTS | {"NonoperatingIncomeExpenseAbstract", "CostsAndExpensesAbstract",
                                "OperatingExpensesAbstract", "OperatingCostsAndExpensesAbstract"}


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def json_read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def csv_read(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def csv_write(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def normalize(value):
    value = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", value)
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def label_normalize(value):
    value = normalize(value)
    # Remove harmless reporting or display qualifiers, not scope qualifiers.
    value = re.sub(r"\b(?:in thousands|in millions|in billions|usd|unaudited)\b", "", value)
    return " ".join(value.split())


def local(fragment):
    return fragment.split("_", 1)[-1]


def usgaap_local(fragment):
    return fragment[len("us-gaap_"):] if fragment.startswith("us-gaap_") else ""


def locators(link):
    result = defaultdict(set)
    for loc in link.findall(LINK+"loc"):
        href = loc.get(XLINK+"href", "")
        if "#" in href and loc.get(XLINK+"label"):
            result[loc.get(XLINK+"label")].add(href.rsplit("#", 1)[1])
    return result


class PackageEvidence:
    def __init__(self):
        self.labels = defaultdict(set)
        self.names = defaultdict(set)
        self.presentation = defaultdict(set)
        self.calculation = defaultdict(lambda: defaultdict(set))

    def ingest(self, root):
        for link in root.iter(LINK+"labelLink"):
            locs = locators(link)
            resources = defaultdict(list)
            for item in link.findall(LINK+"label"):
                lang = item.get(XML_LANG, "").lower()
                if lang and not lang.startswith("en"):
                    continue
                text = " ".join("".join(item.itertext()).split())
                if text:
                    resources[item.get(XLINK+"label")].append((item.get(XLINK+"role", LABEL), text))
            for arc in link.findall(LINK+"labelArc"):
                if arc.get("use") == "prohibited":
                    continue
                for frag in locs.get(arc.get(XLINK+"from"), ()):
                    for role, text in resources.get(arc.get(XLINK+"to"), ()):
                        self.labels[(frag, role)].add(text)
                        self.names[frag].add(label_normalize(text))
        for link in root.iter(LINK+"presentationLink"):
            locs = locators(link)
            role = link.get(XLINK+"role", "")
            for arc in link.findall(LINK+"presentationArc"):
                if arc.get("use") == "prohibited":
                    continue
                for parent in locs.get(arc.get(XLINK+"from"), ()):
                    for child in locs.get(arc.get(XLINK+"to"), ()):
                        self.presentation[role].add((parent, child, arc.get("preferredLabel", ""), arc.get("order", "")))
        for link in root.iter(LINK+"calculationLink"):
            locs = locators(link)
            role = link.get(XLINK+"role", "")
            for arc in link.findall(LINK+"calculationArc"):
                if arc.get("use") == "prohibited" or arc.get(XLINK+"arcrole", "").rsplit("/",1)[-1] != "summation-item":
                    continue
                try:
                    weight = Decimal(arc.get("weight", ""))
                    if not weight.is_finite():
                        continue
                except Exception:
                    continue
                for parent in locs.get(arc.get(XLINK+"from"), ()):
                    for child in locs.get(arc.get(XLINK+"to"), ()):
                        self.calculation[(role, parent)][child].add(weight)

    def display_labels(self, fragment, preferred):
        return sorted(self.labels.get((fragment, preferred or LABEL), ()))

    def all_names(self, fragment):
        # Include the raw tag and actual labels for competing line detection.
        return {normalize(local(fragment))} | self.names.get(fragment, set())

    def nodes(self, role):
        return {f for p, c, _, _ in self.presentation[role] for f in (p,c)}

    def positive_components(self, role, fragment):
        seen = set()
        stack = [fragment]
        while stack:
            parent = stack.pop()
            for child, weights in self.calculation.get((role,parent), {}).items():
                if weights == {Decimal(1)} and child not in seen and child != fragment:
                    seen.add(child)
                    stack.append(child)
        return seen

    def gross_profit_pair(self, role, fragment, concept):
        arcs = self.calculation.get((role, "us-gaap_GrossProfit"), {})
        if len(arcs) != 2:
            return False
        other = next((k for k in arcs if k != fragment), "")
        if concept == "revenue":
            return arcs.get(fragment) == {Decimal(1)} and arcs.get(other) == {Decimal(-1)} and usgaap_local(other) in TAGS["cost_of_revenue"]
        return arcs.get(fragment) == {Decimal(-1)} and arcs.get(other) == {Decimal(1)} and usgaap_local(other) in TAGS["revenue"]


def read_package(path, rows, parse):
    expected = {r["presentation_package_sha256"] for r in rows}
    if len(expected) != 1 or digest(path) != next(iter(expected)):
        raise ValueError("Cached package hash mismatch.")
    documents = {}
    for r in rows:
        for doc in json.loads(r["presentation_documents"]):
            name = doc["filename"]
            if name in documents and documents[name] != doc["sha256"]:
                raise ValueError("Inconsistent presentation document hashes.")
            documents[name] = doc["sha256"]
    if not documents:
        raise ValueError("No checksum-bound presentation documents.")
    result = PackageEvidence()
    with ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or not set(documents).issubset(names):
            raise ValueError("Archive inventory does not reconcile.")
        for info in archive.infolist():
            if not info.filename.lower().endswith((".xml", ".xsd")):
                continue
            if info.file_size > 128 * 1024 * 1024:
                raise ValueError("Oversized cached XML document.")
            content = archive.read(info)
            if info.filename in documents and hashlib.sha256(content).hexdigest() != documents[info.filename]:
                raise ValueError("Cached presentation document checksum mismatch.")
            if any(marker in content for marker in (b"labelLink", b"presentationLink", b"calculationLink")):
                result.ingest(parse(content))
    return result


def accounting_label(concept, label):
    name = label_normalize(label)
    # Restrictive whole-label patterns deliberately exclude unqualified
    # components, combined lines, net interest, and leases.
    patterns = {
        "accounts_payable": r"(?:total )?(?:accounts payable|trade accounts payable|trade payables)(?: current)?",
        "accounts_receivable": r"(?:total )?(?:accounts receivable|trade accounts receivable|trade receivables|receivables|trade and accounts receivable)(?: net| net of allowance| net current| current net| current)?",
        "cash_and_equivalents": r"(?:total )?cash(?: and| cash and)? cash equivalents(?: at carrying value)?",
        "short_term_investments": r"(?:total )?(?:short term investments|current investments|marketable securities current|current marketable securities|short term marketable securities|marketable securities|short term investment securities)",
        "long_term_debt": r"(?:total )?(?:long term debt|long term borrowings|noncurrent debt|noncurrent borrowings)(?: noncurrent| less current portion| excluding current portion| net of current portion| less current maturities| net of current maturities)?",
        "short_term_debt": r"(?:total )?(?:current debt|debt current|short term debt|current borrowings|short term borrowings)(?: including current maturities| including current portion of long term debt)?",
        "interest_expense": r"(?:total |gross )?interest expense(?: on debt| on borrowings)?",
        "revenue": r"(?:total )?(?:net revenue[s]?|revenue[s]?|net sales|sales|sales revenue[s]?|net sales revenue[s]?|operating revenue[s]?)(?: net)?",
        "cost_of_revenue": r"(?:total )?(?:cost(?:s)? of (?:net )?(?:revenue[s]?|sales|goods sold|goods and services sold|services and goods sold|goods and services)|cost(?:s)? of goods sold and services rendered)",
    }
    return bool(re.fullmatch(patterns[concept], name))


def revenue_like(name):
    if re.search(r"\b(cost|costs|expense|expenses|tax|taxes|deferred|unearned|receivable|receivables|discount|discounts|returns|allowance|allowances|growth|margin|per share|sales and marketing|selling|recognition|recognized|contract liability)\b", name):
        return False
    return bool(re.search(r"\b(revenues?|sales|turnover|royalties|fees|commissions|premiums|rental income|lease income|finance income|financing income|interest income|service income|subscription income|licensing income|other income)\b", name))


def cost_like(name):
    if re.search(r"\b(deferred|tax|taxes|research|marketing|selling|administrative|interest|financing|restructuring|acquisition|impairment|per share|margin|capitalized)\b", name):
        return False
    return bool(re.search(r"\b(costs? of (?:net )?(?:revenues?|sales|goods|services|products|materials)|direct costs?|merchandise costs?|production costs?)\b", name))


def interest_like(name):
    if re.search(r"\b(income|receivable|payable|capitalized|tax|net interest income)\b", name):
        return False
    return bool(re.search(r"\b(interest expenses?|interest costs?|interest charges?)\b", name))


def current_debt_like(name):
    if re.search(r"\b(noncurrent|non current|long term debt less|long term debt net of|long term debt excluding)\b",name):
        return False
    return bool(re.search(r"\b(current maturities|current portion|current debt|debt current|short term (?:debt|borrowings)|commercial paper|current borrowings|notes payable|credit facilities|lines of credit)\b",name))


def competitors(evidence, role, fragment, predicate):
    components = evidence.positive_components(role, fragment)
    candidates = []
    for node in sorted(evidence.nodes(role) - {fragment} - components):
        if node.lower().endswith(("abstract", "axis", "member", "domain", "table", "lineitems")):
            continue
        names = evidence.all_names(node)
        if any(predicate(name) for name in names):
            # Explicitly nonoperating income is not ordinary revenue.
            # Do not exclude potentially operating finance/interest revenue
            # merely on the basis of a generic income-statement parent.
            parents = {usgaap_local(p) for p,c,_,_ in evidence.presentation[role] if c == node}
            if predicate is revenue_like and parents == {"NonoperatingIncomeExpenseAbstract"}:
                continue
            candidates.append(node)
    return candidates


def sample_assessment(row, evidence):
    concept, tag = row["concept_code"], row["xbrl_tag"]
    def result(status, reason, **extra):
        return dict(semantic_status=status, semantic_reason=reason, actual_statement_label="",
                    parent_fragment="", statement_role="", gross_profit_calculation=False,
                    competing_fragments="[]") | extra
    if (row["match_status"] != "exact_match" or row["scope_status"] != "primary_statement_candidate"
            or row["source_same_day_conflict"].lower() != "false"):
        return result("withheld", "Technical or primary-statement gate not satisfied.")
    if concept not in TAGS or tag not in TAGS[concept]:
        return result("withheld", "Tag is outside the predeclared semantic rule inventory.")
    primary = json.loads(row["primary_statement_evidence"])
    unique_roles = {item["role"] for item in primary}
    if len(unique_roles) != 1:
        return result("withheld", "Multiple or missing primary roles.")
    role = next(iter(unique_roles))
    role_name = normalize(role.rstrip("/").rsplit("/",1)[-1]).replace(" ", "")
    if any(x in role_name for x in ("unconsolidated", "consolidating", "parentcompany", "subsidiary", "standalone", "proforma", "separatefinancial")):
        return result("withheld", "Role may not be consolidated.", statement_role=role)
    fragment = "us-gaap_" + tag
    matching = [item for item in primary if (item["parent"], fragment, item["preferred_label"], item["order"]) in evidence.presentation[role]]
    if len(matching) != len(primary):
        return result("withheld", "Presentation relationships do not reproduce.", statement_role=role)
    labels = {value for item in matching for value in evidence.display_labels(fragment, item["preferred_label"])}
    if len({label_normalize(v) for v in labels}) != 1 or any(not evidence.display_labels(fragment,item["preferred_label"]) for item in matching):
        return result("withheld", "Missing or inconsistent actual preferred-label text.", statement_role=role,
                      actual_statement_label=" | ".join(sorted(labels)))
    label = sorted(labels)[0]
    parents = {usgaap_local(item["parent"]) for item in matching}
    common = dict(actual_statement_label=label, parent_fragment=";".join(sorted(item["parent"] for item in matching)), statement_role=role)
    if not accounting_label(concept, label):
        return result("withheld", "Actual label not an unqualified compatible financial line.", **common)
    allowed = {
        "accounts_payable": LIABILITY_PARENTS, "accounts_receivable": ASSET_PARENTS,
        "cash_and_equivalents": ASSET_PARENTS, "short_term_investments": ASSET_PARENTS,
        "long_term_debt": DEBT_PARENTS, "short_term_debt": {"LiabilitiesCurrentAbstract"},
        "revenue": REVENUE_ROOTS, "cost_of_revenue": COST_ROOTS,
        "interest_expense": INTEREST_ROOTS,
    }[concept]
    if not parents or not parents.issubset(allowed):
        return result("withheld", "Unexpected or unclassified immediate presentation parent.", **common)
    if concept in {"revenue", "cost_of_revenue"}:
        predicate = revenue_like if concept == "revenue" else cost_like
        other = competitors(evidence, role, fragment, predicate)
        paired = evidence.gross_profit_pair(role, fragment, concept)
        common |= dict(gross_profit_calculation=paired, competing_fragments=json.dumps(other))
        if other:
            return result("withheld", "Competing statement lines not established as components of this total.", **common)
        nodes = evidence.nodes(role)
        if not (nodes & {"us-gaap_GrossProfit", "us-gaap_OperatingIncomeLoss", "us-gaap_NetIncomeLoss",
                         "us-gaap_ProfitLoss", "us-gaap_IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"}):
            return result("withheld", "Income statement lacks recognized earnings anchor.", **common)
        return result("sample_scope_candidate", "Unqualified actual label, compatible statement parent, no unmatched competing lines"
                      + ("; direct gross-profit calculation relationship." if paired else "; no direct gross-profit calculation required for provisional candidate."), **common)
    if concept == "interest_expense":
        other = competitors(evidence, role, fragment, interest_like)
        common["competing_fragments"] = json.dumps(other)
        if other:
            return result("withheld", "Separate interest-expense lines not established as components of the gross total.", **common)
    if concept == "short_term_debt":
        other = competitors(evidence, role, fragment, current_debt_like)
        explicit = label_normalize(label).startswith("total ") or "including current" in label_normalize(label)
        common["competing_fragments"] = json.dumps(other)
        if other or not explicit:
            return result("withheld", "Total current debt including current maturities not established.", **common)
    return result("sample_scope_candidate", "Compatible specific XBRL tag, unqualified actual label and classified primary statement parent; not an individual approval.", **common)


def reconcile_inputs(worklist, verification, config=None):
    meta_path = worklist/"worklist_manifest.json"
    manifest = json_read(meta_path)
    meta = json_read(verification/"verification_summary.json")
    if (manifest["methodology"] != "expanded_representative_worklist_v1"
            or meta["methodology"] != "expanded_filing_verification_v1"
            or meta["input_fingerprint"] != digest(meta_path)
            or meta["filing_status"] != {"completed": manifest["unique_filings"]}
            or meta["processed_samples"] != manifest["representative_observations"]
            or meta["evidence_approvals"] != 0 or meta["database_modifications"] != 0):
        raise ValueError("Expanded verification snapshot not complete or inconsistent.")
    # Verify all report files available on the user machine.
    for folder, inventory in ((worklist,manifest["output_sha256"]),(verification,meta["output_sha256"])):
        for filename, expected in inventory.items():
            if Path(filename).name != filename or digest(folder/filename) != expected:
                raise ValueError(f"Report checksum mismatch: {filename}")
    if config is not None:
        for filename, expected in manifest["configuration_sha256"].items():
            if Path(filename).name != filename or digest(config/filename) != expected:
                raise ValueError(f"Configuration checksum mismatch: {filename}")
    source = csv_read(worklist/"representative_verification_worklist.csv")
    observations = csv_read(verification/"verification_observation_results.csv")
    scopes = csv_read(worklist/"scope_role_group_summary.csv")
    decisions = csv_read(verification/"verification_scope_group_results.csv")
    lookup = {r["review_id"]:r for r in source}
    if (len(source) != len(lookup) or len(source) != len(observations)
            or len({r["review_id"] for r in observations}) != len(observations)
            or set(lookup) != {r["review_id"] for r in observations}
            or len(scopes) != manifest["scope_role_groups"]
            or len({r["scope_group_id"] for r in scopes}) != len(scopes)
            or len(decisions) != manifest["scheduled_scope_role_groups"]
            or len({r["scope_group_id"] for r in decisions}) != len(decisions)):
        raise ValueError("Verification row counts or identities differ.")
    by_group = defaultdict(list)
    for r in observations:
        if any(r.get(k) != v for k,v in lookup[r["review_id"]].items()) or r["cik"] in PILOT or r["semantic_verification_status"] != "pending":
            raise ValueError("Observation identity or evidence isolation failure.")
        by_group[r["scope_group_id"]].append(r)
    decision_map = {r["scope_group_id"]:r for r in decisions}
    if set(decision_map) != set(by_group) or set(by_group) != {r["scope_group_id"] for r in scopes if r["status"] == "scheduled"}:
        raise ValueError("Scheduled scope groups do not reconcile.")
    for group in scopes:
        gid = group["scope_group_id"]
        rows = by_group.get(gid, [])
        if not rows:
            continue
        d = decision_map[gid]
        if (len(rows) != 3 or len({r["accession_number"] for r in rows}) != 3
                or len({(r["period_start"],r["period_end"]) for r in rows}) != 3
                or any(any(r[k] != group[k] for k in KEY) for r in [d,*rows])
                or d["approved"].lower() != "false" or d["semantic_verification_status"] != "pending"):
            raise ValueError(f"Scope group identity/approval mismatch: {gid}")
        exact = sum(r["match_status"]=="exact_match" for r in rows)
        primary = sum(r["scope_status"]=="primary_statement_candidate" for r in rows)
        conflicts = sum(r["source_same_day_conflict"].lower()=="true" for r in rows)
        expected = "technical_review_required" if conflicts or exact!=3 else "scope_review_required" if primary!=3 else "all_exact_primary_candidates"
        if (int(d["exact_matches"]),int(d["primary_statement_candidates"]),int(d["same_day_conflict_samples"]),d["evidence_status"]) != (exact,primary,conflicts,expected):
            raise ValueError(f"Scope group status mismatch: {gid}")
    if (dict(Counter(r["evidence_status"] for r in decisions)) != meta["group_status"]
            or dict(Counter(r["match_status"] for r in observations)) != meta["match_status"]
            or dict(Counter(r["scope_status"] for r in observations)) != meta["scope_status"]
            or len({(r["cik"],r["accession_number"]) for r in observations}) != manifest["unique_filings"]):
        raise ValueError("Verification summary does not reconcile.")
    return manifest,meta,scopes,by_group,decision_map


def build_rules(scopes, by_group, decisions, results, snapshot_hash):
    rules = []
    seen = set()
    for group in sorted(scopes,key=lambda r:r["scope_group_id"]):
        gid = group["scope_group_id"]
        samples = by_group.get(gid, [])
        assessed = [results[r["review_id"]] for r in samples]
        passing = sum(r["semantic_status"]=="sample_scope_candidate" for r in assessed)
        gate = decisions[gid]["evidence_status"] if gid in decisions else group["status"]
        key = tuple(group[k] for k in ("cik","concept_code","taxonomy","xbrl_tag","policy_code","alignment_type"))
        if key in seen or group["cik"] in PILOT:
            raise ValueError("Duplicate or pilot recovery rule.")
        seen.add(key)
        approved = gate=="all_exact_primary_candidates" and len(samples)==passing==3
        if approved:
            reason = "Three distinct technically matched samples passed conservative label and statement-scope checks."
        elif gate!="all_exact_primary_candidates":
            reason = gate
        else:
            reason = "; ".join(sorted({r["semantic_reason"] for r in assessed if r["semantic_status"]!="sample_scope_candidate"}))
        rules.append(dict(rule_id="ER"+gid.removeprefix("XG"),scope_group_id=gid,**{k:group[k] for k in KEY},
                          recovery_status="provisional" if approved else "withheld",
                          evidence_level="representative_sample" if approved else "insufficient_scope_evidence",
                          technical_scope_status=gate,sample_count=len(samples),semantic_candidate_count=passing,
                          exact_matches=sum(r["match_status"]=="exact_match" for r in samples),
                          primary_statement_count=sum(r["scope_status"]=="primary_statement_candidate" for r in samples),
                          valid_period_end_from=min((r["period_end"] for r in samples),default=""),
                          valid_period_end_to=max((r["period_end"] for r in samples),default=""),
                          sample_review_ids=json.dumps([r["review_id"] for r in samples]),
                          source_record_hashes=json.dumps([r["source_record_hash"] for r in samples]),
                          requires_conflict_check="true",individually_verified="false",
                          scope_verified_individually="false",decision_reason=reason,
                          source_verification_sha256=snapshot_hash,methodology_version=METHOD))
    return rules


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worklist-dir",required=True,type=Path)
    args=parser.parse_args()
    worklist=args.worklist_dir if args.worklist_dir.is_absolute() else ROOT/args.worklist_dir
    verification=worklist/"filing_verification"
    manifest,meta,scopes,by_group,decisions=reconcile_inputs(worklist,verification,ROOT/"config")
    candidates=defaultdict(list)
    results={}
    for gid,rows in by_group.items():
        if decisions[gid]["evidence_status"]=="all_exact_primary_candidates":
            for r in rows:
                candidates[(r["cik"],r["accession_number"])].append(r)
        else:
            for r in rows:
                results[r["review_id"]]=dict(semantic_status="withheld",semantic_reason=decisions[gid]["evidence_status"])
    print("="*70)
    print("FINLENS EXPANDED OFFLINE SEMANTIC MAPPING REVIEW")
    print("="*70)
    print(f"Scope role groups: {len(scopes):,}")
    print(f"Technically eligible groups: {sum(d['evidence_status']=='all_exact_primary_candidates' for d in decisions.values()):,}")
    print(f"Cached unique filings to inspect: {len(candidates):,}")
    from defusedxml.ElementTree import fromstring
    def parse(content):
        return fromstring(content,forbid_dtd=True,forbid_entities=True,forbid_external=True)
    errors=[]
    for i,((cik,accession),rows) in enumerate(sorted(candidates.items()),1):
        expected_name=accession+"-xbrl.zip"
        if (not re.fullmatch(r"[0-9]{10}",cik) or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}",accession)
                or any(Path(urlsplit(r["presentation_package_source_url"]).path).name!=expected_name for r in rows)):
            raise ValueError("Unexpected package identity.")
        path=ROOT/"data"/"raw"/"filings"/("CIK"+cik)/accession/expected_name
        try:
            evidence=read_package(path,rows,parse)
            for r in rows:
                results[r["review_id"]]=sample_assessment(r,evidence)
        except Exception as exc:
            errors.append(dict(cik=cik,accession_number=accession,error=f"{type(exc).__name__}: {exc}"))
            for r in rows:
                results[r["review_id"]]=dict(semantic_status="withheld",semantic_reason="Cached semantic evidence unavailable; see filing errors.")
        if i%50==0 or i==len(candidates):
            print(f"Processed {i:,}/{len(candidates):,} cached filings | errors {len(errors):,}",flush=True)
    if len(results)!=manifest["representative_observations"]:
        raise ValueError("Semantic sample reconciliation failed.")
    vhash=digest(verification/"verification_summary.json")
    rules=build_rules(scopes,by_group,decisions,results,vhash)
    report=[dict(**{k:r[k] for k in ("review_id","scope_group_id",*KEY,"period_start","period_end","accession_number","source_record_hash","document_sha256","presentation_package_sha256")},
                 **results[r["review_id"]]) for rows in by_group.values() for r in rows]
    output=worklist/"semantic_recovery"/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output.mkdir(parents=True,exist_ok=False)
    csv_write(output/"expanded_recovery_rules.csv",rules)
    csv_write(output/"semantic_sample_results.csv",report)
    if errors:
        csv_write(output/"semantic_filing_errors.csv",errors)
    else:
        (output/"semantic_filing_errors.csv").write_text("cik,accession_number,error\n",encoding="utf-8")
    summary=[]
    for concept in sorted(TAGS):
        subset=[r for r in rules if r["concept_code"]==concept]
        active=[r for r in subset if r["recovery_status"]=="provisional"]
        summary.append(dict(concept_code=concept,total_role_groups=len(subset),provisional=len(active),
                            withheld=len(subset)-len(active),provisional_companies=len({r["cik"] for r in active})))
    csv_write(output/"semantic_concept_summary.csv",summary)
    counts=Counter(r["recovery_status"] for r in rules)
    meta_out=dict(methodology=METHOD,source_worklist_manifest_sha256=digest(worklist/"worklist_manifest.json"),
                  source_verification_sha256=vhash,configuration_sha256=manifest["configuration_sha256"],
                  total_rules=len(rules),rule_counts=dict(counts),sample_counts=dict(Counter(r["semantic_status"] for r in report)),
                  cached_filings_inspected=len(candidates),cached_filing_errors=len(errors),evidence_approvals=0,
                  strict_data_modified=0,pilot_data_modified=0,database_modifications=0,network_requests=0,
                  output_sha256={p.name:digest(p) for p in output.glob("*.csv")})
    (output/"semantic_recovery_manifest.json").write_text(json.dumps(meta_out,indent=2),encoding="utf-8")
    print("\nSEMANTIC RECOVERY RULES")
    for status,n in sorted(counts.items()):
        print(f"{status}: {n:,}")
    print("\nCONCEPT SUMMARY")
    for r in summary:
        print(f"{r['concept_code']:28s} provisional {r['provisional']:4,d} | withheld {r['withheld']:4,d} | companies {r['provisional_companies']:3,d}")
    print("\nVALIDATION SUMMARY")
    print(f"Representative observations: {len(report):,}")
    print(f"Role-specific rule groups: {len(rules):,}")
    print(f"Cached filing errors: {len(errors):,}")
    print("No individual approvals; no network or database modifications; strict and pilot datasets preserved.")
    print("Rules are bounded by sample period-end range and require downstream conflict checks.")
    print(f"Output: {output}")
    print("Expanded semantic recovery rule generation: COMPLETED")


if __name__=="__main__":
    main()
