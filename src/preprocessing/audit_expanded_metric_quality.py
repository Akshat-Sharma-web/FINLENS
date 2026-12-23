"""Read-only expanded FINLENS metric coverage and analytical readiness audit.

Reconciles the immutable metric run and date-valid versions. Retains all
120 x 44 intended company-quarter labels, including incomplete calendars.
Screens only input eligibility of the existing 13 rules; does not score risk.
"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

try:
    from src.preprocessing import calculate_expanded_financial_metrics as engine
except ImportError:
    import calculate_expanded_financial_metrics as engine

METHOD = "expanded_metric_quality_audit_v1"
MODES = ("strict", "provisional")
RULES = (
    ("VR001", "profitability", "operating_margin", "below"),
    ("VR002", "profitability", "net_profit_margin", "below"),
    ("VR003", "liquidity", "current_ratio", "below"),
    ("VR004", "liquidity", "cash_ratio", "below"),
    ("VR005", "cash_flow", "free_cash_flow", "below"),
    ("VR006", "cash_flow", "operating_cash_flow_margin", "below"),
    ("VR007", "leverage", "interest_coverage", "below"),
    ("VR008", "leverage", "liabilities_to_assets", "above"),
    ("VR009", "earnings_quality", "earnings_cash_divergence", "above"),
    ("VR010", "profitability", "operating_margin", "yoy_drop_absolute"),
    ("VR011", "liquidity", "current_ratio", "yoy_drop_relative"),
    ("VR012", "efficiency", "inventory_turnover", "yoy_drop_relative"),
    ("VR013", "efficiency", "cash_conversion_cycle", "yoy_rise_absolute"),
)
read_csv = engine.read_csv
write_csv = engine.write_csv
day = engine.day
boolean = engine.bool_field
metric_key = engine.metric_key
calendar_key = engine.calendar_key


def percent(n, d):
    return round(100 * n / d, 2) if d else ""


def unique_index(rows, key, label):
    result = {}
    for row in rows:
        k = key(row)
        if k in result:
            raise ValueError(f"Duplicate {label}: {k}")
        result[k] = row
    return result


def version_key(row):
    return (*metric_key(row), int(row["version_number"]))


def as_of(versions, cutoff):
    if cutoff is None:
        return None
    matched = [r for r in versions if day(r["available_from"]) <= cutoff
               and (not r["available_until"] or cutoff <= day(r["available_until"]))]
    if len(matched) > 1:
        raise ValueError("Overlapping point-in-time metric versions.")
    return matched[0] if matched else None


def expected_keys(registry, definitions):
    return {(cik, year, quarter, code) for cik in registry
            for year in range(2015, 2026) for quarter in (1, 2, 3, 4)
            for code in definitions}


def calendar_status(ck, calendar, partial):
    return "complete" if ck in calendar else (
        "partial_calendar_not_integrated" if ck in partial else "missing_complete_calendar")


def validate_history(rows, registry, calendar, definitions, pilots, mode):
    exact = unique_index(rows, version_key, "metric version")
    groups = defaultdict(list)
    for key, row in exact.items():
        ck, code = key[:3], key[3]
        cal = calendar.get(ck)
        d = definitions.get(code)
        if (cal is None or ck[0] not in registry or d is None or not d["enabled"]
                or row["ticker"] != registry[ck[0]]["ticker"]
                or row["metric_unit"] != d["unit"] or row["metric_category"] != d["category"]
                or day(row["period_start"]) != cal["period_start"] or day(row["period_end"]) != cal["period_end"]):
            raise ValueError(f"Metric outside valid calendar, identity or definition: {key}")
        start, stop = day(row["available_from"]), day(row["available_until"])
        if start is None or start < cal["boundary_available_from"] or (stop is not None and stop < start):
            raise ValueError(f"Invalid metric availability: {key}")
        if not Decimal(row["metric_value"]).is_finite():
            raise ValueError("Nonfinite metric value.")
        primary = boolean(row["contains_provisional_inputs"])
        comparison = boolean(row["contains_provisional_comparison_inputs"])
        reasons = json.loads(row["quality_reasons"])
        if (row["quality_status"] not in ("clean", "flagged")
                or bool(reasons) != (row["quality_status"] == "flagged")
                or (primary and row["quality_status"] != "flagged")
                or (mode == "strict" and (primary or comparison))):
            raise ValueError(f"Inconsistent metric quality/evidence: {key}")
        lineage = json.loads(row["source_lineage"])
        if len(lineage) != int(row["source_count"]) or [s["input_name"] for s in lineage] != d["inputs"]:
            raise ValueError(f"Metric lineage arity or operands mismatch: {key}")
        found_provisional = False
        for source in lineage:
            name = source["input_name"]
            src_ck = calendar_key(source)
            wanted = (engine.base.previous_quarter_key(ck) if name.endswith("@prev") else ck)
            src_cal = calendar.get(wanted)
            if (src_ck != wanted or src_cal is None or source["concept_code"] != name.removesuffix("@prev")
                    or source["unit"] != "USD" or day(source["period_end"]) != src_cal["period_end"]):
                raise ValueError(f"Wrong metric accounting operand: {key}")
            if name.endswith("@prev") and src_cal["period_end"] + timedelta(days=1) != cal["period_start"]:
                raise ValueError("Noncontinuous prior-quarter metric operand.")
            a, b = day(source["available_from"]), day(source["available_until"])
            if a is None or a > start or (b is not None and (stop is None or stop > b)):
                raise ValueError(f"Metric source unavailable throughout metric interval: {key}")
            if source["mapping_status"] not in ("strict_accepted", "provisional_candidate"):
                raise ValueError("Invalid mapping status in metric lineage.")
            found_provisional |= source["mapping_status"] == "provisional_candidate"
        if found_provisional != primary:
            raise ValueError("Metric provisional label disagrees with lineage.")
        if code not in CORE_CODES and (mode != "provisional" or ck[0] not in pilots or not primary):
            raise ValueError("Supplemental metric outside archived pilot scope.")
        groups[key[:4]].append(row)
    for key, versions in groups.items():
        versions.sort(key=lambda r: int(r["version_number"]))
        for i, row in enumerate(versions, 1):
            if int(row["version_number"]) != i:
                raise ValueError(f"Noncontiguous metric version numbers: {key}")
        for old, new in zip(versions, versions[1:]):
            if not old["available_until"] or day(old["available_until"]) >= day(new["available_from"]):
                raise ValueError("Overlapping metric availability intervals.")
    return groups


def validate_snapshots(groups, original, latest):
    expected_original = {version_key(v[0]): v[0] for v in groups.values()}
    expected_latest = {version_key(r): r for v in groups.values() for r in v if not r["available_until"]}
    if unique_index(original, version_key, "original snapshot") != expected_original:
        raise ValueError("Original metric snapshot differs from version history.")
    if unique_index(latest, version_key, "latest snapshot") != expected_latest:
        raise ValueError("Latest metric snapshot differs from open versions.")
    return {k[:4]: r for k, r in expected_latest.items()}


def validate_readiness(rows, registry, calendar, partial, definitions, groups, latest):
    lookup = unique_index(rows, metric_key, "readiness")
    expected = expected_keys(registry, definitions)
    if set(lookup) != expected:
        raise ValueError("Readiness grid differs from complete intended cohort.")
    cutoff = {}
    for k, row in lookup.items():
        ck, code = k[:3], k[3]
        cal = calendar.get(ck)
        state = calendar_status(ck, calendar, partial)
        versions = groups.get(k, [])
        evaluation = cal["period_end"] + timedelta(days=engine.PIT_DAYS) if cal else None
        d = definitions[code]
        selected = as_of(versions, evaluation)
        if selected is not None:
            cutoff[k] = selected
        expected_status = ("available" if selected is not None else
                           state if cal is None else
                           "scope_verification_required" if not d["enabled"] else
                           "unavailable_at_cutoff" if versions else "no_calculable_version")
        if (row["ticker"] != registry[ck[0]]["ticker"] or row["calendar_coverage_status"] != state
                or day(row["period_end"]) != (cal["period_end"] if cal else None)
                or day(row["evaluation_date"]) != evaluation
                or int(row["historical_versions"]) != len(versions)
                or boolean(row["available"]) != (k in latest)
                or (row["status"] == "available") != (k in latest)
                or boolean(row["available_at_cutoff"]) != bool(selected)
                or row["cutoff_status"] != expected_status):
            raise ValueError(f"Readiness differs from history/calendar: {k}")
        if cal is None and (row["status"] != state or versions):
            raise ValueError(f"Missing calendar improperly evaluated: {k}")
        if cal is not None and not d["enabled"] and (versions or row["status"] != "scope_verification_required"):
            raise ValueError("Disabled metric unexpectedly assessed.")
        if selected is None:
            if any(row[f] for f in ("cutoff_version_number","cutoff_contains_provisional_inputs",
                                    "cutoff_contains_provisional_comparison_inputs")):
                raise ValueError("Unavailable metric has invented cutoff metadata.")
        elif (int(row["cutoff_version_number"]) != int(selected["version_number"])
                or boolean(row["cutoff_contains_provisional_inputs"]) != boolean(selected["contains_provisional_inputs"])
                or boolean(row["cutoff_contains_provisional_comparison_inputs"]) != boolean(selected["contains_provisional_comparison_inputs"])):
            raise ValueError(f"Cutoff selection/evidence does not match active version: {k}")
    return lookup, cutoff


CORE_CODES = {d["metric_code"] for d in engine.definitions_for("strict")}


def read_definitions(rows, mode):
    definitions = unique_index(rows, lambda r:r["metric_code"], "metric definition")
    expected = {d["metric_code"]:d for d in engine.definitions_for(mode)}
    if set(definitions) != set(expected):
        raise ValueError("Metric definitions differ from the validated engine.")
    result = {}
    for code,d in expected.items():
        r = definitions[code]
        inputs = json.loads(r["required_inputs"])
        if (r["category"] != d["category"] or r["unit"] != d["unit"] or inputs != d["inputs"]
                or boolean(r["enabled"]) != (d["formula"] is not None) or r["methodology_note"] != d["note"]):
            raise ValueError(f"Metric definition mismatch: {code}")
        result[code] = dict(category=d["category"], unit=d["unit"], enabled=d["formula"] is not None, inputs=inputs)
    return result


COUNT_FIELDS = ("expected", "complete_calendar", "partial_calendar", "missing_calendar",
                "enabled", "enabled_complete_calendar", "latest", "at_cutoff", "cutoff_flagged",
                "cutoff_provisional", "cutoff_comparison_provisional", "cutoff_clean",
                "latest_flagged", "latest_provisional", "latest_comparison_provisional")


def counts_for(row, latest, cutoff, enabled):
    c = Counter(expected=1, enabled=int(enabled))
    state = row["calendar_coverage_status"]
    c[{"complete":"complete_calendar", "partial_calendar_not_integrated":"partial_calendar",
       "missing_complete_calendar":"missing_calendar"}[state]] += 1
    c["enabled_complete_calendar"] += int(enabled and state == "complete")
    for prefix, selected in (("latest", latest), ("cutoff", cutoff)):
        if selected is not None:
            c["at_cutoff" if prefix == "cutoff" else "latest"] += 1
            c[prefix + "_flagged"] += selected["quality_status"] == "flagged"
            c[prefix + "_provisional"] += boolean(selected["contains_provisional_inputs"])
            c[prefix + "_comparison_provisional"] += boolean(selected["contains_provisional_comparison_inputs"])
            if prefix == "cutoff":
                c["cutoff_clean"] += selected["quality_status"] == "clean"
    return c


def coverage_counts(c):
    result = {k:c[k] for k in COUNT_FIELDS}
    result.update(latest_coverage_pct=percent(c["latest"],c["expected"]),
                  cutoff_coverage_pct=percent(c["at_cutoff"],c["expected"]),
                  cutoff_complete_calendar_pct=percent(c["at_cutoff"],c["complete_calendar"]),
                  cutoff_enabled_complete_pct=percent(c["at_cutoff"],c["enabled_complete_calendar"]))
    if (c["expected"] != c["complete_calendar"] + c["partial_calendar"] + c["missing_calendar"]
            or c["at_cutoff"] != c["cutoff_flagged"] + c["cutoff_clean"]
            or max(c["at_cutoff"],c["latest"]) > c["enabled_complete_calendar"]):
        raise ValueError("Coverage denominators failed reconciliation.")
    return result


def coverage_reports(mode, registry, definitions, readiness, latest, cutoff):
    dimensions = defaultdict(Counter)
    missing = Counter()
    reasons = Counter()
    company_quarter = defaultdict(Counter)
    for key,row in readiness.items():
        cik,year,q,code = key
        reg = registry[cik]
        sector = reg["sector"]
        c = counts_for(row, latest.get(key), cutoff.get(key), definitions[code]["enabled"])
        dimensions[("metric",code)] += c
        for basis in (("all","core") if code in CORE_CODES else ("all",)):
            for name, group in (("cohort", "all_companies"), ("sector", sector),
                                ("company", cik), ("year", year), ("sector_year", (sector,year))):
                dimensions[(name,basis,group)] += c
            company_quarter[(basis,cik,year,q)] += c
        if row["status"] != "available":
            missing[(sector,code,"latest",row["status"])] += 1
        if row["cutoff_status"] != "available":
            missing[(sector,code,"cutoff",row["cutoff_status"])] += 1
        if key in cutoff:
            for reason in json.loads(cutoff[key]["quality_reasons"]):
                reasons[(sector,code,reason)] += 1
    metric = [dict(dataset_mode=mode,metric_code=code,category=definitions[code]["category"],
                   definition_enabled=definitions[code]["enabled"],metric_scope="core" if code in CORE_CODES else "pilot_supplemental",
                   **coverage_counts(dimensions[("metric",code)])) for code in sorted(definitions)]
    overall=[]
    for k,c in dimensions.items():
        if k[0]=="metric":continue
        level,basis,group=k
        cik=group if level=="company" else ""
        sector=registry[cik]["sector"] if cik else group if level=="sector" else group[0] if level=="sector_year" else ""
        year=group if level=="year" else group[1] if level=="sector_year" else ""
        overall.append(dict(dataset_mode=mode,level=level,metric_basis=basis,cik=cik,
                            ticker=registry[cik]["ticker"] if cik else "",sector=sector,fiscal_year=year,
                            **coverage_counts(c)))
    cq=[dict(dataset_mode=mode,metric_basis=basis,cik=cik,ticker=registry[cik]["ticker"],
             sector=registry[cik]["sector"],fiscal_year=year,fiscal_quarter=q,**coverage_counts(c))
        for (basis,cik,year,q),c in sorted(company_quarter.items())]
    missing_rows=[dict(dataset_mode=mode,sector=s,metric_code=code,snapshot=view,status=status,combinations=n)
                  for (s,code,view,status),n in sorted(missing.items())]
    quality_rows=[dict(dataset_mode=mode,sector=s,metric_code=code,quality_reason=r,cutoff_combinations=n)
                  for (s,code,r),n in sorted(reasons.items())]
    return metric,overall,cq,missing_rows,quality_rows


def reconcile_coverage_file(rows, actual, key):
    old = unique_index(rows,key,"existing coverage summary")
    new = unique_index(actual,key,"independent coverage summary")
    if old.keys()!=new.keys():
        raise ValueError("Coverage report key mismatch.")
    for k,row in old.items():
        for field,value in row.items():
            if field not in new[k]:
                raise ValueError(f"Unknown coverage summary column {field}")
            current=new[k][field]
            if field in {"cik","ticker","sector","metric_code"}:
                same=str(value)==str(current)
            elif value=="" or current=="":
                same=value==current
            else:
                same=Decimal(str(value))==Decimal(str(current))
            if not same:
                raise ValueError(f"Coverage summary mismatch: {k} / {field}")


def transition(strict, provisional):
    if strict is None and provisional is None:return "both_unavailable"
    if strict is None:return "provisional_only"
    if provisional is None:return "strict_only"
    return "both_equal" if Decimal(strict["metric_value"])==Decimal(provisional["metric_value"]) else "both_different"


def comparison_reports(registry, readiness, strict_latest, provisional_latest, strict_cutoff, provisional_cutoff):
    counts=Counter(); exceptions=[]
    for key,r in readiness.items():
        cik,year,q,code=key
        sector=registry[cik]["sector"]
        for snapshot,a,b in (("latest",strict_latest,provisional_latest),("cutoff",strict_cutoff,provisional_cutoff)):
            x,y=a.get(key),b.get(key)
            status=transition(x,y)
            counts[(snapshot,sector,code,status)]+=1
            if status in ("strict_only","both_different"):
                exceptions.append(dict(snapshot=snapshot,cik=cik,ticker=registry[cik]["ticker"],sector=sector,
                                       fiscal_year=year,fiscal_quarter=q,metric_code=code,status=status,
                                       strict_value=x["metric_value"] if x else "",
                                       provisional_value=y["metric_value"] if y else "",
                                       strict_version=x["version_number"] if x else "",
                                       provisional_version=y["version_number"] if y else "",
                                       provisional_contains_provisional_inputs=y["contains_provisional_inputs"] if y else ""))
    return [dict(snapshot=snapshot,sector=s,metric_code=code,transition=status,combinations=n)
            for (snapshot,s,code,status),n in sorted(counts.items())],exceptions


def screen_inputs(ck, rule, calendar, partial, groups):
    _,_,metric,kind=rule
    cal=calendar.get(ck)
    if cal is None:return calendar_status(ck,calendar,partial),False,False
    cutoff=cal["period_end"]+timedelta(days=engine.PIT_DAYS)
    curr=as_of(groups.get((*ck,metric),[]),cutoff)
    if curr is None:return "missing_current_metric",False,False
    operands=[curr]
    if kind.startswith("yoy_"):
        prior_ck=(ck[0],ck[1]-1,ck[2])
        # SQL pilot rule selects prior year's metric at CURRENT evaluation date.
        prior=as_of(groups.get((*prior_ck,metric),[]),cutoff) if prior_ck in calendar else None
        if prior is None:return "missing_prior_metric",False,False
        if kind=="yoy_drop_relative" and Decimal(prior["metric_value"])<=0:
            return "nonpositive_prior_baseline",False,False
        operands.append(prior)
    return ("assessable",any(r["quality_status"]=="flagged" for r in operands),
            any(boolean(r["contains_provisional_inputs"]) for r in operands))


def screen_coverage(mode,registry,calendar,partial,groups):
    by=Counter(); totals=[]
    for cik,reg in sorted(registry.items()):
        for year in range(2015,2026):
            for q in (1,2,3,4):
                ck=(cik,year,q)
                domains=set()
                assessed=flagged=provisional=0
                for rule in RULES:
                    code,domain,_,_=rule
                    status,flag,prov=screen_inputs(ck,rule,calendar,partial,groups)
                    by[(reg["sector"],code,domain,status)]+=1
                    if status=="assessable":
                        assessed+=1; flagged+=int(flag); provisional+=int(prov); domains.add(domain)
                totals.append(dict(dataset_mode=mode,cik=cik,ticker=reg["ticker"],sector=reg["sector"],
                                   fiscal_year=year,fiscal_quarter=q,
                                   calendar_coverage_status=calendar_status(ck,calendar,partial),
                                   expected_rules=len(RULES),assessable_rules=assessed,
                                   unassessed_rules=len(RULES)-assessed,assessable_domains=len(domains),
                                   flagged_assessable_rules=flagged,provisional_assessable_rules=provisional))
    report=[dict(dataset_mode=mode,sector=s,rule_code=code,domain=d,input_status=status,combinations=n)
            for (s,code,d,status),n in sorted(by.items())]
    if sum(by.values())!=len(registry)*44*len(RULES):raise ValueError("Screening readiness does not reconcile.")
    return report,totals


def check_manifest_counts(mode, manifest, definitions, calendar, history, original, latest, cutoff, readiness):
    expected=dict(core_metrics=len(CORE_CODES), supplemental_metrics=len(definitions)-len(CORE_CODES),
                  expected_metric_combinations=len(readiness),complete_calendar_combinations=len(calendar)*len(definitions),
                  historical_metric_versions=len(history),original_metric_observations=len(original),
                  latest_metric_observations=len(latest),available_at_cutoff=len(cutoff),
                  flagged_latest_metrics=sum(r["quality_status"]=="flagged" for r in latest.values()),
                  provisional_latest_metrics=sum(boolean(r["contains_provisional_inputs"]) for r in latest.values()),
                  provisional_comparison_latest_metrics=sum(boolean(r["contains_provisional_comparison_inputs"]) for r in latest.values()))
    if any(manifest["mode_counts"][mode][k]!=v for k,v in expected.items()):
        raise ValueError("Metric manifest totals do not reconcile.")
    return expected


def verify_inputs(root, metric_dir, snapshot, calendar_dir, meta, metric_manifest):
    from src.preprocessing.flatten_facts import file_sha,require_hash
    if (metric_manifest["methodology"]!=engine.METHOD or metric_manifest["issuer_count"]!=120
            or metric_manifest["source_snapshot_manifest_sha256"]!=file_sha(snapshot.run_dir/"snapshot_manifest.json")
            or metric_manifest["calendar_manifest_sha256"]!=file_sha(calendar_dir/"calendar_manifest.json")
            or metric_manifest["complete_quarters"]!=meta["generated_quarters"]
            or metric_manifest["expected_quarters"]!=meta["expected_quarters"]
            or metric_manifest["partial_quarters_excluded"]!=meta["partial_quarter_candidates_not_integrated"]
            or metric_manifest["evaluation_lag_days"]!=engine.PIT_DAYS
            or any(metric_manifest[k]!=0 for k in ("evidence_approvals","missing_values_imputed","database_modifications","network_requests"))):
        raise ValueError("Metric manifest is not the selected expanded run.")
    qd=Path(metric_manifest["quarterly_dir"])
    if not qd.is_absolute():qd=root/qd
    require_hash(qd/"quarterly_conversion_manifest.json",metric_manifest["quarterly_conversion_manifest_sha256"],"quarterly manifest")
    qm=json.loads((qd/"quarterly_conversion_manifest.json").read_text(encoding="utf-8"))
    for k in ("alignment_manifest_sha256","financial_version_manifest_sha256","semantic_recovery_manifest_sha256",
              "source_snapshot_manifest_sha256","calendar_manifest_sha256","configuration_sha256"):
        if qm[k]!=metric_manifest[k]:raise ValueError(f"Quarterly run provenance mismatch: {k}")
    for name,h in metric_manifest["configuration_sha256"].items():require_hash(root/"config"/name,h,name)
    for name,h in metric_manifest["pilot_metric_sha256"].items():require_hash(Path(name),h,"pilot metric archive")
    for mode in MODES:
        for name in (*engine.METRIC_FILES,"metric_readiness.csv","metric_definitions.csv","metric_coverage.csv",
                     "company_metric_coverage.csv","sector_metric_coverage.csv"):
            if f"{mode}/{name}" not in metric_manifest["output_sha256"]:raise ValueError("Missing metric output hash.")
    for name,h in metric_manifest["output_sha256"].items():require_hash(metric_dir/name,h,name)
    require_hash(root/"data"/"processed"/"debt_recovery"/"historical_debt_versions.csv",
                 metric_manifest["pilot_debt_source_sha256"],"pilot-only debt source")


def main():
    from src.preprocessing.flatten_facts import PROJECT_ROOT,load_expanded_snapshot,file_sha,require_hash
    from src.preprocessing.audit_expanded_mapping_coverage import load_calendar
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run",type=Path,required=True)
    parser.add_argument("--calendar-dir",type=Path,required=True)
    parser.add_argument("--metric-dir",type=Path,required=True)
    args=parser.parse_args()
    snapshot=load_expanded_snapshot(args.expanded_run)
    cd,cal_rows,partial_rows,cm=load_calendar(args.calendar_dir,snapshot)
    md=args.metric_dir if args.metric_dir.is_absolute() else PROJECT_ROOT/args.metric_dir
    mp=md/"metric_manifest.json"
    mh=file_sha(mp)
    mm=json.loads(mp.read_text(encoding="utf-8"))
    verify_inputs(PROJECT_ROOT,md,snapshot,cd,cm,mm)
    registry=unique_index(snapshot.registry,lambda r:r["cik"],"cohort company")
    pilots=set(snapshot.pilot_manifest)
    calendar=engine.prepare_calendar(cal_rows,registry)
    partial={calendar_key(r) for r in partial_rows}
    if len(registry)!=120 or set(Counter(r["sector"] for r in registry.values()).values())!={40} or len(set(r["sector"] for r in registry.values()))!=3:
        raise ValueError("Expected balanced 120-company cohort.")
    if len(partial)!=len(partial_rows) or set(calendar)&partial or len(pilots)!=6:
        raise ValueError("Invalid complete/partial/pilot references.")
    for key in partial:
        if key[0] not in registry or not 2015<=key[1]<=2025 or key[2] not in (1,2,3,4):
            raise ValueError("Partial quarter outside cohort.")
    out=PROJECT_ROOT/"reports"/"data_quality"/"expanded_metric_quality"/snapshot.raw_dir.name/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out.mkdir(parents=True,exist_ok=False)
    print("="*70)
    print("FINLENS EXPANDED METRIC COVERAGE AND QUALITY REVIEW")
    print("="*70)
    print(f"Companies: {len(registry)} | Intended quarters: {len(registry)*44:,} | Complete: {len(calendar):,} | Partial excluded: {len(partial):,}")
    all_reports=defaultdict(list); mode_counts={}; selected={}
    def compact(row):
        return {k:row[k] for k in ("metric_value","version_number","contains_provisional_inputs")}
    for mode in MODES:
        print(f"\nReviewing {mode}...",flush=True)
        folder=md/mode
        definitions=read_definitions(read_csv(folder/"metric_definitions.csv"),mode)
        history=read_csv(folder/engine.METRIC_FILES[0])
        original=read_csv(folder/engine.METRIC_FILES[1])
        latest_rows=read_csv(folder/engine.METRIC_FILES[2])
        groups=validate_history(history,registry,calendar,definitions,pilots,mode)
        latest=validate_snapshots(groups,original,latest_rows)
        readiness,cutoff=validate_readiness(read_csv(folder/"metric_readiness.csv"),registry,calendar,partial,definitions,groups,latest)
        counts=check_manifest_counts(mode,mm,definitions,calendar,history,original,latest,cutoff,readiness)
        # Independently reconstruct existing coverage exports from validated readiness.
        # Engine summary expects native boolean fields, not CSV string truthiness.
        normalized=[]
        for row in readiness.values():
            normalized.append(dict(row,available=boolean(row["available"]),available_at_cutoff=boolean(row["available_at_cutoff"]),
                                   cutoff_contains_provisional_inputs=boolean(row["cutoff_contains_provisional_inputs"]) if row["cutoff_contains_provisional_inputs"] else None))
        company,metric,sector=engine.summarize(normalized,registry,engine.definitions_for(mode))
        for filename,report,key in (("company_metric_coverage.csv",company,lambda r:(r["cik"],r["metric_code"])),
                                    ("metric_coverage.csv",metric,lambda r:r["metric_code"]),
                                    ("sector_metric_coverage.csv",sector,lambda r:(r["sector"],r["metric_code"]))):
            reconcile_coverage_file(read_csv(folder/filename),report,key)
        del normalized
        reports=coverage_reports(mode,registry,definitions,readiness,latest,cutoff)
        for name,report in zip(("metric_coverage_review.csv","cohort_sector_company_year_coverage.csv",
                               "company_quarter_metric_readiness.csv","metric_missingness.csv","metric_cutoff_quality_reasons.csv"),reports):
            all_reports[name].extend(report)
        rules,quarters=screen_coverage(mode,registry,calendar,partial,groups)
        all_reports["screening_rule_input_readiness.csv"].extend(rules)
        all_reports["screening_company_quarter_readiness.csv"].extend(quarters)
        counts.update(screening_rule_combinations=len(registry)*44*len(RULES),
                      assessable_screening_rules=sum(r["assessable_rules"] for r in quarters),
                      quarters_with_any_assessable_rule=sum(r["assessable_rules"]>0 for r in quarters),
                      quarters_with_all_rules_assessable=sum(r["assessable_rules"]==len(RULES) for r in quarters))
        core=next(r for r in reports[1] if r["level"]=="cohort" and r["metric_basis"]=="core")
        counts["core_cutoff_combinations"]=core["at_cutoff"]
        counts["core_cutoff_coverage_pct"]=core["cutoff_coverage_pct"]
        counts["core_cutoff_complete_calendar_pct"]=core["cutoff_complete_calendar_pct"]
        mode_counts[mode]=counts
        for k,n in counts.items():print(f"  {k}: {n:,}")
        print("  Lowest core metric cutoff coverage:")
        for r in sorted((r for r in reports[0] if r["definition_enabled"] and r["metric_scope"]=="core"),key=lambda r:(r["at_cutoff"],r["metric_code"]))[:6]:
            print(f"    {r['metric_code']}: {r['at_cutoff']:,}/{r['expected']:,} ({r['cutoff_coverage_pct']:.2f}%)")
        selected[mode]=(dict.fromkeys(k for k in readiness if k[3] in CORE_CODES),
                        {k:compact(r) for k,r in latest.items() if k[3] in CORE_CODES},
                        {k:compact(r) for k,r in cutoff.items() if k[3] in CORE_CODES})
        del history,original,latest_rows,groups,latest,readiness,cutoff
    a,b=selected["strict"],selected["provisional"]
    if a[0].keys()!=b[0].keys():raise ValueError("Core comparison denominator mismatch.")
    transitions,exceptions=comparison_reports(registry,a[0],a[1],b[1],a[2],b[2])
    all_reports["core_mode_comparison.csv"]=transitions
    all_reports["core_mode_disagreements.csv"]=exceptions
    exception_fields=["snapshot","cik","ticker","sector","fiscal_year","fiscal_quarter","metric_code","status",
                      "strict_value","provisional_value","strict_version","provisional_version","provisional_contains_provisional_inputs"]
    for name,rows in all_reports.items():
        fields=list(rows[0]) if rows else exception_fields if name=="core_mode_disagreements.csv" else (
            ["dataset_mode","sector","metric_code","quality_reason","cutoff_combinations"] if name=="metric_cutoff_quality_reasons.csv" else None)
        if not fields:raise ValueError(f"Unexpected empty audit report: {name}")
        write_csv(out/name,rows,fields)
    print("\nCORE METRIC MODE COMPARISON (90-DAY CUTOFF)")
    totals=Counter()
    for r in transitions:
        if r["snapshot"]=="cutoff":totals[r["transition"]]+=r["combinations"]
    if sum(totals.values())!=len(a[0]):raise ValueError("Mode comparison count mismatch.")
    for k,n in sorted(totals.items()):print(f"  {k}: {n:,}")
    require_hash(mp,mh,"metric manifest")
    for name,h in mm["output_sha256"].items():require_hash(md/name,h,name)
    for name,h in mm["pilot_metric_sha256"].items():require_hash(Path(name),h,"pilot metric archive")
    result=dict(methodology=METHOD,source_metric_manifest_sha256=mh,metric_dir=str(md),
                source_snapshot_manifest_sha256=mm["source_snapshot_manifest_sha256"],
                calendar_manifest_sha256=mm["calendar_manifest_sha256"],
                quarterly_conversion_manifest_sha256=mm["quarterly_conversion_manifest_sha256"],
                issuer_count=len(registry),expected_quarters=len(registry)*44,complete_quarters=len(calendar),
                partial_quarters_excluded=len(partial),mode_counts=mode_counts,core_cutoff_transitions=dict(totals),
                screening_rules=len(RULES),screening_scope="Input eligibility only; no triggers or vulnerability scores.",
                cutoff_scope_note=mm["cutoff_scope_note"],
                coverage_scope_note="All 120 issuers retained. Complete-calendar coverage and full-cohort coverage use distinct denominators. Provisional-only debt proxies remain pilot-specific.",
                missing_values_imputed=0,evidence_approvals=0,database_modifications=0,network_requests=0,
                output_sha256={p.name:file_sha(p) for p in sorted(out.glob("*.csv"))})
    (out/"metric_quality_manifest.json").write_text(json.dumps(result,indent=2),encoding="utf-8")
    print("\nVALIDATION SUMMARY")
    print("Source manifests and preserved pilot hashes: PASSED")
    print("Metric history, snapshots, readiness and date-valid cutoff selection: PASSED")
    print("Coverage exports and full cohort denominators: PASSED")
    print("Strict/provisional common-core comparison and screening input readiness: PASSED")
    print("No imputation, approvals, scores, database changes or network requests.")
    print(f"Reports: {out}")
    print("Expanded metric quality review: COMPLETED")


if __name__=="__main__":
    main()
