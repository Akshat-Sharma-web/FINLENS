"""Audit expanded financial concept candidates without granting evidence approvals.

Reads the explicit validated SEC snapshot and version-2 calendar snapshot.
Does not write to configuration, original pilot datasets, or PostgreSQL.
Calendar matches are potential inputs, NOT accepted standardized financials.
"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT, load_expanded_snapshot, flatten_dataset, file_sha, require_hash,
)

CONFIG = PROJECT_ROOT / "config"
REPORT_ROOT = PROJECT_ROOT / "reports" / "data_quality" / "expanded_mappings"
FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A"}
DIRECT_ROLES = {"instant_balance", "standalone_quarter"}
SUMMARY_ROLES = ("instant_balance", "standalone_quarter", "six_month_ytd",
                 "nine_month_ytd", "annual_total", "opening_balance")
CONFIG_NAMES = ("financial_concepts.csv", "concept_mappings.csv",
                "mapping_policies.csv", "mapping_policy_assignments.csv",
                "provisional_recovery_rules.csv", "scope_verification_evidence.csv")


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, fields=None):
    rows = list(rows)
    if fields is None:
        fields = list(dict.fromkeys(k for r in rows for k in r))
    if not fields:
        raise ValueError(f"No columns for {path.name}")
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def unique_index(rows, fields, label):
    result = {}
    for row in rows:
        key = tuple(row[field] for field in fields)
        if key in result:
            raise ValueError(f"Duplicate {label}: {key}")
        result[key] = row
    return result


def parse_bool(value):
    value = str(value).strip().lower()
    if value not in {"true", "false"}:
        raise ValueError(f"Invalid policy boolean: {value}")
    return value == "true"


def load_mappings(directory=CONFIG):
    concepts = unique_index(read_csv(directory / "financial_concepts.csv"), ("concept_code",), "concept")
    policies = unique_index(read_csv(directory / "mapping_policies.csv"), ("policy_code",), "policy")
    mapping_key = ("concept_code", "taxonomy", "xbrl_tag")
    mappings = unique_index(read_csv(directory / "concept_mappings.csv"), mapping_key, "mapping")
    assignments = unique_index(read_csv(directory / "mapping_policy_assignments.csv"), mapping_key, "assignment")
    if set(mappings) != set(assignments):
        raise ValueError("Concept mappings and policy assignments differ.")
    index = defaultdict(list)
    for key, row in sorted(mappings.items()):
        code, taxonomy, tag = key
        concept = concepts[(code,)]
        assignment = assignments[key]
        policy = policies[(assignment["policy_code"],)]
        if concept["period_type"] not in {"instant", "duration"}:
            raise ValueError(f"Unsupported mapped period type for {code}: {concept['period_type']}")
        auto = parse_bool(policy["automatic_selection"])
        scope = parse_bool(policy["requires_scope_verification"])
        index[(taxonomy, tag)].append({
            "concept_code": code, "taxonomy": taxonomy, "xbrl_tag": tag,
            "period_type": concept["period_type"], "expected_unit": concept["expected_unit"],
            "policy_code": policy["policy_code"], "automatic_selection": auto,
            "requires_scope_verification": scope,
            "direct_policy_candidate": policy["policy_code"] == "direct" and auto and not scope,
        })
    return {key[0]: val for key, val in concepts.items()}, index, len(mappings)


def parse_day(value):
    return date.fromisoformat(str(value))


def load_calendar(directory, snapshot):
    directory = Path(directory)
    if not directory.is_absolute():
        directory = PROJECT_ROOT / directory
    manifest_path = directory / "calendar_manifest.json"
    meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (meta["methodology"] != "expanded_fiscal_calendar_v2"
            or meta["source_snapshot_manifest_sha256"] != file_sha(snapshot.run_dir / "snapshot_manifest.json")
            or meta["pilot_quarters_reconciled"] != 264 or meta["pilot_annual_reconciled"] != 66
            or meta["issuer_count"] != 120):
        raise ValueError("Calendar is not the corresponding validated expanded snapshot.")
    for name, digest in meta["output_sha256"].items():
        require_hash(directory / name, digest, name)
    complete = read_csv(directory / "quarterly_fiscal_calendar.csv")
    partial = read_csv(directory / "partial_quarter_candidates.csv")
    if (len(complete) != meta["generated_quarters"]
            or len(partial) != meta["partial_quarter_candidates_not_integrated"]):
        raise ValueError("Calendar manifest count mismatch.")
    return directory, complete, partial, meta


def period_index(rows, partial=False):
    """Associate observed dates with accounting roles, never fabricate periods."""
    index = defaultdict(list)
    quarter_keys = set()
    for r in rows:
        cik, fy, q = r["cik"], int(r["fiscal_year"]), int(r["fiscal_quarter"])
        group = (cik, fy, q)
        if group in quarter_keys or q not in (1, 2, 3, 4) or not 2015 <= fy <= 2025:
            raise ValueError(f"Invalid or duplicate calendar key: {group}")
        quarter_keys.add(group)
        start, end = parse_day(r["period_start"]), parse_day(r["period_end"])
        fy_start = parse_day(r["fiscal_year_start"])
        available = parse_day(r["boundary_available_from"])
        if not fy_start <= start <= end <= available:
            raise ValueError(f"Invalid calendar chronology: {group}")
        if partial and q == 4:
            raise ValueError("Partial quarter audit cannot invent an annual boundary.")
        def register(a, b, role):
            index[(cik, a, b)].append((fy, q, role, end, available))
        register(None, end, "instant_balance")
        register(start, end, "standalone_quarter")
        if q in (2, 3, 4):
            register(fy_start, end, {2: "six_month_ytd", 3: "nine_month_ytd", 4: "annual_total"}[q])
        if q == 1:
            register(None, start - timedelta(days=1), "opening_balance")
    return index, quarter_keys


def eligibility(record, mapping):
    """Technical eligibility only, not accounting-scope approval."""
    if record["unit"] != mapping["expected_unit"]:
        return "unit_mismatch"
    if (record["period_start"] is None) != (mapping["period_type"] == "instant"):
        return "period_type_mismatch"
    if record["form_type"] not in FORMS:
        return "unsupported_form"
    end, start, filed = record["period_end"], record["period_start"], record["filing_date"]
    if (start is not None and start > end) or filed < end:
        return "invalid_chronology"
    return "eligible"


def coverage_counts(groups):
    """Counts distinct quarterly keys rather than repeated source filings."""
    return {
        "direct_role_quarters": len(groups["direct_role"]),
        "direct_policy_role_quarters": len(groups["direct_policy_role"]),
        "direct_role_quarters_by_90d": len(groups["direct_by_90d"]),
        "direct_policy_role_quarters_by_90d": len(groups["direct_policy_by_90d"]),
        "cumulative_input_quarters": len(groups["cumulative"]),
        "opening_balance_quarters": len(groups["opening"]),
        "partial_direct_role_quarters_not_integrated": len(groups["partial_direct"]),
    }


def add_roles(groups, role_matches, mapping, filing_date, partial=False):
    for fy, q, role, end, boundary_available in role_matches:
        key = (fy, q)
        if partial:
            if role in DIRECT_ROLES:
                groups["partial_direct"].add(key)
            continue
        if role in DIRECT_ROLES:
            groups["direct_role"].add(key)
            early = max(filing_date, boundary_available) <= end + timedelta(days=90)
            if early:
                groups["direct_by_90d"].add(key)
            if mapping["direct_policy_candidate"]:
                groups["direct_policy_role"].add(key)
                if early:
                    groups["direct_policy_by_90d"].add(key)
        elif role == "opening_balance":
            groups["opening"].add(key)
        else:
            groups["cumulative"].add(key)


def pct(n, d):
    return round(100 * n / d, 2) if d else ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run", type=Path, required=True)
    parser.add_argument("--calendar-dir", type=Path, required=True)
    args = parser.parse_args()
    snapshot = load_expanded_snapshot(args.expanded_run)
    calendar_dir, quarters, partial, meta = load_calendar(args.calendar_dir, snapshot)
    complete_index, quarter_keys = period_index(quarters)
    partial_index, partial_keys = period_index(partial, partial=True)
    if quarter_keys & partial_keys:
        raise ValueError("Partial and complete calendar keys overlap.")
    calendar_counts = Counter(k[0] for k in quarter_keys)
    partial_counts = Counter(k[0] for k in partial_keys)
    config_hashes = {name:file_sha(CONFIG / name) for name in CONFIG_NAMES}
    concepts, tag_index, mapping_count = load_mappings()
    mapping_by_key = {(m["concept_code"], m["taxonomy"], m["xbrl_tag"]): m
                      for entries in tag_index.values() for m in entries}
    approved_ciks = {r["cik"] for r in snapshot.manifest}
    if len(approved_ciks) != 120 or any(k[0] not in approved_ciks for k in quarter_keys | partial_keys):
        raise ValueError("Calendar cohort mismatch.")
    total = Counter()
    policy_counts = defaultdict(Counter)
    company_rows, company_concepts, tag_rows = [], [], []
    concept_totals = defaultdict(Counter)
    print("=" * 70)
    print("FINLENS EXPANDED FINANCIAL MAPPING CANDIDATE AUDIT")
    print("=" * 70)
    print(f"Companies: {len(approved_ciks)} | Concepts: {len(concepts)} | Mapping definitions: {mapping_count}")
    print(f"Complete calendar quarters: {len(quarter_keys):,}")
    print(f"Partial calendar candidates (audit only): {len(partial_keys):,}")
    print("No mapping approvals will be granted.")
    for number, (company, records) in enumerate(flatten_dataset(args.expanded_run), 1):
        cik, ticker = company["cik"], company["ticker"]
        counters = Counter()
        by_concept = defaultdict(lambda: defaultdict(set))
        tag_groups = defaultdict(Counter)
        tag_dates = {}
        tag_quarters = defaultdict(set)
        for record in records:
            counters["raw_observations"] += 1
            mappings = tag_index.get((record["taxonomy"], record["xbrl_tag"]), ())
            if mappings:
                counters["raw_observations_with_mapped_tag"] += 1
            for mapping in mappings:
                code, policy = mapping["concept_code"], mapping["policy_code"]
                key = (code, mapping["taxonomy"], mapping["xbrl_tag"])
                group = tag_groups[key]
                policy_count = policy_counts[policy]
                for c in (counters, group, policy_count):
                    c["mapping_pairs"] += 1
                status = eligibility(record, mapping)
                for c in (counters, group, policy_count):
                    c[status] += 1
                if status != "eligible":
                    continue
                period = (cik, record["period_start"], record["period_end"])
                roles = complete_index.get(period, ())
                partial_roles = partial_index.get(period, ())
                if roles:
                    for c in (counters, group, policy_count):
                        c["complete_calendar_matched_pairs"] += 1
                        c["complete_calendar_aligned_roles"] += len(roles)
                    add_roles(by_concept[code], roles, mapping, record["filing_date"])
                    for fy,q,role,_,_ in roles:
                        group[role] += 1
                        tag_quarters[key].add((fy,q))
                    date_pair = (record["filing_date"], record["accession_number"])
                    old = tag_dates.get(key)
                    if old is None:
                        tag_dates[key] = [date_pair, date_pair]
                    else:
                        old[0] = min(old[0],date_pair)
                        old[1] = max(old[1],date_pair)
                else:
                    for c in (counters, group, policy_count):
                        c["no_complete_calendar_match"] += 1
                if partial_roles:
                    for c in (counters, group, policy_count):
                        c["partial_calendar_matched_pairs"] += 1
                    add_roles(by_concept[code], partial_roles, mapping, record["filing_date"], True)
        for code in sorted(concepts):
            counts = coverage_counts(by_concept[code])
            row = dict(ticker=ticker,cik=cik,sector=company["sector"],concept_code=code,
                       expected_research_quarters=44,complete_calendar_quarters=calendar_counts[cik],
                       partial_calendar_quarters=partial_counts[cik],**counts)
            row["direct_role_coverage_pct_of_resolved_calendar"] = pct(counts["direct_role_quarters"],calendar_counts[cik])
            row["direct_role_coverage_pct_of_research_grid"] = pct(counts["direct_role_quarters"],44)
            company_concepts.append(row)
            concept_totals[code].update(counts)
            if counts["direct_role_quarters"]:
                concept_totals[code]["companies_with_direct_role_candidate"] += 1
            if counts["direct_policy_role_quarters"]:
                concept_totals[code]["companies_with_direct_policy_candidate"] += 1
            if counts["direct_role_quarters"] > calendar_counts[cik]:
                raise ValueError("Concept quarter coverage exceeds resolved calendar.")
        for (code,taxonomy,tag),group in sorted(tag_groups.items()):
            dates = tag_dates.get((code,taxonomy,tag), [("",""),("","")])
            mapping = mapping_by_key[(code,taxonomy,tag)]
            tag_rows.append(dict(ticker=ticker,cik=cik,sector=company["sector"],
                                 concept_code=code,taxonomy=taxonomy,xbrl_tag=tag,
                                 policy_code=mapping["policy_code"],
                                 automatic_selection=mapping["automatic_selection"],
                                 requires_scope_verification=mapping["requires_scope_verification"],
                                 distinct_matched_company_quarters=len(tag_quarters[(code,taxonomy,tag)]),
                                 earliest_matched_filing_date=dates[0][0],
                                 earliest_matched_accession=dates[0][1],
                                 latest_matched_filing_date=dates[1][0],
                                 latest_matched_accession=dates[1][1],
                                 **{name:group[name] for name in ("mapping_pairs","eligible",
                                      "unit_mismatch","period_type_mismatch","unsupported_form","invalid_chronology",
                                      "complete_calendar_matched_pairs","no_complete_calendar_match",
                                      "partial_calendar_matched_pairs","complete_calendar_aligned_roles",*SUMMARY_ROLES)}))
        company_rows.append(dict(ticker=ticker,cik=cik,sector=company["sector"],
                                 complete_calendar_quarters=calendar_counts[cik],partial_calendar_quarters=partial_counts[cik],
                                 concepts_with_direct_role_candidates=sum(bool(by_concept[c]["direct_role"]) for c in concepts),
                                 concepts_with_direct_policy_candidates=sum(bool(by_concept[c]["direct_policy_role"]) for c in concepts),
                                 **counters))
        total.update(counters)
        print(f"[{number:3d}/120] {ticker:10s} | {counters['complete_calendar_matched_pairs']:6,d} matched pairs | "
              f"{company_rows[-1]['concepts_with_direct_role_candidates']:2d} concepts", flush=True)
    terminal = ("eligible","unit_mismatch","period_type_mismatch","unsupported_form","invalid_chronology")
    if len(company_rows) != 120 or total["raw_observations"] != snapshot.metadata["raw_observations"]:
        raise ValueError("Raw observation/cohort reconciliation failed.")
    if (total["mapping_pairs"] != sum(total[k] for k in terminal)
            or total["eligible"] != total["complete_calendar_matched_pairs"]+total["no_complete_calendar_match"]
            or total["mapping_pairs"] != sum(c["mapping_pairs"] for c in policy_counts.values())
            or total["mapping_pairs"] != sum(r["mapping_pairs"] for r in tag_rows)):
        raise ValueError("Mapping pair reconciliation failed.")
    if len(company_concepts) != len(concepts)*120:
        raise ValueError("Company concept grid reconciliation failed.")
    if any(file_sha(CONFIG/name) != digest for name,digest in config_hashes.items()):
        raise ValueError("Configuration changed during mapping audit.")
    output = REPORT_ROOT / snapshot.raw_dir.name / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output.mkdir(parents=True,exist_ok=False)
    # Include zero counts explicitly for all concepts (including unmapped proxies).
    concept_summary = []
    for code in sorted(concepts):
        counts = concept_totals[code]
        row = dict(concept_code=code,complete_calendar_quarters=len(quarter_keys),expected_research_quarters=5280)
        row.update({k:counts[k] for k in (*coverage_counts(defaultdict(set)), "companies_with_direct_role_candidate", "companies_with_direct_policy_candidate")})
        row["direct_role_coverage_pct_of_resolved_calendar"] = pct(row["direct_role_quarters"], len(quarter_keys))
        row["direct_role_coverage_pct_of_research_grid"] = pct(row["direct_role_quarters"], 5280)
        concept_summary.append(row)
    policy_summary = [dict(policy_code=policy, **{k:counts[k] for k in ("mapping_pairs",*terminal,
                      "complete_calendar_matched_pairs","no_complete_calendar_match",
                      "partial_calendar_matched_pairs","complete_calendar_aligned_roles")})
                      for policy,counts in sorted(policy_counts.items())]
    write_csv(output/"company_mapping_summary.csv",company_rows)
    write_csv(output/"company_concept_candidate_coverage.csv",company_concepts)
    write_csv(output/"concept_candidate_coverage.csv",concept_summary)
    write_csv(output/"candidate_tag_groups.csv",tag_rows)
    write_csv(output/"mapping_policy_summary.csv",policy_summary)
    report = dict(methodology="expanded_mapping_candidate_audit_v1",
                  source_snapshot_manifest_sha256=file_sha(snapshot.run_dir/"snapshot_manifest.json"),
                  calendar_manifest_sha256=file_sha(calendar_dir/"calendar_manifest.json"),
                  configuration_sha256=config_hashes,companies=120,concepts=len(concepts),
                  mapping_definitions=mapping_count,complete_calendar_quarters=len(quarter_keys),
                  partial_calendar_quarters_not_integrated=len(partial_keys),totals=dict(total),
                  mapping_approvals_created=0,financial_values_selected=0,
                  output_sha256={p.name:file_sha(p) for p in sorted(output.glob("*.csv"))})
    (output/"mapping_audit_manifest.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print("\nMAPPING PAIR RECONCILIATION")
    for key in ("raw_observations","raw_observations_with_mapped_tag","mapping_pairs",*terminal,
                "complete_calendar_matched_pairs","no_complete_calendar_match",
                "partial_calendar_matched_pairs","complete_calendar_aligned_roles"):
        print(f"{key}: {total[key]:,}")
    print("\nPOLICY COVERAGE (CANDIDATES, NOT APPROVALS)")
    for row in policy_summary:
        print(f"{row['policy_code']:25s} | {row['eligible']:8,d} eligible | {row['complete_calendar_matched_pairs']:8,d} aligned")
    print("\nCONCEPT COVERAGE (DIRECT REPORTING ROLES ONLY)")
    for row in concept_summary:
        print(f"{row['concept_code']:42s} | {row['direct_role_quarters']:4,d}/{len(quarter_keys):,} | "
              f"{row['direct_policy_role_quarters']:4,d} direct-policy | {row['companies_with_direct_role_candidate']:3d}/120 issuers")
    print("\nVALIDATION SUMMARY")
    print("Raw observation and company-concept reconciliation: PASSED")
    print("Mapping pair and policy reconciliation: PASSED")
    print("Exact reporting-period matching: PASSED")
    print("Existing configuration checksums: PRESERVED")
    print("Partial calendar matches: AUDIT ONLY")
    print("Financial values selected: 0")
    print("Evidence approvals: 0")
    print("Database modifications: 0")
    print("Network requests: 0")
    print(f"Output: {output}")
    print("Expanded mapping candidate audit: COMPLETED")


if __name__ == "__main__":
    main()
