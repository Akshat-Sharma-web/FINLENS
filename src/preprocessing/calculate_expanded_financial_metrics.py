"""Expanded FINLENS metrics with full cohort readiness and 90-day PIT coverage.

The existing 22 core formulas and four provisional-only debt proxies are reused.
Debt proxies remain restricted to the archived pilot recovery rules. No metric
is estimated from missing financial inputs or incomplete fiscal calendars.
"""
import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path

from src.preprocessing import calculate_financial_metrics as base

try:
    from src.preprocessing import convert_expanded_quarterly_financials as quarterly
except ImportError:
    # Allows standalone testing alongside extracted original pilot modules.
    import convert_expanded_quarterly_financials as quarterly

METHOD = "expanded_financial_metrics_v1"
MODES = ("strict", "provisional")
PIT_DAYS = 90
KEY = ("cik", "fiscal_year", "fiscal_quarter", "metric_code")
FIN_KEY = ("cik", "fiscal_year", "fiscal_quarter", "concept_code", "version_number")
METRIC_FILES = ("historical_financial_metrics.csv", "original_financial_metrics.csv",
                "latest_financial_metrics.csv")
METRIC_FIELDS = ("ticker", "cik", "fiscal_year", "fiscal_quarter", "period_start", "period_end",
                 "metric_code", "metric_category", "metric_unit", "metric_value", "version_number",
                 "available_from", "available_until", "quality_status", "quality_reasons",
                 "contains_provisional_inputs", "methodology_note", "source_count", "source_lineage",
                 "methodology_version", "contains_provisional_comparison_inputs")
READINESS_FIELDS = ("ticker", "cik", "fiscal_year", "fiscal_quarter", "metric_code", "status",
                    "historical_versions", "available", "calendar_coverage_status", "period_end",
                    "evaluation_date", "available_at_cutoff", "cutoff_version_number", "cutoff_status",
                    "cutoff_contains_provisional_inputs", "cutoff_contains_provisional_comparison_inputs")
PROXY_CONCEPTS = {"reported_borrowings_proxy", "reported_term_debt_and_leases_proxy"}

read_csv = quarterly.read_csv
write_csv = quarterly.write_csv
day = quarterly.day
bool_field = quarterly.bool_field
calendar_key = quarterly.calendar_key


def financial_key(row):
    return (row["cik"], int(row["fiscal_year"]), int(row["fiscal_quarter"]),
            row["concept_code"], int(row["version_number"]))


def metric_key(row):
    return (row["cik"], int(row["fiscal_year"]), int(row["fiscal_quarter"]), row["metric_code"])


def definitions_for(mode):
    if mode not in MODES:
        raise ValueError("Unknown dataset mode.")
    definitions = list(base.METRICS) + (list(base.SUPPLEMENTAL_METRICS) if mode == "provisional" else [])
    if len(definitions) != (22 if mode == "strict" else 26) or len({d["metric_code"] for d in definitions}) != len(definitions):
        raise ValueError("Unexpected pilot metric definition set.")
    return definitions


def prepare_calendar(rows, registry):
    result = {}
    for raw in rows:
        key = calendar_key(raw)
        if key in result or key[0] not in registry or not 2015 <= key[1] <= 2025 or key[2] not in (1,2,3,4):
            raise ValueError("Invalid complete fiscal quarter key.")
        row = dict(raw, fiscal_year=key[1], fiscal_quarter=key[2], ticker=registry[key[0]]["ticker"])
        for name in ("period_start", "period_end", "boundary_available_from"):
            row[name] = day(row[name])
        if not row["period_start"] <= row["period_end"] <= row["boundary_available_from"]:
            raise ValueError("Invalid calendar availability.")
        result[key] = row
    return result


def validate_pilot_debt(rows, pilot_ciks, calendar, source_file_hashes=None):
    """Keep archived same-filing proxies under exactly their original four rules."""
    from src.preprocessing import recover_debt_components as debt
    rules = {r["rule_id"]:r for r in debt.RULES}
    prepared = []
    for raw in rows:
        row = dict(raw)
        ck = calendar_key(row)
        rule = rules.get(row["recovery_rule_id"])
        cal = calendar.get(ck)
        if (ck[0] not in pilot_ciks or cal is None or rule is None
                or row["ticker"] != rule["ticker"] or row["concept_code"] != rule["concept_code"]
                or row["unit"] != "USD" or row["calculation_method"] != "same_filing_component_sum"
                or row["mapping_status"] != "provisional_candidate" or row["evidence_level"] != "representative_sample"
                or bool_field(row["all_sources_individually_verified"]) or row["quality_status"] != "flagged"
                or json.loads(row["recovery_rule_ids"]) != [row["recovery_rule_id"]]):
            raise ValueError("Debt proxy outside original validated pilot scope.")
        lineage = json.loads(row["source_lineage"])
        if (len(lineage) != int(row["source_count"]) or len(lineage) != int(row["provisional_source_count"])
                or {s["xbrl_tag"] for s in lineage} != set(debt.required_tags(rule))
                or len(lineage) != len(debt.required_tags(rule))):
            raise ValueError("Invalid debt component set.")
        for s in lineage:
            if (s["mapping_status"] != "provisional_candidate" or s["evidence_level"] != "representative_sample"
                    or s["recovery_rule_id"] != rule["rule_id"] or s.get("evidence_id")
                    or bool_field(s["individually_verified"]) or s["accession_number"] != row["accession_number"]
                    or day(s["source_period_start"]) is not None
                    or Decimal(str(s["contribution_multiplier"])) != 1
                    or Decimal(s["source_value"]) != Decimal(s["reported_value"])
                    or not debt.HASH_PATTERN.fullmatch(s["source_record_hash"])):
                raise ValueError("Invalid debt source lineage.")
            if source_file_hashes is not None and s["source_file_hash"] != source_file_hashes[ck[0]]:
                raise ValueError("Debt source file checksum differs from original pilot snapshot.")
        row.update(fiscal_year=ck[1], fiscal_quarter=ck[2], version_number=int(row["version_number"]),
                   period_end=day(row["period_end"]), available_from=day(row["available_from"]),
                   available_until=day(row["available_until"]))
        if row["period_end"] != cal["period_end"] or row["available_from"] < cal["boundary_available_from"]:
            raise ValueError("Debt proxy period/availability mismatch.")
        prepared.append(row)
    debt.validate_versions(prepared)
    return len(prepared)


def build_financial_index(rows, calendar, mode, comparison_flags):
    index = defaultdict(list)
    exact = {}
    for raw in rows:
        row = dict(raw)
        key = financial_key(row)
        ck = key[:3]
        if key in exact or ck not in calendar or row["ticker"] != calendar[ck]["ticker"]:
            raise ValueError("Duplicate or out-of-calendar financial input.")
        if row["unit"] != "USD":
            raise ValueError("Unexpected non-USD financial input.")
        cal = calendar[ck]
        if day(row["period_end"]) != cal["period_end"] or day(row["period_start"]) != cal["period_start"]:
            raise ValueError("Financial input period boundary mismatch.")
        row.update(fiscal_year=key[1], fiscal_quarter=key[2], value=Decimal(row["standardized_value"]),
                   valid_from=day(row["available_from"]), valid_until=day(row["available_until"]))
        # Keep archived version_number as CSV string: pilot metric lineage uses this representation.
        if (not row["value"].is_finite() or row["valid_from"] is None
                or row["valid_from"] < cal["boundary_available_from"]
                or (row["valid_until"] is not None and row["valid_until"] < row["valid_from"])):
            raise ValueError("Invalid financial input value/availability.")
        mapping = row.get("mapping_status", "strict_accepted")
        if mapping not in {"strict_accepted", "provisional_candidate"} or (mode == "strict" and mapping != "strict_accepted"):
            raise ValueError("Financial evidence mode mismatch.")
        primary = json.loads(row["source_lineage"])
        if not primary:
            raise ValueError("Missing financial lineage.")
        if mode == "strict" and (comparison_flags.get(key, False) or any(s.get("mapping_status","strict_accepted") != "strict_accepted" for s in primary)):
            raise ValueError("Provisional comparison or primary lineage in strict mode.")
        if (any(s.get("mapping_status", "strict_accepted") == "provisional_candidate" for s in primary)
                != (mapping == "provisional_candidate")):
            raise ValueError("Financial evidence label conflicts with source lineage.")
        exact[key] = row
        index[key[:4]].append(row)
    for key, versions in index.items():
        versions.sort(key=lambda r:r["valid_from"])
        for i, row in enumerate(versions, 1):
            if int(row["version_number"]) != i:
                raise ValueError("Invalid financial version sequence.")
        for prior, current in zip(versions,versions[1:]):
            if prior["valid_until"] is None or prior["valid_until"] >= current["valid_from"]:
                raise ValueError(f"Overlapping financial inputs: {key}")
    return index, exact


def validate_and_annotate(row, definition, exact, calendar, mode, comparison_flags):
    """Resolve every metric operand, reconstruct the declared formula at precision 28,
    and separately propagate provisional comparison evidence without changing values."""
    ck = calendar_key(row)
    cal = calendar[ck]
    if row["available_from"] < cal["boundary_available_from"]:
        raise ValueError("Metric predates calendar availability.")
    if row["metric_unit"] != definition["unit"] or row["metric_category"] != definition["category"]:
        raise ValueError("Metric definition mismatch.")
    lineage = json.loads(row["source_lineage"])
    if [s["input_name"] for s in lineage] != definition["inputs"] or len(lineage) != row["source_count"]:
        raise ValueError("Metric operand count/order mismatch.")
    values = {}
    primary = False
    comparison = False
    for source in lineage:
        name = source["input_name"]
        expected_quarter = base.previous_quarter_key(ck) if name.endswith("@prev") else ck
        if (calendar_key(source) != expected_quarter or source["concept_code"] != name.removesuffix("@prev")):
            raise ValueError("Metric input is from the wrong accounting period or concept.")
        if name.endswith("@prev"):
            prev = calendar.get(expected_quarter)
            if prev is None or prev["period_end"] + timedelta(days=1) != cal["period_start"]:
                raise ValueError("Noncontinuous prior-quarter input.")
        fk = financial_key(source)
        record = exact.get(fk)
        if record is None or source != base.input_lineage(name,record):
            raise ValueError("Metric lineage does not resolve to exact financial version.")
        if record["valid_from"] > row["available_from"] or (
            record["valid_until"] is not None and (row["available_until"] is None or row["available_until"] > record["valid_until"])):
            raise ValueError("Metric extends outside financial source interval.")
        values[name] = record["value"]
        primary |= record.get("mapping_status","strict_accepted") == "provisional_candidate"
        comparison |= comparison_flags.get(fk,False)
    values["_days"] = Decimal((cal["period_end"] - cal["period_start"]).days + 1)
    with localcontext() as ctx:
        ctx.prec = 28
        if definition["formula"] is None or definition["formula"](values) != Decimal(row["metric_value"]):
            raise ValueError("Financial metric formula reconstruction failed.")
    if bool_field(row["contains_provisional_inputs"]) != primary or (mode == "strict" and (primary or comparison)):
        raise ValueError("Metric evidence-mode isolation failed.")
    if primary and row["quality_status"] != "flagged":
        raise ValueError("Provisional metric not flagged.")
    row["contains_provisional_comparison_inputs"] = comparison


def readiness_row(ck, reg, definition, versions, status, cal, partial):
    latest = [r for r in versions if r["available_until"] is None]
    if len(latest) > 1 or bool(latest) != (status == "available"):
        raise ValueError("Latest metric status mismatch.")
    evaluation = cal["period_end"] + timedelta(days=PIT_DAYS) if cal else None
    selected = [r for r in versions if evaluation is not None and r["available_from"] <= evaluation
                and (r["available_until"] is None or evaluation <= r["available_until"])]
    if len(selected) > 1:
        raise ValueError("Overlapping cutoff metric selections.")
    cutoff = selected[0] if selected else None
    if cal is None:
        cover = "partial_calendar_not_integrated" if ck in partial else "missing_complete_calendar"
    else:
        cover = "complete"
    if cutoff:
        cutoff_status = "available"
    elif cal is None or definition["formula"] is None:
        cutoff_status = status
    elif versions:
        cutoff_status = "unavailable_at_cutoff"
    else:
        # Final readiness reason is retrospective; do not present it as the historical reason.
        cutoff_status = "no_calculable_version"
    return dict(ticker=reg["ticker"],cik=ck[0],fiscal_year=ck[1],fiscal_quarter=ck[2],
                metric_code=definition["metric_code"],status=status,historical_versions=len(versions),
                available=bool(latest),calendar_coverage_status=cover,period_end=cal["period_end"] if cal else None,
                evaluation_date=evaluation,available_at_cutoff=bool(cutoff),
                cutoff_version_number=cutoff["version_number"] if cutoff else None,cutoff_status=cutoff_status,
                cutoff_contains_provisional_inputs=cutoff["contains_provisional_inputs"] if cutoff else None,
                cutoff_contains_provisional_comparison_inputs=cutoff["contains_provisional_comparison_inputs"] if cutoff else None)


def run_metrics(registry, calendar, partial, definitions, index, exact, mode, flags):
    historical, readiness = [], []
    for cik, reg in sorted(registry.items()):
        for year in range(2015,2026):
            for q in (1,2,3,4):
                ck = (cik,year,q)
                cal = calendar.get(ck)
                for definition in definitions:
                    if cal is None:
                        versions = []
                        status = "partial_calendar_not_integrated" if ck in partial else "missing_complete_calendar"
                    else:
                        versions,status = base.calculate_metric_versions(ck,definition,index,calendar)
                        for row in versions:
                            validate_and_annotate(row,definition,exact,calendar,mode,flags)
                    historical.extend(versions)
                    readiness.append(readiness_row(ck,reg,definition,versions,status,cal,partial))
    base.validate_metric_versions(historical)
    if len(readiness) != len(registry)*44*len(definitions) or len({metric_key(r) for r in readiness}) != len(readiness):
        raise ValueError("Full cohort metric readiness does not reconcile.")
    return historical,readiness


def compare_value(old,new,field=""):
    if field == "source_lineage" and isinstance(old,str):
        old,new = json.loads(old),json.loads(new) if isinstance(new,str) else new
    if isinstance(old,dict):
        return isinstance(new,dict) and all(k in new and compare_value(v,new[k],k) for k,v in old.items())
    if isinstance(old,list):
        return isinstance(new,list) and len(old)==len(new) and all(compare_value(a,b) for a,b in zip(old,new))
    if old in (None,"") or new in (None,""):
        return old in (None,"") and new in (None,"")
    if field in {"metric_value","value","historical_versions"}:
        return Decimal(str(old))==Decimal(str(new))
    if field in {"available","contains_provisional_inputs"}:
        return bool_field(old)==bool_field(new)
    return quarterly.equivalent(old,new,field)


def compare_pilot(archived,new,versioned):
    def keyed(rows):
        out = {}
        for row in rows:
            k = metric_key(row) + ((int(row["version_number"]),) if versioned else ())
            if k in out:
                raise ValueError("Duplicate pilot metric comparison key.")
            out[k]=row
        return out
    a,b=keyed(archived),keyed(new)
    if a.keys()!=b.keys():
        raise ValueError(f"Pilot metric keys differ: {list(a.keys() ^ b.keys())[:3]}")
    for k,row in a.items():
        for field,value in row.items():
            if field not in b[k] or not compare_value(value,b[k][field],field):
                raise ValueError(f"Pilot metric mismatch: {k}, {field}")
    return len(a)


def summarize(readiness,registry,definitions):
    by=defaultdict(Counter)
    for r in readiness:
        c=by[(r["cik"],r["metric_code"])]
        c["expected_quarters"]+=1
        c["complete_calendar_quarters"]+=r["calendar_coverage_status"]=="complete"
        c["available_quarters"]+=r["available"]
        c["available_at_cutoff_quarters"]+=r["available_at_cutoff"]
        c["provisional_at_cutoff_quarters"]+=bool(r["cutoff_contains_provisional_inputs"])
    def coverage(c):
        result={k:c[k] for k in ("expected_quarters","complete_calendar_quarters","available_quarters",
                                "available_at_cutoff_quarters","provisional_at_cutoff_quarters")}
        if max(result["available_quarters"],result["available_at_cutoff_quarters"])>result["complete_calendar_quarters"]:
            raise ValueError("Metric availability exceeds complete calendar.")
        n=result["expected_quarters"]
        result["coverage_pct"]=round(100*result["available_quarters"]/n,2)
        result["cutoff_coverage_pct"]=round(100*result["available_at_cutoff_quarters"]/n,2)
        result["coverage_complete_calendar_pct"]=round(100*result["available_quarters"]/result["complete_calendar_quarters"],2) if result["complete_calendar_quarters"] else ""
        result["cutoff_complete_calendar_pct"]=round(100*result["available_at_cutoff_quarters"]/result["complete_calendar_quarters"],2) if result["complete_calendar_quarters"] else ""
        return result
    company=[]; metric=[]; sector=[]
    for d in definitions:
        code=d["metric_code"]
        total=Counter(); sectors=defaultdict(Counter)
        for cik,reg in sorted(registry.items()):
            c=by[(cik,code)]
            if c["expected_quarters"]!=44:
                raise ValueError("Company metric readiness count mismatch.")
            company.append(dict(cik=cik,ticker=reg["ticker"],sector=reg["sector"],metric_code=code,**coverage(c)))
            total.update(c); sectors[reg["sector"]].update(c)
        metric.append(dict(metric_code=code,**coverage(total)))
        for name,c in sorted(sectors.items()):
            sector.append(dict(sector=name,metric_code=code,**coverage(c)))
    return company,metric,sector


def main():
    from src.preprocessing.flatten_facts import PROJECT_ROOT,load_expanded_snapshot,file_sha,require_hash
    from src.preprocessing.audit_expanded_mapping_coverage import load_calendar
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run",type=Path,required=True)
    parser.add_argument("--calendar-dir",type=Path,required=True)
    parser.add_argument("--quarterly-dir",type=Path,required=True)
    args=parser.parse_args()
    snapshot=load_expanded_snapshot(args.expanded_run)
    calendar_dir,cal_rows,partial_rows,cm=load_calendar(args.calendar_dir,snapshot)
    qd=args.quarterly_dir if args.quarterly_dir.is_absolute() else PROJECT_ROOT/args.quarterly_dir
    qp=qd/"quarterly_conversion_manifest.json"
    qm=json.loads(qp.read_text(encoding="utf-8"))
    qhash=file_sha(qp)
    if (qm["methodology"]!=quarterly.METHOD or qm["issuer_count"]!=120 or qm["complete_quarters"]!=len(cal_rows)
            or qm["expected_quarters"]!=cm["expected_quarters"] or qm["partial_quarters_excluded"]!=len(partial_rows)
            or qm["source_snapshot_manifest_sha256"]!=file_sha(snapshot.run_dir/"snapshot_manifest.json")
            or qm["calendar_manifest_sha256"]!=file_sha(calendar_dir/"calendar_manifest.json")
            or any(qm[k]!=0 for k in ("evidence_approvals","missing_values_imputed","database_modifications"))):
        raise ValueError("Quarterly manifest differs from validated source/calendars.")
    ad=Path(qm["alignment_dir"])
    if not ad.is_absolute():ad=PROJECT_ROOT/ad
    require_hash(ad/"alignment_manifest.json",qm["alignment_manifest_sha256"],"alignment manifest")
    for name,h in qm["configuration_sha256"].items():require_hash(PROJECT_ROOT/"config"/name,h,name)
    for name,h in qm["output_sha256"].items():require_hash(qd/name,h,name)
    for mode in MODES:
        if f"{mode}/quarterly_financial_versions.csv" not in qm["output_sha256"]:
            raise ValueError("Missing quarterly financial input checksum.")
    for name,h in qm["pilot_quarterly_sha256"].items():require_hash(Path(name),h,"archived pilot quarterly file")
    registry={r["cik"]:r for r in snapshot.registry}
    pilots=set(snapshot.pilot_manifest)
    calendar=prepare_calendar(cal_rows,registry)
    partial={calendar_key(r) for r in partial_rows}
    if set(calendar)&partial or len(registry)!=120 or len(pilots)!=6 or len(registry)*44!=qm["expected_quarters"]:
        raise ValueError("Invalid reference cohort/calendar.")
    processed=PROJECT_ROOT/"data"/"processed"
    debt_path=processed/"debt_recovery"/"historical_debt_versions.csv"
    debt_hash=file_sha(debt_path)
    debt_rows=read_csv(debt_path)
    source_hashes={cik:r["sha256"] for cik,r in snapshot.pilot_manifest.items()}
    if validate_pilot_debt(debt_rows,pilots,calendar,source_hashes)!=327:
        raise ValueError("Archived pilot debt recovery cardinality changed.")
    out=processed/"financial_metrics_expanded"/snapshot.raw_dir.name/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out.mkdir(parents=True,exist_ok=False)
    mode_counts={}; pilot_counts={}; pilot_hashes={}
    print("="*70)
    print("FINLENS EXPANDED FINANCIAL METRIC ENGINE")
    print("="*70)
    print(f"Companies: {len(registry)} | Complete fiscal quarters: {len(calendar):,}/{len(registry)*44:,}")
    print(f"Pilot-only supplemental debt versions: {len(debt_rows):,}")
    for mode in MODES:
        print(f"\nProcessing {mode}...",flush=True)
        folder=out/mode
        folder.mkdir()
        expanded=read_csv(qd/mode/"quarterly_financial_versions.csv")
        if len(expanded)!=qm["mode_counts"][mode]["historical_versions"]:
            raise ValueError("Quarterly input row count mismatch.")
        # Archived pilot fields are the authoritative legacy projection. In particular,
        # strict quality reasons not present in the archived input are not retroactively inferred.
        pilot_q=processed/("quarterly_financials" if mode=="strict" else "quarterly_financials_provisional")/"quarterly_financial_versions.csv"
        require_hash(pilot_q,qm["pilot_quarterly_sha256"][str(pilot_q)],"pilot quarterly projection")
        pilot_input=read_csv(pilot_q)
        reconciled=quarterly.compare_pilot(pilot_input,[r for r in expanded if r["cik"] in pilots])
        flags={financial_key(r):bool_field(r["comparison_contains_provisional_inputs"]) for r in expanded}
        if len(flags)!=len(expanded):raise ValueError("Duplicate quarterly comparison flags.")
        rows=[r for r in expanded if r["cik"] not in pilots]+pilot_input
        if mode=="provisional":
            rows+=debt_rows
            write_csv(folder/"pilot_supplemental_debt_versions.csv",debt_rows,list(debt_rows[0]))
        index,exact=build_financial_index(rows,calendar,mode,flags)
        definitions=definitions_for(mode)
        historical,readiness=run_metrics(registry,calendar,partial,definitions,index,exact,mode,flags)
        original=[r for r in historical if r["version_number"]==1]
        latest=[r for r in historical if r["available_until"] is None]
        if len(latest)!=sum(r["available"] for r in readiness) or len(original)!=sum(r["historical_versions"]>0 for r in readiness) or len(historical)!=sum(r["historical_versions"] for r in readiness):
            raise ValueError("Financial metric version/readiness reconciliation failed.")
        pilot_dir=processed/("financial_metrics" if mode=="strict" else "financial_metrics_provisional")
        for name,metric_rows in zip(METRIC_FILES,(historical,original,latest)):
            old=pilot_dir/name
            pilot_hashes[str(old)]=file_sha(old)
            pilot_counts[f"{mode}/{name}"]=compare_pilot(read_csv(old),[r for r in metric_rows if r["cik"] in pilots],True)
            write_csv(folder/name,metric_rows,METRIC_FIELDS)
        old=pilot_dir/"metric_readiness.csv"
        pilot_hashes[str(old)]=file_sha(old)
        pilot_counts[f"{mode}/metric_readiness.csv"]=compare_pilot(read_csv(old),[r for r in readiness if r["cik"] in pilots],False)
        write_csv(folder/"metric_readiness.csv",readiness,READINESS_FIELDS)
        definition_rows=[dict(metric_code=d["metric_code"],category=d["category"],unit=d["unit"],
                              required_inputs=json.dumps(d["inputs"]),methodology_note=d["note"],
                              enabled=d["formula"] is not None) for d in definitions]
        old=pilot_dir/"metric_definitions.csv"
        pilot_hashes[str(old)]=file_sha(old)
        old_defs=read_csv(old)
        dmap={d["metric_code"]:d for d in definition_rows}
        if len(old_defs)!=len(dmap) or any(d["metric_code"] not in dmap or any(
            (bool_field(v)!=bool_field(dmap[d["metric_code"]][k]) if k=="enabled" else str(v)!=str(dmap[d["metric_code"]][k]))
            for k,v in d.items()) for d in old_defs):
            raise ValueError("Pilot metric definition reconciliation failed.")
        write_csv(folder/"metric_definitions.csv",definition_rows,list(definition_rows[0]))
        company,metric,sector=summarize(readiness,registry,definitions)
        for name,report in (("company_metric_coverage.csv",company),("metric_coverage.csv",metric),("sector_metric_coverage.csv",sector)):
            write_csv(folder/name,report,list(report[0]))
        counts=dict(financial_input_versions=len(rows),pilot_quarterly_inputs_reconciled=reconciled,
                    core_metrics=len(base.METRICS),supplemental_metrics=len(definitions)-len(base.METRICS),
                    expected_metric_combinations=len(readiness),complete_calendar_combinations=len(calendar)*len(definitions),
                    historical_metric_versions=len(historical),original_metric_observations=len(original),
                    latest_metric_observations=len(latest),available_at_cutoff=sum(r["available_at_cutoff"] for r in readiness),
                    flagged_latest_metrics=sum(r["quality_status"]=="flagged" for r in latest),
                    provisional_latest_metrics=sum(r["contains_provisional_inputs"] for r in latest),
                    provisional_comparison_latest_metrics=sum(r["contains_provisional_comparison_inputs"] for r in latest))
        mode_counts[mode]=counts
        for k,n in counts.items():print(f"  {k}: {n:,}")
        print("  Readiness statuses:")
        for k,n in sorted(Counter(r["status"] for r in readiness).items()):print(f"    {k}: {n:,}")
        del expanded,rows,index,exact,historical,readiness,latest,original
    require_hash(qp,qhash,"quarterly conversion manifest")
    require_hash(debt_path,debt_hash,"archived pilot debt versions")
    for name,h in qm["output_sha256"].items():require_hash(qd/name,h,name)
    for name,h in pilot_hashes.items():require_hash(Path(name),h,"archived pilot metric file")
    manifest=dict(methodology=METHOD,source_snapshot_manifest_sha256=qm["source_snapshot_manifest_sha256"],
                  calendar_manifest_sha256=qm["calendar_manifest_sha256"],quarterly_conversion_manifest_sha256=qhash,
                  alignment_manifest_sha256=qm["alignment_manifest_sha256"],
                  financial_version_manifest_sha256=qm["financial_version_manifest_sha256"],
                  semantic_recovery_manifest_sha256=qm["semantic_recovery_manifest_sha256"],
                  configuration_sha256=qm["configuration_sha256"],quarterly_dir=str(qd),calendar_dir=str(calendar_dir),
                  issuer_count=len(registry),expected_quarters=len(registry)*44,complete_quarters=len(calendar),
                  partial_quarters_excluded=len(partial),evaluation_lag_days=PIT_DAYS,
                  cutoff_scope_note="Financial filing and version availability at quarter-end plus 90 days; provisional mapping rules are retrospective and are not asserted to have been known at that date.",
                  pilot_debt_source_sha256=debt_hash,pilot_debt_versions=len(debt_rows),
                  mode_counts=mode_counts,pilot_metric_reconciliations=pilot_counts,pilot_metric_sha256=pilot_hashes,
                  evidence_approvals=0,missing_values_imputed=0,database_modifications=0,network_requests=0,
                  output_sha256={p.relative_to(out).as_posix():file_sha(p) for p in sorted(out.rglob("*.csv"))})
    (out/"metric_manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    print("\nVALIDATION SUMMARY")
    print("Metric formulas, exact operand lineage, point-in-time and evidence-mode isolation: PASSED")
    print("Full cohort readiness, missing calendars and 90-day cutoff reconciliation: PASSED")
    for k,n in pilot_counts.items():print(f"Pilot {k}: {n:,} rows reconciled")
    print("No imputation, new debt rules, approvals, pilot or database modifications.")
    print(f"Output: {out}")
    print("Expanded financial metric calculation: COMPLETED")


if __name__=="__main__":
    main()
