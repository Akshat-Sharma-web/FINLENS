"""Generate a new expanded provisional version snapshot without altering strict.

Only checksum-bound, role-restricted semantic recovery rules are applied.
SEC observation values/filing dates are not modified. Rules calibrated on
historical samples are retrospective research evidence, not dated approvals.
"""
import argparse
import csv
import json
import shutil
from collections import Counter, defaultdict
from contextlib import ExitStack
from datetime import date, datetime, timezone
from pathlib import Path

METHOD = "expanded_financial_versions_recovered_v1"
ROLES = {"instant_balance", "standalone_quarter", "six_month_ytd", "nine_month_ytd", "annual_total"}
RULE_KEY = ("cik", "concept_code", "taxonomy", "xbrl_tag", "policy_code", "alignment_type")
GROUP_KEY = ("cik", "concept_code", "unit", "period_start", "period_end")
SUMMARY_FIELDS = ("accepted_candidates","reporting_groups","original_observations","latest_observations",
                  "historical_versions","additional_versions","groups_with_version_changes","unresolved_snapshots",
                  "version_status_selected","version_status_ambiguous","evidence_strict_accepted",
                  "evidence_provisional_candidate","evidence_unresolved")


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def csv_group(row):
    return tuple("" if row.get(k) is None else str(row[k]) for k in GROUP_KEY)


def unique_roles(matches):
    by_role = defaultdict(set)
    for fy,q,role,_,_ in matches:
        if role in ROLES:
            by_role[role].add((fy,q))
    if not by_role:
        return "no_complete_calendar_role",None
    if len(by_role)!=1 or any(len(labels)!=1 for labels in by_role.values()):
        return "ambiguous_calendar_role",None
    role,labels=next(iter(by_role.items()))
    fy,q=next(iter(labels))
    return "matched",(role,fy,q)


class ExpandedRecoveryRules:
    def __init__(self, rules, registry, pilot_ciks):
        self.rules={}
        self.active={}
        self.pilot_ciks=set(pilot_ciks)
        ids=set()
        for row in rules:
            cik=row["cik"]
            if (cik in self.pilot_ciks or cik not in registry
                    or row["ticker"]!=registry[cik]["ticker"] or row["sector"]!=registry[cik]["sector"]
                    or row["taxonomy"]!="us-gaap" or row["policy_code"]!="conditional"
                    or row["alignment_type"] not in ROLES
                    or row["recovery_status"] not in {"provisional","withheld"}
                    or row["individually_verified"]!="false" or row["scope_verified_individually"]!="false"
                    or row["requires_conflict_check"]!="true" or row["rule_id"] in ids):
                raise ValueError(f"Invalid or duplicate recovery rule: {row['rule_id']}")
            key=tuple(row[k] for k in RULE_KEY)
            if key in self.rules:
                raise ValueError(f"Duplicate scoped recovery mapping: {key}")
            self.rules[key]=row
            ids.add(row["rule_id"])
            if row["recovery_status"]=="provisional":
                if (row["evidence_level"]!="representative_sample"
                        or row["technical_scope_status"]!="all_exact_primary_candidates"
                        or any(int(row[k])!=3 for k in ("sample_count","semantic_candidate_count","exact_matches","primary_statement_count"))
                        or len(set(json.loads(row["sample_review_ids"])))!=3):
                    raise ValueError(f"Insufficient rule evidence: {row['rule_id']}")
                start=date.fromisoformat(row["valid_period_end_from"])
                end=date.fromisoformat(row["valid_period_end_to"])
                if start>=end:
                    raise ValueError("Invalid rule period bounds.")
                self.active[row["rule_id"]]=row
    def evaluate(self, observation, concept, policy, calendar_index):
        if observation["cik"] in self.pilot_ciks:
            return "pilot_isolated",None,None
        if policy!="conditional":
            return "nonconditional_policy",None,None
        if observation["taxonomy"]!="us-gaap" or observation["unit"]!="USD":
            return "invalid_observation",None,None
        status,scope=unique_roles(calendar_index.get((observation["cik"],observation["period_start"],observation["period_end"]),()))
        if scope is None:
            return status,None,None
        role,fy,q=scope
        key=(observation["cik"],concept,observation["taxonomy"],observation["xbrl_tag"],policy,role)
        rule=self.rules.get(key)
        if rule is None:
            return "no_scoped_rule",None,scope
        if rule["ticker"]!=observation["ticker"]:
            raise ValueError("Rule ticker/CIK mismatch.")
        if rule["recovery_status"]!="provisional":
            return "rule_withheld",rule,scope
        if not date.fromisoformat(rule["valid_period_end_from"])<=observation["period_end"]<=date.fromisoformat(rule["valid_period_end_to"]):
            return "outside_sample_period_range",rule,scope
        return "provisional_candidate",rule,scope


def validate_baseline(directory,snapshot,calendar_dir,file_sha,require_hash,config):
    meta=json.loads((directory/"financial_version_manifest.json").read_text(encoding="utf-8"))
    if (meta["methodology"]!="expanded_financial_versions_v1" or meta["provisional_baseline_only"] is not True
            or meta["issuer_count"]!=120 or meta["approvals_created"]!=0
            or meta["source_snapshot_manifest_sha256"]!=file_sha(snapshot.run_dir/"snapshot_manifest.json")
            or meta["calendar_manifest_sha256"]!=file_sha(calendar_dir/"calendar_manifest.json")):
        raise ValueError("Baseline financial version snapshot does not match source/calendar.")
    for filename,expected in meta["configuration_sha256"].items():
        require_hash(config/filename,expected,filename)
    for filename,expected in meta["output_sha256"].items():
        require_hash(directory/filename,expected,filename)
    return meta


def load_semantic_rules(rule_dir,baseline_dir,baseline_meta,snapshot,calendar_index,sem,config,file_sha):
    worklist=rule_dir.parent.parent
    verification=worklist/"filing_verification"
    meta=sem.json_read(rule_dir/"semantic_recovery_manifest.json")
    manifest,_,scopes,by_group,decisions=sem.reconcile_inputs(worklist,verification,config)
    if (meta["methodology"]!=sem.METHOD or meta["source_worklist_manifest_sha256"]!=file_sha(worklist/"worklist_manifest.json")
            or meta["source_verification_sha256"]!=file_sha(verification/"verification_summary.json")
            or manifest["financial_version_manifest_sha256"]!=file_sha(baseline_dir/"financial_version_manifest.json")
            or meta["configuration_sha256"]!=baseline_meta["configuration_sha256"]
            or meta["evidence_approvals"]!=0 or meta["database_modifications"]!=0
            or meta["strict_data_modified"]!=0 or meta["pilot_data_modified"]!=0
            or meta["network_requests"]!=0):
        raise ValueError("Semantic rule manifest is not tied to this baseline and worklist.")
    for name,h in meta["output_sha256"].items():
        if Path(name).name!=name or file_sha(rule_dir/name)!=h:
            raise ValueError(f"Semantic output checksum mismatch: {name}")
    samples=read_csv(rule_dir/"semantic_sample_results.csv")
    rules=read_csv(rule_dir/"expanded_recovery_rules.csv")
    sample_map={r["review_id"]:r for r in samples}
    original={r["review_id"]:r for rows in by_group.values() for r in rows}
    if (len(samples)!=len(sample_map) or set(sample_map)!=set(original)
            or len(rules)!=len(scopes) or len(rules)!=meta["total_rules"]
            or dict(Counter(r["recovery_status"] for r in rules))!=meta["rule_counts"]
            or dict(Counter(r["semantic_status"] for r in samples))!=meta["sample_counts"]):
        raise ValueError("Rule and semantic sample totals differ.")
    identity=("scope_group_id",*sem.KEY,"period_start","period_end","accession_number",
              "source_record_hash","document_sha256","presentation_package_sha256")
    for rid,row in sample_map.items():
        if (any(row[k]!=original[rid][k] for k in identity)
                or row["semantic_status"] not in {"sample_scope_candidate","withheld"}):
            raise ValueError(f"Semantic sample mismatch: {rid}")
    rebuilt=sem.build_rules(scopes,by_group,decisions,sample_map,meta["source_verification_sha256"])
    if rules!=[{k:str(v) for k,v in r.items()} for r in rebuilt]:
        raise ValueError("Rules do not reconstruct from reviewed samples.")
    engine=ExpandedRecoveryRules(rules,{r["cik"]:r for r in snapshot.registry},snapshot.pilot_manifest)
    required=set()
    for item in engine.active.values():
        for rid in json.loads(item["sample_review_ids"]):
            row=original[rid]
            start=date.fromisoformat(row["period_start"]) if row["period_start"] else None
            end=date.fromisoformat(row["period_end"])
            status,_,scope=engine.evaluate(dict(row,period_start=start,period_end=end),row["concept_code"],row["policy_code"],calendar_index)
            if status!="provisional_candidate" or scope[0]!=row["alignment_type"]:
                raise ValueError(f"Rule cannot reproduce sampled fiscal role: {rid}")
            required.add((item["rule_id"],row["accession_number"],row["source_record_hash"],row["period_start"],row["period_end"]))
    return engine,meta,required


def collect_new_company(company,records,lookup,engine,rules,index,base,verified_status,recovery_decision):
    strict=defaultdict(list)
    recovery=defaultdict(list)
    counts=Counter()
    pending=Counter()
    recovered_pending=Counter()
    trace=[]
    for observation in records:
        if observation["cik"]!=company["cik"] or observation["ticker"]!=company["ticker"]:
            raise ValueError("Source observation identity mismatch.")
        for mapping in lookup.get((observation["taxonomy"],observation["xbrl_tag"]),()):
            if base.eligibility(observation,mapping)!="eligible" or not 2014<=observation["period_end"].year<=2026:
                continue
            concept=mapping["concept_code"]
            decision=engine.evaluate(concept,observation,as_of=observation["filing_date"])
            if decision.status==verified_status.ACCEPTED_CANDIDATE:
                candidate=base.build_candidate(observation,mapping,decision)
                strict[base.PointInTimeSelector.group_key(candidate)].append(candidate)
                counts["strict_candidates"]+=1
            elif decision.status==verified_status.EVIDENCE_REQUIRED:
                pkey=(concept,observation["taxonomy"],observation["xbrl_tag"],decision.policy_code)
                pending[pkey]+=1
                counts["pending_scope_candidates"]+=1
                status,rule,scope=rules.evaluate(observation,concept,decision.policy_code,index)
                counts["recovery_"+status]+=1
                if status!="provisional_candidate":
                    continue
                result=recovery_decision(status,rule["rule_id"],"representative_sample",rule["decision_reason"])
                candidate=base.build_candidate(observation,mapping,decision,result)
                recovery[base.PointInTimeSelector.group_key(candidate)].append(candidate)
                recovered_pending[pkey]+=1
                role,fy,q=scope
                trace.append(dict(ticker=company["ticker"],cik=company["cik"], concept_code=concept,
                                  taxonomy=observation["taxonomy"],xbrl_tag=observation["xbrl_tag"],
                                  alignment_type=role,fiscal_year=fy,fiscal_quarter=q,
                                  rule_id=rule["rule_id"],period_start=observation["period_start"],
                                  period_end=observation["period_end"],filing_date=observation["filing_date"],
                                  accession_number=observation["accession_number"],
                                  source_record_hash=observation["source_record_hash"],source_file_hash=observation["source_file_hash"],
                                  reported_value=observation["reported_value"],standardized_candidate_value=candidate["standardized_candidate_value"]))
    if sum(len(x) for x in strict.values())!=counts["strict_candidates"] or sum(len(x) for x in recovery.values())!=len(trace):
        raise ValueError("Candidate counts do not reconcile.")
    if counts["pending_scope_candidates"]!=sum(n for k,n in counts.items() if k.startswith("recovery_")):
        raise ValueError("Pending scope decisions do not reconcile.")
    return strict,recovery,counts,pending,recovered_pending,trace


def validate_recovered_row(row,rules,index,base):
    if row.get("mapping_status")!="provisional_candidate":
        base.validate_row(row,"provisional",False)
        return
    status,rule,_=rules.evaluate(row,row["concept_code"],row["policy_code"],index)
    if (status!="provisional_candidate" or rule["rule_id"]!=row["recovery_rule_id"]
            or row["evidence_level"]!="representative_sample" or row["individually_verified"]
            or row["evidence_id"] or not row["source_file_hash"] or not row["source_record_hash"]):
        raise ValueError("Selected recovered row does not satisfy rule or lineage.")
    if row.get("selection_status") is not None and (row["selection_status"]!="selected" or row["filing_date"]>row["available_from"]):
        raise ValueError("Recovered source is unavailable at selection date.")


def generate_affected(strict,recovery,rules,index,base,selector):
    data={name:[] for name in base.FILES}
    conflict_rows=[]
    for key,recovered in recovery.items():
        observations=[*strict.get(key,()),*recovered]
        same_day=defaultdict(list)
        for row in observations:
            same_day[row["filing_date"]].append(row)
        for day,rows in same_day.items():
            values={r["standardized_candidate_value"] for r in rows}
            if len(values)>1:
                conflict_rows.append(dict(zip(GROUP_KEY,key),filing_date=day,
                                          tags=json.dumps(sorted({r["xbrl_tag"] for r in rows})),
                                          values=json.dumps(sorted(map(str,values))),
                                          strict_precedence=any(r["mapping_status"]=="strict_accepted" for r in rows)))
        for mode,name in ((base.SelectionMode.ORIGINAL,"original_financial_observations.csv"),
                          (base.SelectionMode.LATEST,"latest_financial_observations.csv")):
            observation,status,reason=base.select_observation(observations,selector,mode=mode,provisional=True)
            if observation is not None and status=="selected":
                row=base.serialize_observation(observation)
                row["selection_mode"]=mode.value
                validate_recovered_row(row,rules,index,base)
                data[name].append(row)
            else:
                data["unresolved_selections.csv"].append(dict(zip(GROUP_KEY,key),selection_mode=mode.value,status=status,reason=reason))
        versions=base.generate_versions(observations,selector,provisional=True)
        base.validate_versions(key,versions)
        for row in versions:
            validate_recovered_row(row,rules,index,base)
        data["historical_financial_versions.csv"].extend(versions)
    return data,conflict_rows


def overlay_rows(baseline, replacement, affected):
    # Preserve unrelated evidence and even unresolved rows exactly.
    if any(csv_group(r) not in affected for r in replacement):
        raise ValueError("Replacement affects an unapproved reporting group.")
    return [r for r in baseline if csv_group(r) not in affected]+list(replacement)


def summarize_company(dataset,accepted):
    history=dataset["historical_financial_versions.csv"]
    keys=Counter(csv_group(r) for r in history)
    s=Counter(accepted_candidates=accepted,reporting_groups=len(keys),
              historical_versions=len(history),additional_versions=len(history)-len(keys),
              groups_with_version_changes=sum(n>1 for n in keys.values()),
              original_observations=len(dataset["original_financial_observations.csv"]),
              latest_observations=len(dataset["latest_financial_observations.csv"]),
              unresolved_snapshots=len(dataset["unresolved_selections.csv"]))
    for r in history:
        s["version_status_"+r["selection_status"]]+=1
        s["evidence_"+r["mapping_status"]]+=1
    if (s["original_observations"]+s["latest_observations"]+s["unresolved_snapshots"]!=2*len(keys)
            or s["version_status_selected"]+s["version_status_ambiguous"]!=len(history)):
        raise ValueError("Recovered financial snapshots do not reconcile.")
    return {k:s[k] for k in SUMMARY_FIELDS}


def main():
    from src.preprocessing import generate_expanded_financial_versions as base
    from src.preprocessing import build_expanded_recovery_rules as sem
    from src.preprocessing.flatten_facts import PROJECT_ROOT,load_expanded_snapshot,flatten_dataset,file_sha,require_hash
    from src.preprocessing.audit_expanded_mapping_coverage import load_calendar, period_index,write_csv
    from src.preprocessing.verified_mapping import VerifiedMappingEngine,VerifiedMappingStatus
    from src.preprocessing.provisional_recovery import RecoveryDecision
    from src.preprocessing.validate_mapping_coverage import load_configuration
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run",type=Path,required=True)
    parser.add_argument("--calendar-dir",type=Path,required=True)
    parser.add_argument("--baseline-version-dir",type=Path,required=True)
    parser.add_argument("--semantic-rule-dir",type=Path,required=True)
    args=parser.parse_args()
    def path(p):return p if p.is_absolute() else PROJECT_ROOT/p
    snapshot=load_expanded_snapshot(args.expanded_run)
    calendar_dir,quarters,partial,_=load_calendar(args.calendar_dir,snapshot)
    index,_=period_index(quarters)
    baseline=path(args.baseline_version_dir)
    config=PROJECT_ROOT/"config"
    baseline_meta=validate_baseline(baseline,snapshot,calendar_dir,file_sha,require_hash,config)
    rule_dir=path(args.semantic_rule_dir)
    rules,rule_meta,required=load_semantic_rules(rule_dir,baseline,baseline_meta,snapshot,index,sem,config,file_sha)
    _,_,lookup=load_configuration()
    engine=VerifiedMappingEngine()
    selector=base.PointInTimeSelector()
    old=defaultdict(lambda:defaultdict(list))
    for mode in base.MODES:
        for name in base.FILES:
            for r in read_csv(baseline/mode/name):
                old[(mode,r["cik"])][name].append(r)
    original_summaries={mode:{r["cik"]:r for r in read_csv(baseline/mode/"financial_version_summary.csv")} for mode in base.MODES}
    baseline_pending={(r["cik"],r["concept_code"],r["taxonomy"],r["xbrl_tag"],r["policy_code"]):int(r["pending_observations"])
                      for r in read_csv(baseline/"new_company_pending_scope_groups.csv")}
    output=base.OUTPUT_ROOT/snapshot.raw_dir.name/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output.mkdir(parents=True,exist_ok=False)
    shutil.copytree(baseline/"strict",output/"strict")
    (output/"provisional").mkdir()
    trace=[]
    conflict_report=[]
    remaining=[]
    observed_pending={}
    candidate_summary=[]
    company_summary=[]
    overall=Counter()
    totals=Counter()
    concepts=Counter()
    reproduced=set()
    companies=set()
    observed_raw=0
    print("="*70)
    print("FINLENS EXPANDED ROLE-RESTRICTED FINANCIAL VERSION RECOVERY")
    print("="*70)
    print(f"Rule groups: {len(rules.rules):,} | provisional: {len(rules.active):,}")
    print(f"Complete calendar quarters: {len(quarters):,} | partial retained: {len(partial):,}")
    with ExitStack() as stack:
        writers={}
        for name,fields in base.FILES.items():
            f=stack.enter_context((output/"provisional"/name).open("w",encoding="utf-8",newline=""))
            w=csv.DictWriter(f,fieldnames=fields)
            w.writeheader()
            writers[name]=w
        for n,(company,records) in enumerate(flatten_dataset(args.expanded_run),1):
            cik=company["cik"]
            if cik in companies:
                raise ValueError("Duplicate source issuer.")
            companies.add(cik)
            observed_raw+=len(records)
            old_prov=old.pop(("provisional",cik),{})
            old_strict=old.pop(("strict",cik),{})
            prior={name:old_prov.get(name,[]) for name in base.FILES}
            accepted=int(original_summaries["provisional"][cik]["accepted_candidates"])
            counts=Counter()
            if cik in snapshot.pilot_manifest:
                # Original pilot outputs are copied, never run through new rules.
                final=prior
            else:
                strict,recovered,counts,pending,recovered_pending,details=collect_new_company(
                    company,records,lookup,engine,rules,index,base,VerifiedMappingStatus,RecoveryDecision)
                archived=int(original_summaries["strict"][cik]["accepted_candidates"])
                if counts["strict_candidates"]!=archived:
                    raise ValueError(f"Strict candidate count changed: {cik}")
                recomputed,_,_=base.process_groups(strict,"strict",False,selector)
                for name in base.FILES:
                    base.reconcile_pilot_file(old_strict.get(name,[]),recomputed[name],name,"strict")
                for key,num in pending.items():
                    observed_pending[(cik,*key)]=num
                    rem=num-recovered_pending[key]
                    if rem<0:
                        raise ValueError("Recovery exceeds pending observations.")
                    if rem:
                        remaining.append(dict(cik=cik,ticker=company["ticker"],sector=company["sector"],
                                              concept_code=key[0],taxonomy=key[1],xbrl_tag=key[2],policy_code=key[3],pending_observations=rem))
                affected={tuple("" if val is None else str(val) for val in key) for key in recovered}
                replace,conflicts=generate_affected(strict,recovered,rules,index,base,selector)
                final={name:overlay_rows(prior[name],replace[name],affected) for name in base.FILES}
                accepted+=len(details)
                trace.extend(details)
                conflict_report.extend(conflicts)
                for r in details:
                    reproduced.add((r["rule_id"],r["accession_number"],r["source_record_hash"],
                                    "" if r["period_start"] is None else str(r["period_start"]),str(r["period_end"])))
                counts["affected_reporting_groups"]=len(affected)
            overall.update(counts)
            candidate_summary.append(dict(cik=cik,ticker=company["ticker"],sector=company["sector"],**counts))
            summary=summarize_company(final,accepted)
            company_summary.append(dict(ticker=company["ticker"],cik=cik,sector=company["sector"],pilot=cik in snapshot.pilot_manifest,**summary))
            totals.update(summary)
            for r in final["historical_financial_versions.csv"]:
                concepts[(r["concept_code"],r["mapping_status"])]+=1
            for name in base.FILES:
                writers[name].writerows(final[name])
            print(f"[{n:3d}/120] {company['ticker']:10s} | recovered candidates {counts['recovery_provisional_candidate']:5,d} | provisional versions {summary['historical_versions']:5,d}",flush=True)
    if companies!={r["cik"] for r in snapshot.manifest} or len(companies)!=120 or old or observed_raw!=snapshot.metadata["raw_observations"]:
        raise ValueError("Source cohort or raw observation reconciliation failed.")
    if observed_pending!=baseline_pending:
        raise ValueError("Pending observation groups changed from baseline.")
    if len(trace)!=overall["recovery_provisional_candidate"] or len(trace)+sum(r["pending_observations"] for r in remaining)!=sum(baseline_pending.values()):
        raise ValueError("Pending/recovered observation reconciliation failed.")
    if not required.issubset(reproduced):
        raise ValueError(f"Representative rule sample reproduction failed: {len(required-reproduced)} missing.")
    if totals["accepted_candidates"]!=baseline_meta["mode_totals"]["provisional"]["accepted_candidates"]+len(trace):
        raise ValueError("Provisional candidate reconciliation failed.")
    # Validate the preserved pilot output against baseline files, no regeneration.
    for name in base.FILES:
        before=[r for r in read_csv(baseline/"provisional"/name) if r["cik"] in snapshot.pilot_manifest]
        after=[r for r in read_csv(output/"provisional"/name) if r["cik"] in snapshot.pilot_manifest]
        if before!=after:
            raise ValueError(f"Pilot provisional output changed: {name}")
    for name,digest in baseline_meta["output_sha256"].items():
        require_hash(baseline/name,digest,name)
        if name.startswith("strict/"):
            require_hash(output/name,digest,"copied strict "+name)
    for name,digest in baseline_meta["configuration_sha256"].items():
        require_hash(config/name,digest,name)
    for name,digest in rule_meta["output_sha256"].items():
        require_hash(rule_dir/name,digest,name)
    write_csv(output/"provisional"/"financial_version_summary.csv",company_summary)
    write_csv(output/"provisional"/"mapping_evidence_summary.csv",
              [dict(concept_code=k[0],mapping_status=k[1],historical_versions=n) for k,n in sorted(concepts.items())])
    write_csv(output/"new_company_recovery_decisions.csv",candidate_summary)
    write_csv(output/"recovered_candidate_lineage.csv",trace,
              ["ticker","cik","concept_code","taxonomy","xbrl_tag","alignment_type","fiscal_year","fiscal_quarter","rule_id",
               "period_start","period_end","filing_date","accession_number","source_record_hash","source_file_hash","reported_value","standardized_candidate_value"])
    write_csv(output/"recovery_same_day_conflicts.csv",conflict_report,[*GROUP_KEY,"filing_date","tags","values","strict_precedence"])
    write_csv(output/"new_company_pending_scope_groups.csv",remaining,["cik","ticker","sector","concept_code","taxonomy","xbrl_tag","policy_code","pending_observations"])
    mode_totals=dict(strict=baseline_meta["mode_totals"]["strict"],provisional=dict(totals))
    meta=dict(methodology=METHOD,source_snapshot_manifest_sha256=baseline_meta["source_snapshot_manifest_sha256"],
              calendar_manifest_sha256=baseline_meta["calendar_manifest_sha256"],
              mapping_audit_manifest_sha256=baseline_meta["mapping_audit_manifest_sha256"],
              configuration_sha256=baseline_meta["configuration_sha256"],
              source_baseline_version_manifest_sha256=file_sha(baseline/"financial_version_manifest.json"),
              source_semantic_recovery_manifest_sha256=file_sha(rule_dir/"semantic_recovery_manifest.json"),
              baseline_version_dir=str(baseline),semantic_rule_dir=str(rule_dir),
              issuer_count=120,reference_quarters=len(quarters),partial_quarters_not_integrated=len(partial),
              provisional_baseline_only=False,new_issuer_provisional_rules_enabled=len(rules.active),
              representative_samples_reproduced=len(required),candidate_decisions=dict(overall),
              recovered_candidate_count=len(trace),remaining_pending_observations=sum(r["pending_observations"] for r in remaining),
              new_company_pending_scope_groups=len(remaining),mode_totals=mode_totals,
              source_version_end_year_window=[2014,2026],approvals_created=0,
              strict_files_identical=True,pilot_outputs_identical=True,
              retrospective_sample_rules=True,network_requests=0,database_modifications=0,
              output_sha256={p.relative_to(output).as_posix():file_sha(p) for p in sorted(output.rglob("*.csv"))})
    (output/"financial_version_manifest.json").write_text(json.dumps(meta,indent=2),encoding="utf-8")
    print("\nRECOVERY DECISION SUMMARY")
    for k,n in sorted(overall.items()):
        print(f"{k}: {n:,}")
    print("\nVERSION SUMMARY")
    print(f"Strict historical versions: {mode_totals['strict']['historical_versions']:,}")
    print(f"Provisional historical versions: {totals['historical_versions']:,}")
    print(f"Provisional candidate-labelled historical versions: {totals['evidence_provisional_candidate']:,}")
    print(f"New recovered candidate observations: {len(trace):,}")
    print(f"Remaining new-company evidence pending: {meta['remaining_pending_observations']:,}")
    print(f"Same-day conflicting candidate groups/dates: {len(conflict_report):,}")
    print(f"Representative samples reproduced: {len(required):,}")
    print("\nVALIDATION SUMMARY")
    print("Strict output files byte-identical: PASSED")
    print("Pilot provisional outputs identical: PASSED")
    print("Recovery sample, calendar, range, and lineage reconciliation: PASSED")
    print("Historical selection and unresolved conflicts: PASSED")
    print("Individual scope approvals: 0")
    print("Database modifications: 0")
    print(f"Output: {output}")
    print("Expanded recovered financial version generation: COMPLETED")


if __name__=="__main__":
    main()
