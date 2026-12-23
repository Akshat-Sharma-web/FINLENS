"""Exact, evidence-preserving reporting-period alignment for the 120-issuer run.

Both evidence modes are isolated in a new immutable output directory. Partial
calendars, unresolved selections, incompatible/ambiguous periods and expired
source intervals are preserved rather than silently converted into quarters.
"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

METHOD="expanded_financial_period_alignment_v1"
VERSION_METHOD="expanded_financial_versions_recovered_v1"
MODES=("strict","provisional")
ROLES=("instant_balance","standalone_quarter","six_month_ytd","nine_month_ytd","annual_total","opening_balance")
SOURCE_KEY=("cik","concept_code","unit","period_start","period_end","version_number")
ALIGN_FIELDS=("fiscal_year","fiscal_quarter","alignment_type","quarter_start","quarter_end",
              "fiscal_year_start","fiscal_year_end","boundary_available_from","calendar_status",
              "annual_calendar_available_from","calendar_method","boundary_source_accession",
              "fiscal_year_label_accession","alignment_status","alignment_available_from",
              "usable_availability_interval","recovery_scope_role","recovery_scope_use")
TRACE_KEY=("cik","concept_code","taxonomy","xbrl_tag","period_start","period_end",
           "accession_number","filing_date","source_record_hash","source_file_hash")


def parse_date(value):
    return None if value is None or value=="" else date.fromisoformat(str(value))


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def canonical(field,value):
    if value is None or value=="":
        return ""
    if field in {"reported_fiscal_year","fiscal_year","fiscal_quarter","version_number","mapping_priority"}:
        d=Decimal(str(value))
        if d!=d.to_integral_value():
            raise ValueError(f"Non-integral {field}: {value}")
        return str(int(d))
    if field in {"individually_verified","usable_availability_interval"}:
        value=str(value).lower()
        if value not in {"true","false"}:
            raise ValueError(f"Invalid boolean {field}.")
        return value
    return str(value)


def source_key(row):
    return tuple(canonical(k,row.get(k)) for k in SOURCE_KEY)


def trace_key(row,rule_field):
    return (row[rule_field],*(canonical(k,row.get(k)) for k in TRACE_KEY))


def build_index(calendar):
    """Same six exact reporting-period associations as the legacy pilot."""
    index=defaultdict(list)
    seen=set()
    for r in calendar:
        fy,q=int(r["fiscal_year"]),int(r["fiscal_quarter"])
        key=(r["cik"],fy,q)
        if key in seen or q not in (1,2,3,4) or not 2015<=fy<=2025:
            raise ValueError(f"Duplicate or invalid fiscal quarter: {key}")
        seen.add(key)
        start,end=parse_date(r["period_start"]),parse_date(r["period_end"])
        fs,fe=parse_date(r["fiscal_year_start"]),parse_date(r["fiscal_year_end"])
        boundary,annual=parse_date(r["boundary_available_from"]),parse_date(r["annual_calendar_available_from"])
        if not fs<=start<=end<=fe or boundary<end or annual<fe:
            raise ValueError("Invalid fiscal calendar dates.")
        if (q==1 and start!=fs) or (q==4 and end!=fe):
            raise ValueError("Quarter/annual boundary mismatch.")
        def register(a,b,role):
            index[(r["cik"],a,b)].append(dict(fiscal_year=fy,fiscal_quarter=q,alignment_type=role,
                 quarter_start=start,quarter_end=end,fiscal_year_start=fs,fiscal_year_end=fe,
                 boundary_available_from=boundary,calendar_status=r["calendar_status"],
                 annual_calendar_available_from=annual,calendar_method=r.get("calendar_method",""),
                 boundary_source_accession=r.get("boundary_source_accession",""),
                 fiscal_year_label_accession=r.get("fiscal_year_label_accession","")))
        register(None,end,"instant_balance")
        register(start,end,"standalone_quarter")
        if q in (2,3,4):
            register(fs,end,{2:"six_month_ytd",3:"nine_month_ytd",4:"annual_total"}[q])
        if q==1:
            register(None,start-timedelta(days=1),"opening_balance")
    return index,seen


def validate_evidence(row,mode,pilot_ciks,active_rules,trace):
    status=row["mapping_status"]
    verified=canonical("individually_verified",row["individually_verified"])
    if status=="strict_accepted":
        expected="individual_evidence" if row["evidence_id"] else "direct_mapping_policy"
        if row["recovery_rule_id"] or row["evidence_level"]!=expected or (verified=="true")!=bool(row["evidence_id"]):
            raise ValueError("Inconsistent strict evidence.")
        return None
    if (status!="provisional_candidate" or mode!="provisional" or verified!="false"
            or row["evidence_id"] or row["evidence_level"]!="representative_sample" or not row["recovery_rule_id"]):
        raise ValueError("Provisional evidence isolation failed.")
    if row["cik"] in pilot_ciks:
        if not row["recovery_rule_id"].startswith("PR"):
            raise ValueError("Unexpected pilot recovery rule ID.")
        return None
    rule=active_rules.get(row["recovery_rule_id"])
    if rule is None or any(row[k]!=rule[k] for k in ("cik","ticker","concept_code","taxonomy","xbrl_tag","policy_code")):
        raise ValueError("Recovered source cannot resolve to scoped rule.")
    if not rule["valid_period_end_from"]<=row["period_end"]<=rule["valid_period_end_to"]:
        raise ValueError("Recovered source outside rule period range.")
    item=trace.get(trace_key(row,"recovery_rule_id"))
    if (item is None or item["alignment_type"]!=rule["alignment_type"]
            or Decimal(item["standardized_candidate_value"])!=Decimal(row["standardized_value"])
            or Decimal(item["reported_value"])!=Decimal(row["reported_value"])):
        raise ValueError("Recovered source lineage cannot resolve exactly.")
    return item


def align_source(row,index,partial_index,mode,pilot_ciks,active_rules,trace):
    """Return matched rows or one audit reason; never alter source availability."""
    start,end=parse_date(row["period_start"]),parse_date(row["period_end"])
    available,until=parse_date(row["available_from"]),parse_date(row["available_until"])
    if end is None or available is None or available<end or (start and start>end) or (until and until<available):
        raise ValueError("Invalid source availability interval or reporting period.")
    if row["selection_status"]!="selected":
        if row["selection_status"]!="ambiguous" or row["mapping_status"]!="unresolved" or row["standardized_value"]:
            raise ValueError("Nonselected financial version is not a preserved unresolved result.")
        return [],"unresolved_selection"
    filed=parse_date(row["filing_date"])
    if (filed is None or not end<=filed<=available or not row["source_record_hash"] or not row["source_file_hash"]
            or not Decimal(row["standardized_value"]).is_finite()):
        raise ValueError("Selected source is unavailable or invalid.")
    scoped=validate_evidence(row,mode,pilot_ciks,active_rules,trace)
    key=(row["cik"],start,end)
    matches=index.get(key,[])
    if not matches:
        if scoped:
            raise ValueError("Recovered source has lost its complete fiscal role.")
        return [],"partial_calendar_not_integrated" if row["cik"] not in pilot_ciks and partial_index.get(key) else "no_exact_calendar_match"
    # Keep legacy pilot behaviour; fail closed on ambiguous expanded roles.
    if row["cik"] not in pilot_ciks:
        by_role=defaultdict(set)
        for m in matches:
            by_role[m["alignment_type"]].add((m["fiscal_year"],m["fiscal_quarter"]))
        valid_roles=set(by_role)-{"opening_balance"}
        if len(valid_roles)>1 or any(len(labels)>1 for labels in by_role.values()):
            if scoped:
                raise ValueError("Recovered observation has ambiguous fiscal role.")
            return [],"ambiguous_calendar_match"
    if scoped:
        primary=[m for m in matches if m["alignment_type"]==scoped["alignment_type"]]
        if len(primary)!=1 or (primary[0]["fiscal_year"],primary[0]["fiscal_quarter"])!=(int(scoped["fiscal_year"]),int(scoped["fiscal_quarter"])):
            raise ValueError("Recovered financial role or fiscal label differs from candidate trace.")
        # An instant ending balance may also be reused as the next FY opening
        # balance. This is a supporting role, not a new primary recovery rule.
        matches=[m for m in matches if m in primary or
                 (scoped["alignment_type"]=="instant_balance" and m["alignment_type"]=="opening_balance")]
    out=[]
    for m in matches:
        aligned_from=max(available,m["boundary_available_from"])
        usable=until is None or aligned_from<=until
        out.append(dict(**row,**m,alignment_status="matched",alignment_available_from=aligned_from,
                        usable_availability_interval=usable,
                        recovery_scope_role=scoped["alignment_type"] if scoped else "",
                        recovery_scope_use=("opening_balance_reuse" if m["alignment_type"]=="opening_balance"
                                            else "exact_recovery_role") if scoped else ""))
    return out,"matched"


def compare_pilot(before,after,aligned):
    fields=(*SOURCE_KEY,"fiscal_year","fiscal_quarter","alignment_type") if aligned else SOURCE_KEY
    if not before and not after:
        return 0
    if not before or not after:
        raise ValueError("Pilot alignment cardinality differs.")
    archived_fields=list(before[0])
    if any(k not in after[0] for k in archived_fields):
        raise ValueError("Pilot archived columns missing.")
    def keyed(rows):
        result={}
        for r in rows:
            key=tuple(canonical(k,r.get(k)) for k in fields)
            if key in result:
                raise ValueError("Duplicate pilot alignment comparison key.")
            result[key]=tuple(canonical(k,r.get(k)) for k in archived_fields)
        return result
    a,b=keyed(before),keyed(after)
    if a!=b:
        diff=sorted(k for k in a.keys()|b.keys() if a.get(k)!=b.get(k))
        raise ValueError(f"Pilot alignment mismatch: {diff[:3]}")
    return len(a)


def report_mode(versions,index,partial_index,mode,pilot_ciks,active_rules,trace):
    counts=Counter()
    company_counts=defaultdict(Counter)
    concepts=defaultdict(Counter)
    aligned=[]
    unmatched=[]
    seen=set()
    aligned_keys=set()
    for row in versions:
        sk=source_key(row)
        if sk in seen:
            raise ValueError(f"Duplicate source version: {sk}")
        seen.add(sk)
        cc=company_counts[row["cik"]]
        concept=concepts[row["concept_code"]]
        for c in (counts,cc,concept):
            c["input_versions"]+=1
        matches,reason=align_source(row,index,partial_index,mode,pilot_ciks,active_rules,trace)
        if not matches:
            unmatched.append(dict(row,alignment_status=reason))
            for c in (counts,cc,concept):
                c[reason]+=1
                c["unmatched_source_versions"]+=1
            continue
        for c in (counts,cc,concept):
            c["matched_source_versions"]+=1
            if len(matches)>1:c["multiple_role_versions"]+=1
        for m in matches:
            k=(*sk,m["fiscal_year"],m["fiscal_quarter"],m["alignment_type"])
            if k in aligned_keys:
                raise ValueError(f"Duplicate aligned role: {k}")
            aligned_keys.add(k)
            aligned.append(m)
            for c in (counts,cc,concept):
                c["aligned_rows"]+=1
                c[m["alignment_type"]]+=1
                c["evidence_"+m["mapping_status"]]+=1
                c["usable_rows" if m["usable_availability_interval"] else "expired_before_alignment"]+=1
                if m["usable_availability_interval"]:
                    c["usable_evidence_"+m["mapping_status"]]+=1
    if (counts["input_versions"]!=counts["matched_source_versions"]+len(unmatched)
            or counts["aligned_rows"]!=counts["usable_rows"]+counts["expired_before_alignment"]
            or counts["aligned_rows"]!=sum(counts[k] for k in ROLES)
            or counts["aligned_rows"]!=len(aligned)):
        raise ValueError("Financial alignment reconciliation failed.")
    return aligned,unmatched,counts,company_counts,concepts


def main():
    from src.preprocessing.flatten_facts import PROJECT_ROOT,load_expanded_snapshot,file_sha,require_hash
    from src.preprocessing.audit_expanded_mapping_coverage import load_calendar,period_index,write_csv
    from src.preprocessing.generate_expanded_financial_versions import FILES
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run",type=Path,required=True)
    parser.add_argument("--calendar-dir",type=Path,required=True)
    parser.add_argument("--version-dir",type=Path,required=True)
    args=parser.parse_args()
    snapshot=load_expanded_snapshot(args.expanded_run)
    calendar_dir,calendar,partial,calendar_meta=load_calendar(args.calendar_dir,snapshot)
    index,quarter_keys=build_index(calendar)
    partial_index,partial_keys=period_index(partial,partial=True)
    if quarter_keys & partial_keys:
        raise ValueError("Partial and complete fiscal keys overlap.")
    version_dir=args.version_dir if args.version_dir.is_absolute() else PROJECT_ROOT/args.version_dir
    vm=json.loads((version_dir/"financial_version_manifest.json").read_text(encoding="utf-8"))
    if (vm["methodology"]!=VERSION_METHOD or vm["issuer_count"]!=120 or vm["reference_quarters"]!=len(calendar)
            or vm["source_snapshot_manifest_sha256"]!=file_sha(snapshot.run_dir/"snapshot_manifest.json")
            or vm["calendar_manifest_sha256"]!=file_sha(calendar_dir/"calendar_manifest.json")
            or vm["approvals_created"]!=0 or not vm["strict_files_identical"] or not vm["pilot_outputs_identical"]):
        raise ValueError("Recovered version manifest does not match expanded source/calendars.")
    for name,h in vm["output_sha256"].items():
        require_hash(version_dir/name,h,name)
    for name,h in vm["configuration_sha256"].items():
        require_hash(PROJECT_ROOT/"config"/name,h,name)
    rule_dir=Path(vm["semantic_rule_dir"])
    if not rule_dir.is_absolute():rule_dir=PROJECT_ROOT/rule_dir
    require_hash(rule_dir/"semantic_recovery_manifest.json",vm["source_semantic_recovery_manifest_sha256"],"semantic recovery manifest")
    rule_meta=json.loads((rule_dir/"semantic_recovery_manifest.json").read_text(encoding="utf-8"))
    require_hash(rule_dir/"expanded_recovery_rules.csv",rule_meta["output_sha256"]["expanded_recovery_rules.csv"],"expanded scoped rules")
    active_rules={r["rule_id"]:r for r in read_csv(rule_dir/"expanded_recovery_rules.csv") if r["recovery_status"]=="provisional"}
    if len(active_rules)!=vm["new_issuer_provisional_rules_enabled"]:
        raise ValueError("Enabled scoped rule count mismatch.")
    trace_rows=read_csv(version_dir/"recovered_candidate_lineage.csv")
    trace={trace_key(r,"rule_id"):r for r in trace_rows}
    if len(trace)!=len(trace_rows) or len(trace)!=vm["recovered_candidate_count"]:
        raise ValueError("Duplicate or missing recovered candidate lineage.")
    registry={r["cik"]:r for r in snapshot.registry}
    pilots=set(snapshot.pilot_manifest)
    output=PROJECT_ROOT/"data"/"processed"/"aligned_financials_expanded"/snapshot.raw_dir.name/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output.mkdir(parents=True,exist_ok=False)
    old_dirs={"strict":PROJECT_ROOT/"data"/"processed"/"aligned_financials",
              "provisional":PROJECT_ROOT/"data"/"processed"/"aligned_financials_provisional"}
    input_columns=FILES["historical_financial_versions.csv"]
    counts_by_mode={}
    pilot_reconciliations={}
    pilot_hashes={}
    print("="*70)
    print("FINLENS EXPANDED FINANCIAL REPORTING PERIOD ALIGNMENT")
    print("="*70)
    print(f"Complete fiscal quarters: {len(calendar):,}/{calendar_meta['expected_quarters']:,}")
    print(f"Partial quarter candidates excluded: {len(partial):,}")
    for mode in MODES:
        print(f"\nProcessing {mode}...",flush=True)
        versions=read_csv(version_dir/mode/"historical_financial_versions.csv")
        if len(versions)!=vm["mode_totals"][mode]["historical_versions"]:
            raise ValueError("Historical input count differs from version manifest.")
        if any(r["cik"] not in registry or r["ticker"]!=registry[r["cik"]]["ticker"] for r in versions):
            raise ValueError("Out-of-cohort financial observation.")
        aligned,unmatched,counts,cc,concepts=report_mode(versions,index,partial_index,mode,pilots,active_rules,trace)
        for filename,rows,matched in (("aligned_financial_versions.csv",aligned,True),
                                      ("unmatched_financial_versions.csv",unmatched,False)):
            old_path=old_dirs[mode]/filename
            pilot_hashes[str(old_path)]=file_sha(old_path)
            pilot_reconciliations[mode+"/"+filename]=compare_pilot(read_csv(old_path),
                [r for r in rows if r["cik"] in pilots],matched)
        location=output/mode
        location.mkdir()
        write_csv(location/"aligned_financial_versions.csv",aligned,[*input_columns,*ALIGN_FIELDS])
        write_csv(location/"unmatched_financial_versions.csv",unmatched,[*input_columns,"alignment_status"])
        count_fields=sorted(set(counts)|set(ROLES))
        company_rows=[dict(cik=cik,ticker=c["ticker"],sector=c["sector"],**{k:cc[cik][k] for k in count_fields})
                      for cik,c in sorted(registry.items())]
        write_csv(location/"alignment_company_summary.csv",company_rows)
        write_csv(location/"alignment_concept_summary.csv",
                  [dict(concept_code=code,**{k:c[k] for k in count_fields}) for code,c in sorted(concepts.items())])
        counts_by_mode[mode]=dict(counts)
        for k,n in sorted(counts.items()):print(f"  {k}: {n:,}")
        print(f"  Source alignment rate: {counts['matched_source_versions']/counts['input_versions']*100:.2f}%")
        del aligned,unmatched,versions
    for name,h in vm["output_sha256"].items():require_hash(version_dir/name,h,name)
    for path,h in pilot_hashes.items():require_hash(Path(path),h,"archived pilot alignment")
    manifest=dict(methodology=METHOD,source_snapshot_manifest_sha256=vm["source_snapshot_manifest_sha256"],
                  calendar_manifest_sha256=vm["calendar_manifest_sha256"],
                  financial_version_manifest_sha256=file_sha(version_dir/"financial_version_manifest.json"),
                  semantic_recovery_manifest_sha256=vm["source_semantic_recovery_manifest_sha256"],
                  version_dir=str(version_dir),calendar_dir=str(calendar_dir),
                  configuration_sha256=vm["configuration_sha256"],issuer_count=120,
                  complete_quarters=len(calendar),expected_quarters=calendar_meta["expected_quarters"],
                  partial_quarters_excluded=len(partial),mode_counts=counts_by_mode,
                  pilot_alignment_reconciliations=pilot_reconciliations,pilot_alignment_sha256=pilot_hashes,
                  evidence_approvals=0,financial_values_modified=0,database_modifications=0,network_requests=0,
                  output_sha256={p.relative_to(output).as_posix():file_sha(p) for p in sorted(output.rglob("*.csv"))})
    (output/"alignment_manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    print("\nVALIDATION SUMMARY")
    print("Input version and calendar manifest: PASSED")
    print("Exact reporting-period and role-restricted recovery alignment: PASSED")
    print("Source and duplicate alignment reconciliation: PASSED")
    print("Availability interval enforcement: PASSED")
    for name,n in pilot_reconciliations.items():print(f"Pilot {name}: {n:,} rows reconciled")
    print("Partial, ambiguous and expired observations preserved; no imputation.")
    print("Financial values modified: 0")
    print("Database modifications: 0")
    print(f"Output: {output}")
    print("Expanded financial period alignment: COMPLETED")


if __name__=="__main__":
    main()
