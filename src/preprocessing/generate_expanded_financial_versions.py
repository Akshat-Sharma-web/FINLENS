"""Isolated FINLENS expanded financial versions, using the validated pilot engines.

Both dataset modes are exported together. Strict uses the existing verified
mapping engine. Provisional is initially a baseline: existing company-specific
recovery rules are enabled ONLY for the six pilot CIKs. Other issuers use the
same strict output until independently justified new recovery rules exist.

Scope: observed reporting windows ending 2014-2026, as in the pilot.
Exact target-quarter alignment and quarterly calculations happen downstream.
"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from contextlib import ExitStack

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT, load_expanded_snapshot, flatten_dataset, file_sha, require_hash,
)
from src.preprocessing.audit_expanded_mapping_coverage import (
    eligibility, load_calendar, read_csv, write_csv, CONFIG_NAMES,
)
from src.preprocessing.generate_financial_versions import (
    serialize_observation, select_observation, generate_versions, validate_versions,
)
from src.preprocessing.validate_mapping_coverage import load_configuration
from src.preprocessing.verified_mapping import VerifiedMappingEngine, VerifiedMappingStatus
from src.preprocessing.provisional_recovery import ProvisionalRecoveryEngine, MATRIX_PATH
from src.preprocessing.point_in_time import PointInTimeSelector, SelectionMode

ROOT = PROJECT_ROOT / "data" / "processed"
OUTPUT_ROOT = ROOT / "financial_versions_expanded"
CONFIG = PROJECT_ROOT / "config"
MODES = ("strict", "provisional")
BASELINE_DIRS = {
    "strict": ROOT / "financial_versions",
    "provisional": ROOT / "financial_versions_provisional",
}
KEY = ("cik", "concept_code", "unit", "period_start", "period_end")
SOURCE_COLUMNS = [
    "ticker", "cik", "concept_code", "taxonomy", "xbrl_tag", "unit",
    "period_start", "period_end", "reported_value", "standardized_value",
    "filing_date", "accession_number", "form_type", "reported_fiscal_year",
    "reported_fiscal_period", "mapping_priority", "policy_code", "evidence_id",
    "source_record_hash", "source_file_hash", "mapping_status", "evidence_level",
    "recovery_rule_id", "individually_verified",
]
FILES = {
    "historical_financial_versions.csv": SOURCE_COLUMNS + [
        "version_number", "available_from", "available_until", "selection_status", "selection_reason"],
    "original_financial_observations.csv": SOURCE_COLUMNS + ["selection_mode"],
    "latest_financial_observations.csv": SOURCE_COLUMNS + ["selection_mode"],
    "unresolved_selections.csv": list(KEY) + ["selection_mode", "status", "reason"],
}


def audit_gate(directory, snapshot, calendar_dir):
    directory = Path(directory)
    if not directory.is_absolute():
        directory = PROJECT_ROOT / directory
    manifest = directory / "mapping_audit_manifest.json"
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    if (meta["methodology"] != "expanded_mapping_candidate_audit_v1"
            or meta["source_snapshot_manifest_sha256"] != file_sha(snapshot.run_dir / "snapshot_manifest.json")
            or meta["calendar_manifest_sha256"] != file_sha(calendar_dir / "calendar_manifest.json")
            or meta["companies"] != 120 or meta["mapping_approvals_created"] != 0
            or meta["financial_values_selected"] != 0):
        raise ValueError("Mapping audit is not the matching validated input snapshot.")
    if set(meta["configuration_sha256"]) != set(CONFIG_NAMES):
        raise ValueError("Unexpected mapping audit configuration inventory.")
    for name, digest in meta["configuration_sha256"].items():
        require_hash(CONFIG / name, digest, f"configuration: {name}")
    for name, digest in meta["output_sha256"].items():
        require_hash(directory / name, digest, f"audit output: {name}")
    return directory, meta


def build_candidate(observation, mapping, decision, recovery_decision=None):
    """Mirror the pilot candidate serializer, retaining immutable raw lineage."""
    if recovery_decision is None:
        status = "strict_accepted"
        level = "individual_evidence" if decision.evidence_id else "direct_mapping_policy"
        rule = None
    else:
        if not recovery_decision.is_provisional:
            raise ValueError("Non-provisional decision cannot form a recovery candidate.")
        status = "provisional_candidate"
        level, rule = recovery_decision.evidence_level, recovery_decision.rule_id
    return {
        **observation,
        "concept_code": mapping["concept_code"],
        "mapping_priority": int(mapping["priority"]),
        "standardized_candidate_value": observation["reported_value"] * int(mapping["sign_multiplier"]),
        "evidence_id": decision.evidence_id,
        "policy_code": decision.policy_code,
        "mapping_status": status,
        "evidence_level": level,
        "recovery_rule_id": rule,
        "individually_verified": bool(decision.evidence_id and status == "strict_accepted"),
    }


def collect_company(company, records, lookup, engine, recovery, pilot_ciks):
    strict = defaultdict(list)
    provisional = defaultdict(list)
    counts = Counter()
    pending = Counter()
    pilot = company["cik"] in pilot_ciks
    for observation in records:
        if observation["cik"] != company["cik"] or observation["ticker"] != company["ticker"]:
            raise ValueError("Source observation company identity mismatch.")
        counts["raw_observations"] += 1
        mappings = lookup.get((observation["taxonomy"], observation["xbrl_tag"]), ())
        for mapping in mappings:
            counts["mapping_pairs"] += 1
            status = eligibility(observation, mapping)
            counts[f"audit_{status}"] += 1
            if status != "eligible":
                continue
            if not 2014 <= observation["period_end"].year <= 2026:
                counts["eligible_outside_version_window"] += 1
                continue
            counts["eligible_in_version_window"] += 1
            concept = mapping["concept_code"]
            decision = engine.evaluate(concept, observation, as_of=observation["filing_date"])
            counts[f"decision_{decision.status.value}"] += 1
            if decision.status == VerifiedMappingStatus.ACCEPTED_CANDIDATE:
                candidate = build_candidate(observation, mapping, decision)
                key = PointInTimeSelector.group_key(candidate)
                strict[key].append(candidate)
                if pilot:
                    provisional[key].append(candidate)
                counts["strict_candidates"] += 1
            elif decision.status == VerifiedMappingStatus.EVIDENCE_REQUIRED:
                # The old recovery engine is deliberately never called on a
                # non-pilot CIK, even if a display ticker resembles a pilot.
                if not pilot:
                    counts["new_company_evidence_pending"] += 1
                    pending[(concept, observation["taxonomy"], observation["xbrl_tag"],
                             decision.policy_code)] += 1
                    continue
                recovery_decision = recovery.evaluate(concept, observation)
                counts[f"pilot_recovery_{recovery_decision.status}"] += 1
                if recovery_decision.is_provisional:
                    candidate = build_candidate(observation, mapping, decision, recovery_decision)
                    key = PointInTimeSelector.group_key(candidate)
                    provisional[key].append(candidate)
                    counts["pilot_provisional_candidates"] += 1
    if not pilot:
        provisional = strict
    if counts["strict_candidates"] != sum(map(len,strict.values())):
        raise ValueError("Strict candidate reconciliation failed.")
    if sum(map(len,provisional.values())) != counts["strict_candidates"] + counts["pilot_provisional_candidates"]:
        raise ValueError("Provisional candidate reconciliation failed.")
    if counts["eligible_in_version_window"] != sum(v for k,v in counts.items() if k.startswith("decision_")):
        raise ValueError("Evidence decision reconciliation failed.")
    return strict, provisional, counts, pending


def validate_row(row, mode, pilot):
    status = row.get("mapping_status")
    if status == "provisional_candidate":
        if mode != "provisional" or not pilot or not row["recovery_rule_id"] or row["individually_verified"]:
            raise ValueError("Pilot provisional evidence isolation failed.")
    elif status not in {"strict_accepted", "unresolved"}:
        raise ValueError(f"Unexpected mapping status: {status}")
    if row.get("selection_status") == "selected":
        if (row["filing_date"] > row["available_from"]
                or row["period_end"] > row["available_from"]
                or not row.get("source_record_hash") or not row.get("source_file_hash")
                or row.get("standardized_value") is None):
            raise ValueError("Selected financial row has unavailable or incomplete source lineage.")
    elif row.get("selection_status") is not None:
        if row.get("standardized_value") is not None or status != "unresolved":
            raise ValueError("Unresolved version unexpectedly contains a selected value.")


def process_groups(groups, mode, pilot, selector):
    datasets = {name: [] for name in FILES}
    counts = Counter()
    concepts = Counter()
    # Reuse the original historical selection and evidence precedence rules.
    for key, observations in groups.items():
        counts["reporting_groups"] += 1
        counts["accepted_candidates"] += len(observations)
        for selection_mode, name in (
            (SelectionMode.ORIGINAL, "original_financial_observations.csv"),
            (SelectionMode.LATEST, "latest_financial_observations.csv"),
        ):
            observation, status, reason = select_observation(
                observations, selector, mode=selection_mode, provisional=(mode == "provisional")
            )
            if status == "selected" and observation is not None:
                row = serialize_observation(observation)
                row["selection_mode"] = selection_mode.value
                validate_row(row, mode, pilot)
                datasets[name].append(row)
                counts[f"{selection_mode.value}_observations"] += 1
            else:
                datasets["unresolved_selections.csv"].append(
                    dict(zip(KEY,key), selection_mode=selection_mode.value,status=status,reason=reason)
                )
                counts["unresolved_snapshots"] += 1
        versions = generate_versions(observations, selector, provisional=(mode == "provisional"))
        validate_versions(key, versions)
        for row in versions:
            validate_row(row, mode, pilot)
            counts[f"version_status_{row['selection_status']}"] += 1
            counts[f"evidence_{row['mapping_status']}"] += 1
            concepts[(row["concept_code"],row["mapping_status"])] += 1
        datasets["historical_financial_versions.csv"].extend(versions)
        counts["historical_versions"] += len(versions)
        counts["additional_versions"] += len(versions)-1
        counts["groups_with_version_changes"] += len(versions)>1
    if counts["historical_versions"] != counts["reporting_groups"] + counts["additional_versions"]:
        raise ValueError("Historical version reconciliation failed.")
    if counts["original_observations"]+counts["latest_observations"]+counts["unresolved_snapshots"] != 2*len(groups):
        raise ValueError("Original/latest snapshot reconciliation failed.")
    return datasets, counts, concepts


def canonical_cell(field, value):
    if value is None or value == "":
        return ""
    # pandas may serialize an optional integer fiscal-year column as 2015.0
    # when other rows are missing it. Compare exact integer content.
    if field in {"reported_fiscal_year","mapping_priority","version_number"}:
        numeric = Decimal(str(value))
        if numeric != numeric.to_integral_value():
            raise ValueError(f"Nonintegral {field}: {value}")
        return str(int(numeric))
    return str(value)


def reconcile_pilot_file(old_rows, actual_rows, name, mode="strict"):
    key_fields = list(KEY)
    if name == "historical_financial_versions.csv":
        key_fields.append("version_number")
    elif name == "unresolved_selections.csv":
        key_fields.append("selection_mode")
    fields = FILES[name]
    if old_rows:
        baseline_fields = set(old_rows[0])
        # The archived strict outputs may predate the four provenance
        # labels introduced specifically for the provisional pipeline.
        # Never infer those old labels: compare every existing baseline
        # column, independently validating newly generated evidence labels.
        legacy_optional = {"mapping_status","evidence_level","recovery_rule_id","individually_verified"}
        missing = set(fields) - baseline_fields
        if missing and (mode != "strict" or not missing <= legacy_optional):
            raise ValueError(f"Missing required baseline fields in {mode}/{name}: {sorted(missing)}")
        unexpected = baseline_fields - set(fields)
        if unexpected:
            raise ValueError(f"Unrecognized baseline columns in {mode}/{name}: {sorted(unexpected)}")
        fields = [field for field in fields if field in baseline_fields]
    def keyed(rows):
        out = {}
        for row in rows:
            key = tuple(canonical_cell(k,row.get(k)) for k in key_fields)
            if key in out:
                raise ValueError(f"Duplicate pilot record key in {name}: {key}")
            out[key] = tuple(canonical_cell(k,row.get(k)) for k in fields)
        return out
    old, new = keyed(old_rows), keyed(actual_rows)
    if old != new:
        diff = sorted(k for k in set(old)|set(new) if old.get(k)!=new.get(k))
        raise ValueError(f"Pilot output mismatch in {name}: {diff[:5]}")
    return len(old)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run", type=Path, required=True)
    parser.add_argument("--calendar-dir", type=Path, required=True)
    parser.add_argument("--mapping-audit-dir", type=Path, required=True)
    args = parser.parse_args()
    snapshot = load_expanded_snapshot(args.expanded_run)
    calendar_dir, quarters, partial, _ = load_calendar(args.calendar_dir, snapshot)
    audit_dir, audit_meta = audit_gate(args.mapping_audit_dir,snapshot,calendar_dir)
    pilot_ciks = set(snapshot.pilot_manifest)
    config_hashes = dict(audit_meta["configuration_sha256"])
    matrix_hash = file_sha(MATRIX_PATH)
    old_files = {(mode,name): BASELINE_DIRS[mode]/name for mode in MODES for name in FILES}
    old_hashes = {str(path):file_sha(path) for path in old_files.values()}
    old_rows = {(mode,name):read_csv(path) for (mode,name), path in old_files.items()}
    old_pilot_counts = {mode:len(old_rows[(mode,"historical_financial_versions.csv")]) for mode in MODES}
    if old_pilot_counts != {"strict":5772,"provisional":7566}:
        raise ValueError(f"Unexpected validated pilot source counts: {old_pilot_counts}")
    _, _, lookup = load_configuration()
    engine, recovery = VerifiedMappingEngine(), ProvisionalRecoveryEngine()
    selector = PointInTimeSelector()

    output = OUTPUT_ROOT / snapshot.raw_dir.name / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    for mode in MODES:
        (output/mode).mkdir(parents=True,exist_ok=False)
    totals = {mode:Counter() for mode in MODES}
    concept_totals = {mode:Counter() for mode in MODES}
    company_summaries = {mode:[] for mode in MODES}
    candidate_reports, pending_reports = [], []
    audit = Counter()
    pilot_output = defaultdict(list)
    company_ids = set()
    print("="*70)
    print("FINLENS EXPANDED HISTORICAL FINANCIAL VERSIONS")
    print("="*70)
    print("STRICT: existing evidence-backed mapping engine for 120 issuers")
    print("PROVISIONAL BASELINE: existing six-pilot rules only; all new issuers strict")
    print("Target quarter alignment is a subsequent step.")
    with ExitStack() as stack:
        writers = {}
        for mode in MODES:
            for name,columns in FILES.items():
                f = stack.enter_context((output/mode/name).open("w",encoding="utf-8",newline=""))
                writer = csv.DictWriter(f,fieldnames=columns)
                writer.writeheader()
                writers[(mode,name)] = writer

        for n,(company,records) in enumerate(flatten_dataset(args.expanded_run),1):
            cik,ticker = company["cik"],company["ticker"]
            if cik in company_ids:
                raise ValueError("Duplicate issuer batch.")
            company_ids.add(cik)
            pilot = cik in pilot_ciks
            strict, provisional, counts, pending = collect_company(company,records,lookup,engine,recovery,pilot_ciks)
            audit.update(counts)
            candidate_reports.append(dict(ticker=ticker,cik=cik,sector=company["sector"],pilot=pilot,**counts))
            for (concept,taxonomy,tag,policy),count in sorted(pending.items()):
                pending_reports.append(dict(ticker=ticker,cik=cik,sector=company["sector"],
                                            concept_code=concept,taxonomy=taxonomy,xbrl_tag=tag,
                                            policy_code=policy,pending_observations=count))
            strict_result = process_groups(strict,"strict",pilot,selector)
            # New issuers in the provisional baseline contain precisely the
            # strict data and lineage, not unverified provisional approvals.
            result_by_mode = {"strict":strict_result,
                              "provisional":(process_groups(provisional,"provisional",True,selector)
                                             if pilot else strict_result)}
            for mode,(datasets,summary,concept_counts) in result_by_mode.items():
                if not pilot and summary["evidence_provisional_candidate"]:
                    raise ValueError("Unverified new-issuer provisional data generated.")
                totals[mode].update(summary)
                concept_totals[mode].update(concept_counts)
                company_summaries[mode].append(dict(ticker=ticker,cik=cik,sector=company["sector"],pilot=pilot,
                    **{field:summary[field] for field in (
                        "accepted_candidates","reporting_groups","original_observations","latest_observations",
                        "historical_versions","additional_versions","groups_with_version_changes",
                        "unresolved_snapshots","version_status_selected","version_status_ambiguous",
                        "evidence_strict_accepted","evidence_provisional_candidate","evidence_unresolved"
                    )}))
                for name,rows in datasets.items():
                    writers[(mode,name)].writerows(rows)
                    if pilot:
                        pilot_output[(mode,name)].extend(rows)
            print(f"[{n:3d}/120] {ticker:10s} | strict {strict_result[1]['historical_versions']:5,d} | "
                  f"provisional baseline {result_by_mode['provisional'][1]['historical_versions']:5,d} | "
                  f"new evidence pending {counts['new_company_evidence_pending']:5,d}",flush=True)

    if len(company_ids)!=120 or company_ids != {r["cik"] for r in snapshot.manifest}:
        raise ValueError("Expanded issuer reconciliation failed.")
    if audit["raw_observations"] != snapshot.metadata["raw_observations"]:
        raise ValueError("Raw observation count mismatch.")
    for field in ("eligible","unit_mismatch","period_type_mismatch","unsupported_form","invalid_chronology"):
        if audit[f"audit_{field}"] != audit_meta["totals"].get(field,0):
            raise ValueError(f"Mapping audit count mismatch: {field}")
    if audit["mapping_pairs"] != audit_meta["totals"]["mapping_pairs"]:
        raise ValueError("Mapping pair count does not reconcile with prior audit.")
    if audit["audit_eligible"] != audit["eligible_in_version_window"]+audit["eligible_outside_version_window"]:
        raise ValueError("Eligible window reconciliation failed.")
    if sum(r["pending_observations"] for r in pending_reports) != audit["new_company_evidence_pending"]:
        raise ValueError("Pending scope evidence count mismatch.")
    if totals["strict"]["accepted_candidates"] != audit["strict_candidates"]:
        raise ValueError("Strict version input count mismatch.")
    if totals["provisional"]["accepted_candidates"] != audit["strict_candidates"]+audit["pilot_provisional_candidates"]:
        raise ValueError("Provisional baseline version input count mismatch.")
    if totals["strict"]["evidence_provisional_candidate"]:
        raise ValueError("Provisional evidence leaked into strict mode.")
    reconciled = {}
    baseline_missing_optional = {}
    for mode,name in old_files:
        reconciled[f"{mode}/{name}"] = reconcile_pilot_file(old_rows[(mode,name)],
                                                             pilot_output[(mode,name)],name,mode)
        prior = old_rows[(mode,name)]
        if prior:
            missing = sorted(set(FILES[name]) - set(prior[0]))
            if missing:
                baseline_missing_optional[f"{mode}/{name}"] = missing
    if any(file_sha(Path(path))!=digest for path,digest in old_hashes.items()):
        raise ValueError("Existing pilot version datasets changed.")
    if any(file_sha(CONFIG/name)!=digest for name,digest in config_hashes.items()) or file_sha(MATRIX_PATH)!=matrix_hash:
        raise ValueError("Mapping or evidence configuration changed.")
    for mode in MODES:
        write_csv(output/mode/"financial_version_summary.csv",company_summaries[mode])
        write_csv(output/mode/"mapping_evidence_summary.csv",
                  [dict(concept_code=k[0],mapping_status=k[1],historical_versions=v)
                   for k,v in sorted(concept_totals[mode].items())])
    write_csv(output/"company_candidate_decisions.csv",candidate_reports)
    write_csv(output/"new_company_pending_scope_groups.csv",pending_reports,
              ["ticker","cik","sector","concept_code","taxonomy","xbrl_tag","policy_code","pending_observations"])
    meta = dict(methodology="expanded_financial_versions_v1",
                source_snapshot_manifest_sha256=file_sha(snapshot.run_dir/"snapshot_manifest.json"),
                calendar_manifest_sha256=file_sha(calendar_dir/"calendar_manifest.json"),
                mapping_audit_manifest_sha256=file_sha(audit_dir/"mapping_audit_manifest.json"),
                configuration_sha256=config_hashes,pilot_recovery_matrix_sha256=matrix_hash,
                pilot_source_version_sha256=old_hashes,pilot_reconciliations=reconciled,
                legacy_baseline_optional_evidence_fields_absent=baseline_missing_optional,
                issuer_count=120,reference_quarters=len(quarters),partial_quarters_not_integrated=len(partial),
                provisional_baseline_only=True,new_issuer_provisional_rules_enabled=0,
                source_version_end_year_window=[2014,2026],candidate_decisions=dict(audit),
                mode_totals={mode:dict(counts) for mode,counts in totals.items()},
                new_company_pending_scope_groups=len(pending_reports),approvals_created=0,
                output_sha256={p.relative_to(output).as_posix():file_sha(p) for p in sorted(output.rglob("*.csv"))})
    (output/"financial_version_manifest.json").write_text(json.dumps(meta,indent=2),encoding="utf-8")
    print("\nCANDIDATE DECISION RECONCILIATION")
    for key,count in sorted(audit.items()):
        print(f"{key}: {count:,}")
    print("\nHISTORICAL VERSION SUMMARY")
    for mode in MODES:
        print(mode.upper())
        for key,count in sorted(totals[mode].items()):
            print(f"  {key}: {count:,}")
    print(f"New issuer pending scope groups: {len(pending_reports):,}")
    print("\nVALIDATION SUMMARY")
    print("Raw source and prior mapping audit reconciliation: PASSED")
    print("Historical numbering and availability intervals: PASSED")
    print("Snapshot and evidence-mode reconciliation: PASSED")
    for mode in MODES:
        print(f"Pilot {mode}: {reconciled[mode+'/historical_financial_versions.csv']:,} historical rows reconciled on all archived columns")
        print(f"Pilot {mode}: original/latest/unresolved snapshots reconciled")
    if baseline_missing_optional:
        print("Legacy strict evidence labels absent from archived comparison:")
        for name,fields in sorted(baseline_missing_optional.items()):
            print(f"  {name}: {', '.join(fields)}")
    print("New issuer provisional approvals: 0")
    print("Existing pilot files/configuration/database records modified: 0")
    print("Quarterly financial values: NOT YET GENERATED")
    print(f"Output: {output}")
    print("Expanded historical financial versions: COMPLETED")


if __name__ == "__main__":
    main()
