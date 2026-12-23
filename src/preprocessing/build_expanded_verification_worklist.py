"""Prepare company-specific representative filing verification, not approvals.

Only the nine predeclared pilot priority concepts, conditional policies, and
exact complete-calendar reporting roles are scheduled. Components, other
concepts, missing-calendar observations, and groups lacking at least three
distinct periods and filings remain visible in audit reports.
"""
import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT, load_expanded_snapshot, flatten_dataset, file_sha, require_hash,
)
from src.preprocessing.audit_expanded_mapping_coverage import (
    eligibility, load_calendar, period_index, read_csv, write_csv, CONFIG_NAMES,
)
from src.preprocessing.build_verification_worklist import PRIORITY_CONCEPTS, build_filing_url
from src.preprocessing.validate_mapping_coverage import load_configuration
from src.preprocessing.verified_mapping import VerifiedMappingEngine, VerifiedMappingStatus

REPORT_ROOT = PROJECT_ROOT / "reports" / "data_quality" / "expanded_mapping_verification"
CONFIG = PROJECT_ROOT / "config"
ROLES = {"instant_balance", "standalone_quarter", "six_month_ytd", "nine_month_ytd", "annual_total"}
GROUP_FIELDS = ("cik", "concept_code", "taxonomy", "xbrl_tag", "policy_code")
SAMPLE_FIELDS = (
    "review_id","scope_group_id","ticker","cik","sector","concept_code","taxonomy","xbrl_tag",
    "policy_code","alignment_type","priority","fiscal_year","fiscal_quarter","period_start","period_end",
    "unit","reported_value","filing_date","form_type","accession_number","source_record_hash",
    "source_file_hash","sample_type","source_same_day_conflict","filing_index_url",
    "verification_status","verification_notes",
)


def path_under_project(path):
    path = Path(path)
    return path if path.is_absolute() else PROJECT_ROOT / path


def verify_version_snapshot(path, snapshot, calendar_dir):
    path = path_under_project(path)
    meta = json.loads((path/"financial_version_manifest.json").read_text(encoding="utf-8"))
    if (meta["methodology"] != "expanded_financial_versions_v1" or meta["issuer_count"] != 120
            or meta["source_snapshot_manifest_sha256"] != file_sha(snapshot.run_dir/"snapshot_manifest.json")
            or meta["calendar_manifest_sha256"] != file_sha(calendar_dir/"calendar_manifest.json")
            or meta["provisional_baseline_only"] is not True
            or meta["new_issuer_provisional_rules_enabled"] != 0):
        raise ValueError("Version snapshot does not match validated expanded source/calendar.")
    if set(meta["configuration_sha256"]) != set(CONFIG_NAMES):
        raise ValueError("Version snapshot configuration inventory differs.")
    for filename,digest in meta["configuration_sha256"].items():
        require_hash(CONFIG/filename,digest,filename)
    for filename,digest in meta["output_sha256"].items():
        require_hash(path/filename,digest,filename)
    pending = read_csv(path/"new_company_pending_scope_groups.csv")
    key_map = {tuple(r[k] for k in GROUP_FIELDS):r for r in pending}
    if (len(key_map)!=len(pending) or len(pending)!=meta["new_company_pending_scope_groups"]
            or sum(int(r["pending_observations"]) for r in pending)!=meta["candidate_decisions"]["new_company_evidence_pending"]):
        raise ValueError("Pending scope group reconciliation failed.")
    if any(k[0] in snapshot.pilot_manifest for k in key_map):
        raise ValueError("Pilot source found in new-company pending evidence.")
    return path,meta,key_map


def scope_disposition(concept, policy):
    if policy != "conditional":
        return "supporting_or_other_policy_not_scheduled"
    if concept not in PRIORITY_CONCEPTS:
        return "nonpriority_concept_not_scheduled"
    return "priority_conditional"


def qualifying_roles(matches):
    """Allow one unambiguous fiscal label per reporting role; never promote openings."""
    by_role = defaultdict(set)
    for fy,q,role,_,_ in matches:
        if role in ROLES:
            by_role[role].add((fy,q))
    result = [(role, *next(iter(labels))) for role,labels in sorted(by_role.items()) if len(labels)==1]
    ambiguous = sum(len(labels)>1 for labels in by_role.values())
    return result,ambiguous


def candidate_row(company, observation, concept, policy, role, fy, q):
    return {
        "ticker": company["ticker"], "cik": company["cik"], "sector":company["sector"],
        "concept_code":concept,"taxonomy":observation["taxonomy"],"xbrl_tag":observation["xbrl_tag"],
        "policy_code":policy,"alignment_type":role,"priority":PRIORITY_CONCEPTS[concept],
        "fiscal_year":fy,"fiscal_quarter":q,"period_start":observation["period_start"],
        "period_end":observation["period_end"],"unit":observation["unit"],
        "reported_value":str(observation["reported_value"]),"filing_date":observation["filing_date"],
        "form_type":observation["form_type"],"accession_number":observation["accession_number"],
        "source_record_hash":observation["source_record_hash"],"source_file_hash":observation["source_file_hash"],
    }


def remember_period(group, row):
    """Earliest filing for the exact period; separately preserve same-day conflict."""
    period = (row["period_start"],row["period_end"])
    current = group.get(period)
    value = row["reported_value"]
    if current is None or row["filing_date"] < current["row"]["filing_date"]:
        group[period] = {"row":row,"values":{value}}
    elif row["filing_date"] == current["row"]["filing_date"]:
        current["values"].add(value)
        def order(r):
            return (r["accession_number"],r["source_record_hash"],r["source_file_hash"])
        if order(row) < order(current["row"]):
            current["row"] = row


def select_samples(periods):
    """Earliest/middle/latest period representatives from distinct filings.

    At most three, sorted by observed period end. If earliest representatives
    span fewer than three filings, retain that group as insufficient rather
    than selecting repeated comparative periods from one filing.
    """
    ordered = sorted(periods.values(),key=lambda e:(e["row"]["period_end"],
                    e["row"]["period_start"] or e["row"]["period_end"],e["row"]["filing_date"],
                    e["row"]["accession_number"],e["row"]["source_record_hash"]))
    filing_count = len({e["row"]["accession_number"] for e in ordered})
    if len(ordered)<3 or filing_count<3:
        return [],filing_count
    first = ordered[0]
    last_index = next(i for i in range(len(ordered)-1,0,-1)
                      if ordered[i]["row"]["accession_number"] != first["row"]["accession_number"]
                      and any(e["row"]["accession_number"] not in {
                          first["row"]["accession_number"],ordered[i]["row"]["accession_number"]}
                          for e in ordered[1:i]))
    last = ordered[last_index]
    used = {first["row"]["accession_number"],last["row"]["accession_number"]}
    middle_index = min((i for i in range(1,last_index)
                        if ordered[i]["row"]["accession_number"] not in used),
                       key=lambda i:(abs(2*i-last_index),i))
    middle = ordered[middle_index]
    samples = []
    from decimal import Decimal
    for kind,entry in (("earliest_period",first),("middle_period",middle),("latest_period",last)):
        # String representations such as 10 and 10.0 describe one value.
        distinct_values = {Decimal(v) for v in entry["values"]}
        samples.append(dict(entry["row"],sample_type=kind,source_same_day_conflict=len(distinct_values)>1))
    return samples,filing_count


def build_filing_queue(samples):
    grouped = defaultdict(list)
    for row in samples:
        grouped[(row["cik"],row["accession_number"])].append(row)
    result=[]
    for (cik,accn),rows in grouped.items():
        first=rows[0]
        if len({(r["ticker"],r["sector"],r["filing_date"]) for r in rows})!=1:
            raise ValueError("Filing identity or date inconsistent across worklist rows.")
        result.append(dict(cik=cik,ticker=first["ticker"],sector=first["sector"],accession_number=accn,
                           filing_date=first["filing_date"],priority=min(r["priority"] for r in rows),
                           representative_observations=len(rows),concepts=";".join(sorted({r["concept_code"] for r in rows})),
                           filing_index_url=first["filing_index_url"]))
    return sorted(result,key=lambda r:(r["priority"],-r["representative_observations"],r["cik"],r["accession_number"]))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run",type=Path,required=True)
    parser.add_argument("--calendar-dir",type=Path,required=True)
    parser.add_argument("--version-dir",type=Path,required=True)
    args=parser.parse_args()
    snapshot=load_expanded_snapshot(args.expanded_run)
    calendar_dir,quarters,partial,calendar_meta=load_calendar(args.calendar_dir,snapshot)
    version_dir,version_meta,pending=verify_version_snapshot(args.version_dir,snapshot,calendar_dir)
    calendar_index,_=period_index(quarters)
    _,_,lookup=load_configuration()
    engine=VerifiedMappingEngine()
    counts=Counter()
    observed_pending=Counter()
    group_counts=defaultdict(Counter)
    scope_periods=defaultdict(dict)
    scope_counts=Counter()

    print("="*70)
    print("FINLENS EXPANDED REPRESENTATIVE VERIFICATION WORKLIST")
    print("="*70)
    print(f"Pending new-company mapping groups: {len(pending):,}")
    print(f"Priority financial concepts: {len(PRIORITY_CONCEPTS)}")
    print("Minimum evidence sample: three exact periods in three different filings.")
    for n,(company,records) in enumerate(flatten_dataset(args.expanded_run),1):
        cik=company["cik"]
        batch=0
        matched=0
        counts["raw_observations"]+=len(records)
        if cik not in snapshot.pilot_manifest:
            for observation in records:
                if observation["cik"]!=cik or observation["ticker"]!=company["ticker"]:
                    raise ValueError("Observation identity mismatch.")
                if not 2014<=observation["period_end"].year<=2026:
                    continue
                for mapping in lookup.get((observation["taxonomy"],observation["xbrl_tag"]),()):
                    if eligibility(observation,mapping)!="eligible":
                        continue
                    concept=mapping["concept_code"]
                    decision=engine.evaluate(concept,observation,as_of=observation["filing_date"])
                    if decision.status!=VerifiedMappingStatus.EVIDENCE_REQUIRED:
                        continue
                    key=(cik,concept,observation["taxonomy"],observation["xbrl_tag"],decision.policy_code)
                    if key not in pending:
                        raise ValueError(f"New pending scope group missing from validated version run: {key}")
                    observed_pending[key]+=1
                    counts["new_company_pending_observations"]+=1
                    batch+=1
                    group_counts[key]["observations_seen"]+=1
                    disposition=scope_disposition(concept,decision.policy_code)
                    if disposition!="priority_conditional":
                        counts[disposition]+=1
                        group_counts[key][disposition]+=1
                        continue
                    counts["priority_conditional_observations"]+=1
                    period=(cik,observation["period_start"],observation["period_end"])
                    roles,ambiguous=qualifying_roles(calendar_index.get(period,()))
                    if ambiguous:
                        counts["ambiguous_calendar_roles"]+=ambiguous
                        group_counts[key]["ambiguous_calendar_roles"]+=ambiguous
                    if not roles:
                        counts["priority_observations_without_qualifying_role"]+=1
                        group_counts[key]["without_qualifying_role"]+=1
                        continue
                    counts["priority_observations_with_qualifying_role"]+=1
                    group_counts[key]["observations_with_qualifying_role"]+=1
                    matched+=1
                    for role,fy,q in roles:
                        scope_key=(*key,role)
                        scope_counts[scope_key]+=1
                        row=candidate_row(company,observation,concept,decision.policy_code,role,fy,q)
                        remember_period(scope_periods[scope_key],row)
        print(f"[{n:3d}/120] {company['ticker']:10s} | pending {batch:5,d} | priority calendar matched {matched:5,d}",flush=True)

    expected={k:int(r["pending_observations"]) for k,r in pending.items()}
    if expected!=dict(observed_pending) or counts["raw_observations"]!=snapshot.metadata["raw_observations"]:
        raise ValueError("Pending groups or raw source count failed reconciliation.")
    if counts["priority_conditional_observations"] != counts["priority_observations_with_qualifying_role"]+counts["priority_observations_without_qualifying_role"]:
        raise ValueError("Priority role reconciliation failed.")
    if counts["new_company_pending_observations"]!=counts["priority_conditional_observations"]+counts["supporting_or_other_policy_not_scheduled"]+counts["nonpriority_concept_not_scheduled"]:
        raise ValueError("Pending disposition reconciliation failed.")

    summaries,samples=[],[]
    scheduled_parent=Counter()
    pending_roles=Counter()
    for number,(scope_key,periods) in enumerate(sorted(scope_periods.items()),1):
        cik,concept,taxonomy,tag,policy,role=scope_key
        parent=scope_key[:-1]
        source=pending[parent]
        group_id=f"XG{number:05d}"
        selected,filing_count=select_samples(periods)
        sample_count=len(selected)
        status="scheduled" if sample_count==3 else "insufficient_distinct_periods_or_filings"
        pending_roles[parent]+=1
        if selected:
            scheduled_parent[parent]+=1
        end_dates=[k[1] for k in periods]
        summaries.append(dict(scope_group_id=group_id,ticker=source["ticker"],cik=cik,sector=source["sector"],
                              concept_code=concept,taxonomy=taxonomy,xbrl_tag=tag,policy_code=policy,
                              alignment_type=role,priority=PRIORITY_CONCEPTS[concept],
                              pending_aligned_observations=scope_counts[scope_key],unique_reporting_periods=len(periods),
                              distinct_earliest_filings=filing_count,first_period_end=min(end_dates),last_period_end=max(end_dates),
                              scheduled_samples=sample_count,status=status))
        for row in selected:
            samples.append(dict(row,scope_group_id=group_id,
                                filing_index_url=build_filing_url(cik,row["accession_number"]),
                                verification_status="pending",verification_notes=""))
    samples.sort(key=lambda r:(r["priority"],r["cik"],r["concept_code"],r["xbrl_tag"],
                               r["alignment_type"],r["period_end"],r["accession_number"]))
    for n,row in enumerate(samples,1):
        row["review_id"]=f"XR{n:06d}"
    if len(samples)!=sum(r["scheduled_samples"] for r in summaries):
        raise ValueError("Representative sample count mismatch.")
    if len({(r["scope_group_id"],r["accession_number"]) for r in samples})!=len(samples):
        raise ValueError("Group contains repeated filing samples.")
    if len({r["review_id"] for r in samples})!=len(samples):
        raise ValueError("Duplicate review IDs.")
    filings=build_filing_queue(samples)
    if sum(r["representative_observations"] for r in filings)!=len(samples):
        raise ValueError("Filing queue reconciliation failed.")

    dispositions=[]
    for key,parent in sorted(pending.items()):
        status=scope_disposition(parent["concept_code"],parent["policy_code"])
        if status=="priority_conditional":
            if not pending_roles[key]:
                status="no_qualifying_complete_calendar_role"
            elif not scheduled_parent[key]:
                status="insufficient_distinct_periods_or_filings"
            else:
                status="scheduled_at_least_one_role"
        dispositions.append(dict(**parent,status=status,qualifying_scope_role_groups=pending_roles[key],
                                 scheduled_scope_role_groups=scheduled_parent[key],
                                 observations_with_qualifying_role=group_counts[key]["observations_with_qualifying_role"],
                                 observations_without_qualifying_role=group_counts[key]["without_qualifying_role"],
                                 ambiguous_calendar_roles=group_counts[key]["ambiguous_calendar_roles"]))
    concept_summary=[]
    for concept,priority in sorted(PRIORITY_CONCEPTS.items(),key=lambda item:item[1]):
        sub=[r for r in summaries if r["concept_code"]==concept]
        obs=[r for r in samples if r["concept_code"]==concept]
        concept_summary.append(dict(concept_code=concept,priority=priority,
                                    scope_groups=len(sub),scheduled_groups=sum(r["status"]=="scheduled" for r in sub),
                                    representative_observations=len(obs),companies=len({r["cik"] for r in obs}),
                                    unique_filings=len({(r["cik"],r["accession_number"]) for r in obs})))
    for filename,digest in version_meta["configuration_sha256"].items():
        require_hash(CONFIG/filename,digest,filename)
    output=REPORT_ROOT/snapshot.raw_dir.name/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output.mkdir(parents=True,exist_ok=False)
    write_csv(output/"representative_verification_worklist.csv",samples,list(SAMPLE_FIELDS))
    write_csv(output/"prioritized_filing_worklist.csv",filings,[
        "cik","ticker","sector","accession_number","filing_date","priority","representative_observations","concepts","filing_index_url"])
    write_csv(output/"scope_role_group_summary.csv",summaries,[
        "scope_group_id","ticker","cik","sector","concept_code","taxonomy","xbrl_tag","policy_code",
        "alignment_type","priority","pending_aligned_observations","unique_reporting_periods",
        "distinct_earliest_filings","first_period_end","last_period_end","scheduled_samples","status"])
    write_csv(output/"pending_scope_group_disposition.csv",dispositions)
    write_csv(output/"verification_concept_summary.csv",concept_summary)
    meta=dict(methodology="expanded_representative_worklist_v1",
              source_snapshot_manifest_sha256=file_sha(snapshot.run_dir/"snapshot_manifest.json"),
              calendar_manifest_sha256=file_sha(calendar_dir/"calendar_manifest.json"),
              financial_version_manifest_sha256=file_sha(version_dir/"financial_version_manifest.json"),
              configuration_sha256=version_meta["configuration_sha256"],
              pending_company_mapping_groups=len(pending),scope_role_groups=len(summaries),
              scheduled_scope_role_groups=sum(r["status"]=="scheduled" for r in summaries),
              representative_observations=len(samples),unique_filings=len(filings),
              companies_selected=len({r["cik"] for r in samples}),totals=dict(counts),
              sample_minimum_distinct_filings=3,priority_concepts=PRIORITY_CONCEPTS,
              evidence_approvals=0,network_requests=0,
              output_sha256={p.name:file_sha(p) for p in sorted(output.glob("*.csv"))})
    (output/"worklist_manifest.json").write_text(json.dumps(meta,indent=2),encoding="utf-8")
    print("\nPENDING OBSERVATION DISPOSITION")
    for key,count in sorted(counts.items()):
        print(f"{key}: {count:,}")
    print("\nPENDING COMPANY-MAPPING GROUP STATUS")
    for key,count in sorted(Counter(r["status"] for r in dispositions).items()):
        print(f"{key}: {count:,}")
    print("\nCONCEPT VERIFICATION WORKLIST")
    for r in concept_summary:
        print(f"{r['concept_code']:25s} | {r['scheduled_groups']:4d} groups | "
              f"{r['representative_observations']:5,d} samples | {r['unique_filings']:4,d} filings")
    print("\nVALIDATION SUMMARY")
    print(f"Pending mapping groups reconciled: {len(pending):,}")
    print(f"Scheduled scope role groups: {meta['scheduled_scope_role_groups']:,}/{len(summaries):,}")
    print(f"Representative observations: {len(samples):,}")
    print(f"Unique filings requiring verification: {len(filings):,}")
    print(f"New companies selected for verification: {meta['companies_selected']:,}")
    print("Three distinct periods and filings per scheduled role: PASSED")
    print("Pilot worklist/configuration preserved: PASSED")
    print("Evidence approvals: 0")
    print("Network requests: 0")
    print("Database modifications: 0")
    print(f"Output: {output}")
    print("Expanded verification worklist: COMPLETED")


if __name__=="__main__":
    main()
