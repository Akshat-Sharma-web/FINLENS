"""Standalone quarterly conversion, isolated by expanded run and evidence mode.

Reuse the validated pilot calculation engine. No missing-value imputation,
partial-calendar integration, new mapping approvals or database mutations.
"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from pathlib import Path

from src.preprocessing import convert_quarterly_financials as base

METHOD = "expanded_quarterly_conversion_v1"
ALIGNMENT_METHOD = "expanded_financial_period_alignment_v1"
MODES = ("strict", "provisional")
KEY = ("cik", "fiscal_year", "fiscal_quarter", "concept_code", "unit")
VERSION_KEY = (*KEY, "version_number")
ROLES = {"instant_balance", "standalone_quarter", "six_month_ytd",
         "nine_month_ytd", "annual_total", "opening_balance"}
FILES = ("quarterly_financial_versions.csv", "original_quarterly_financials.csv",
         "latest_quarterly_financials.csv", "flagged_quarterly_financials.csv",
         "quarterly_calculation_conflicts.csv")
FIELDS = ("ticker", "cik", "fiscal_year", "fiscal_quarter", "concept_code", "unit",
          "period_start", "period_end", "standardized_value", "calculation_method",
          "quality_status", "quality_reasons", "mapping_status", "evidence_level",
          "recovery_rule_ids", "provisional_source_count", "source_count",
          "all_sources_individually_verified", "version_number", "available_from",
          "available_until", "comparison_difference", "calendar_status",
          "source_lineage", "comparison_lineage", "methodology_version",
          "comparison_contains_provisional_inputs")


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, fields):
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def day(value):
    return date.fromisoformat(str(value)) if value not in (None, "") else None


def bool_field(value):
    if str(value).lower() not in ("true", "false"):
        raise ValueError(f"Invalid boolean: {value}")
    return str(value).lower() == "true"


def calendar_key(row):
    return (row["cik"], int(row["fiscal_year"]), int(row["fiscal_quarter"]))


def load_groups(rows, calendar, concepts, registry, mode):
    """Validate accounting roles, source intervals, and complete calendar keys."""
    if mode not in MODES:
        raise ValueError("Invalid dataset mode.")
    groups = defaultdict(list)
    counts = Counter()
    seen = set()
    for raw in rows:
        row = dict(raw)
        counts["input_rows"] += 1
        ck = calendar_key(row)
        cal = calendar.get(ck)
        if cal is None or row["cik"] not in registry or row["ticker"] != registry[row["cik"]]["ticker"]:
            raise ValueError("Financial source outside validated cohort/calendar.")
        concept = concepts.get(row["concept_code"])
        if concept is None or row["unit"] != concept["expected_unit"]:
            raise ValueError("Unknown concept or unexpected unit.")
        role = row["alignment_type"]
        if role not in ROLES or row["selection_status"] != "selected" or row["alignment_status"] != "matched":
            raise ValueError("Unselected or unknown alignment role.")
        if (role in {"instant_balance", "opening_balance"}) != (concept["period_type"] == "instant"):
            raise ValueError("Concept accounting period-type mismatch.")
        for left, right in (("quarter_start", "period_start"), ("quarter_end", "period_end"),
                            ("fiscal_year_start", "fiscal_year_start"), ("fiscal_year_end", "fiscal_year_end"),
                            ("boundary_available_from", "boundary_available_from")):
            if day(row[left]) != day(cal[right]):
                raise ValueError("Alignment/calendar boundary mismatch.")
        if row["calendar_status"] != cal["calendar_status"]:
            raise ValueError("Calendar evidence status mismatch.")
        start, end = day(row["period_start"]), day(row["period_end"])
        qstart, qend = day(cal["period_start"]), day(cal["period_end"])
        q = ck[2]
        if role == "opening_balance":
            from datetime import timedelta
            expected = (None, qstart - timedelta(days=1))
            if q != 1:
                raise ValueError("Opening balance outside Q1.")
        elif role == "instant_balance":
            expected = (None, qend)
        elif role == "standalone_quarter":
            expected = (qstart, qend)
        else:
            if {"six_month_ytd": 2, "nine_month_ytd": 3, "annual_total": 4}[role] != q:
                raise ValueError("Cumulative role assigned to wrong quarter.")
            expected = (day(cal["fiscal_year_start"]), qend)
        if (start, end) != expected:
            raise ValueError("Source does not match exact reporting period.")
        valid_from, valid_until = day(row["alignment_available_from"]), day(row["available_until"])
        available, filed = day(row["available_from"]), day(row["filing_date"])
        if not end <= filed <= available or valid_from != max(available, day(cal["boundary_available_from"])):
            raise ValueError("Source filing or alignment availability mismatch.")
        if valid_until is not None and valid_until < available:
            raise ValueError("Invalid original source availability interval.")
        usable = valid_until is None or valid_from <= valid_until
        if bool_field(row["usable_availability_interval"]) != usable:
            raise ValueError("Incorrect usable interval flag.")
        key = (ck, row["concept_code"], row["unit"], role, int(row["version_number"]))
        if key in seen:
            raise ValueError("Duplicate aligned financial version.")
        seen.add(key)
        base.validate_source_evidence(row, mode == "provisional")
        counts["aligned_" + row["mapping_status"]] += 1
        if not usable:
            counts["expired_rows"] += 1
            continue
        if role == "opening_balance":
            counts["opening_balance_rows"] += 1
            continue
        value = Decimal(row["standardized_value"])
        if not value.is_finite() or not row["source_record_hash"] or not row["source_file_hash"]:
            raise ValueError("Nonfinite or untraceable source.")
        row.update(fiscal_year=ck[1], fiscal_quarter=q, value=value,
                   valid_from=valid_from, valid_until=valid_until)
        groups[(ck[0], ck[1], row["concept_code"], row["unit"])].append(row)
        counts["eligible_rows"] += 1
        counts["eligible_" + row["mapping_status"]] += 1
    if counts["input_rows"] != sum(counts[k] for k in ("expired_rows", "opening_balance_rows", "eligible_rows")):
        raise ValueError("Input accounting roles do not reconcile.")
    return groups, counts


def convert(groups, calendar, mode):
    rows = []
    # Keep Decimal arithmetic exact for ordinary financial amounts, including
    # long fractional literals; calculate sufficient precision from each group.
    for key, observations in sorted(groups.items()):
        precision = max((len(r["value"].as_tuple().digits) +
                         abs(r["value"].as_tuple().exponent) for r in observations), default=1)
        with localcontext() as ctx:
            ctx.prec = max(100, 2 * precision + 10)
            for q in (1, 2, 3, 4):
                if (key[0], key[1], q) not in calendar:
                    continue
                rows.extend(base.generate_quarter_versions(key, observations, q))
    for row in rows:
        cal = calendar[calendar_key(row)]
        if (day(row["period_start"]), day(row["period_end"])) != (day(cal["period_start"]), day(cal["period_end"])):
            raise ValueError("Quarter output boundary mismatch.")
        if row["available_from"] < day(cal["boundary_available_from"]):
            raise ValueError("Quarter output predates calendar availability.")
        primary = json.loads(row["source_lineage"])
        comparison = json.loads(row["comparison_lineage"])
        row["comparison_contains_provisional_inputs"] = any(
            s["mapping_status"] == "provisional_candidate" for s in comparison)
        if mode == "strict" and any(s["mapping_status"] != "strict_accepted" for s in primary + comparison):
            raise ValueError("Provisional lineage in strict dataset.")
    # Reconstruct under the same high precision, not the default 28-digit context.
    max_precision = max((len(Decimal(r["standardized_value"]).as_tuple().digits) +
                         abs(Decimal(r["standardized_value"]).as_tuple().exponent) for r in rows), default=1)
    with localcontext() as ctx:
        ctx.prec = max(100, 2 * max_precision + 10,
                       2 * max((len(r["value"].as_tuple().digits) +
                                abs(r["value"].as_tuple().exponent)
                                for g in groups.values() for r in g), default=1) + 10)
        validated = base.validate_versions(rows)
    rows.sort(key=lambda r: (r["ticker"], r["cik"], r["fiscal_year"], r["fiscal_quarter"],
                             r["concept_code"], r["unit"], r["version_number"]))
    return rows, validated


def snapshots(rows):
    return {
        FILES[0]: rows,
        FILES[1]: [r for r in rows if r["version_number"] == 1],
        FILES[2]: [r for r in rows if r["available_until"] is None],
        FILES[3]: [r for r in rows if r["quality_status"] == "flagged"],
        FILES[4]: [r for r in rows if r["comparison_difference"] is not None
                   and Decimal(r["comparison_difference"]) != 0],
    }


NUMERIC = {"standardized_value", "comparison_difference", "source_value", "reported_value",
           "contribution_multiplier", "source_count", "provisional_source_count",
           "fiscal_year", "fiscal_quarter", "version_number"}
BOOLEAN = {"all_sources_individually_verified", "individually_verified", "comparison_contains_provisional_inputs"}
JSON_FIELDS = {"source_lineage", "comparison_lineage", "quality_reasons", "recovery_rule_ids"}


def equivalent(old, new, field=""):
    """Compare every archived attribute; legacy strict lineage omits later metadata."""
    if field in JSON_FIELDS and isinstance(old, str):
        old = json.loads(old)
        new = json.loads(new) if isinstance(new, str) else new
    if isinstance(old, dict):
        return isinstance(new, dict) and all(k in new and equivalent(v, new[k], k) for k, v in old.items())
    if isinstance(old, list):
        return isinstance(new, list) and len(old) == len(new) and all(equivalent(a, b) for a, b in zip(old, new))
    if old in (None, "") or new in (None, ""):
        return old in (None, "") and new in (None, "")
    if field in NUMERIC:
        return Decimal(str(old)) == Decimal(str(new))
    if field in BOOLEAN:
        return bool_field(old) == bool_field(new)
    return str(old) == str(new)


def compare_pilot(archived, generated):
    def keyed(rows):
        result = {}
        for r in rows:
            key = tuple(str(int(r[k])) if k in {"fiscal_year", "fiscal_quarter", "version_number"}
                        else r[k] for k in VERSION_KEY)
            if key in result:
                raise ValueError("Duplicate pilot comparison key.")
            result[key] = r
        return result
    old, new = keyed(archived), keyed(generated)
    if old.keys() != new.keys():
        raise ValueError(f"Pilot quarterly keys differ: {list(old.keys() ^ new.keys())[:3]}")
    for key, row in old.items():
        for field, value in row.items():
            if field not in new[key] or not equivalent(value, new[key][field], field):
                raise ValueError(f"Pilot quarterly mismatch: {key}, {field}")
    return len(old)


def coverage(latest, calendar, concepts, registry):
    expected = 11 * 4
    grouped = defaultdict(list)
    cal_count = Counter(k[0] for k in calendar)
    seen = set()
    for r in latest:
        key = (*calendar_key(r), r["concept_code"])
        if key in seen:
            raise ValueError("Duplicate latest concept/quarter.")
        seen.add(key)
        grouped[(r["cik"], r["concept_code"])].append(r)
    company = []
    for cik, registry_row in sorted(registry.items()):
        for concept in sorted(concepts):
            rows = grouped[(cik, concept)]
            n = len(rows)
            if n > cal_count[cik]:
                raise ValueError("Coverage exceeds complete calendar.")
            company.append(dict(cik=cik, ticker=registry_row["ticker"], sector=registry_row["sector"],
                                concept_code=concept, expected_quarters=expected,
                                complete_calendar_quarters=cal_count[cik], available_quarters=n,
                                strict_quarters=sum(r["mapping_status"] == "strict_accepted" for r in rows),
                                provisional_quarters=sum(r["mapping_status"] == "provisional_candidate" for r in rows),
                                flagged_quarters=sum(r["quality_status"] == "flagged" for r in rows),
                                missing_complete_quarters=cal_count[cik] - n,
                                coverage_pct=round(100*n/expected, 2)))
    summary = []
    for concept in sorted(concepts):
        rows = [r for r in company if r["concept_code"] == concept]
        total = {k: sum(r[k] for r in rows) for k in ("expected_quarters", "complete_calendar_quarters",
                 "available_quarters", "strict_quarters", "provisional_quarters", "flagged_quarters",
                 "missing_complete_quarters")}
        if total["strict_quarters"] + total["provisional_quarters"] != total["available_quarters"]:
            raise ValueError("Evidence coverage does not reconcile.")
        summary.append(dict(concept_code=concept, **total,
                            coverage_pct=round(100*total["available_quarters"]/total["expected_quarters"], 2),
                            complete_calendar_coverage_pct=round(100*total["available_quarters"]/total["complete_calendar_quarters"], 2)
                            if total["complete_calendar_quarters"] else ""))
    return company, summary


def main():
    from src.preprocessing.flatten_facts import PROJECT_ROOT, load_expanded_snapshot, file_sha, require_hash
    from src.preprocessing.audit_expanded_mapping_coverage import load_calendar

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run", type=Path, required=True)
    parser.add_argument("--calendar-dir", type=Path, required=True)
    parser.add_argument("--alignment-dir", type=Path, required=True)
    args = parser.parse_args()
    snapshot = load_expanded_snapshot(args.expanded_run)
    calendar_dir, calendar_rows, partial, cm = load_calendar(args.calendar_dir, snapshot)
    ad = args.alignment_dir if args.alignment_dir.is_absolute() else PROJECT_ROOT / args.alignment_dir
    manifest_path = ad / "alignment_manifest.json"
    am = json.loads(manifest_path.read_text(encoding="utf-8"))
    alignment_hash = file_sha(manifest_path)
    if (am["methodology"] != ALIGNMENT_METHOD or am["issuer_count"] != 120
        or am["source_snapshot_manifest_sha256"] != file_sha(snapshot.run_dir / "snapshot_manifest.json")
        or am["calendar_manifest_sha256"] != file_sha(calendar_dir / "calendar_manifest.json")
        or am["complete_quarters"] != len(calendar_rows) or am["expected_quarters"] != cm["expected_quarters"]
        or am["partial_quarters_excluded"] != len(partial)
        or any(am[k] != 0 for k in ("evidence_approvals", "financial_values_modified", "database_modifications"))):
        raise ValueError("Alignment lineage manifest mismatch.")
    vd = Path(am["version_dir"])
    if not vd.is_absolute():
        vd = PROJECT_ROOT / vd
    require_hash(vd / "financial_version_manifest.json", am["financial_version_manifest_sha256"], "financial version manifest")
    for name, h in am["configuration_sha256"].items():
        require_hash(PROJECT_ROOT / "config" / name, h, name)
    for mode in MODES:
        for filename in ("aligned_financial_versions.csv", "unmatched_financial_versions.csv"):
            if f"{mode}/{filename}" not in am["output_sha256"]:
                raise ValueError("Missing aligned or unmatched input checksum.")
    for name, h in am["output_sha256"].items():
        require_hash(ad / name, h, name)
    for name, h in am["pilot_alignment_sha256"].items():
        require_hash(Path(name), h, "pilot alignment")
    calendar = {calendar_key(r): r for r in calendar_rows}
    registry = {r["cik"]: r for r in snapshot.registry}
    concepts_path = PROJECT_ROOT / "config" / "financial_concepts.csv"
    concept_rows = read_csv(concepts_path)
    concepts = {r["concept_code"]: r for r in concept_rows}
    if len(calendar) != len(calendar_rows) or len(registry) != 120 or len(concepts) != len(concept_rows):
        raise ValueError("Duplicate reference key.")
    if set(calendar) & {calendar_key(r) for r in partial}:
        raise ValueError("Partial calendar overlaps complete calendar.")
    pilots = set(snapshot.pilot_manifest)
    output = PROJECT_ROOT / "data" / "processed" / "quarterly_financials_expanded" / snapshot.raw_dir.name / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output.mkdir(parents=True, exist_ok=False)
    mode_counts, pilot_counts, pilot_hashes = {}, {}, {}
    print("=" * 70)
    print("FINLENS EXPANDED STANDALONE QUARTERLY CONVERSION")
    print("=" * 70)
    print(f"Complete calendar quarters: {len(calendar):,}/{am['expected_quarters']:,}")
    for mode in MODES:
        print(f"\nProcessing {mode}...", flush=True)
        rows = read_csv(ad / mode / "aligned_financial_versions.csv")
        unmatched = read_csv(ad / mode / "unmatched_financial_versions.csv")
        expected = am["mode_counts"][mode]
        if len(rows) != expected["aligned_rows"] or len(unmatched) != expected["unmatched_source_versions"]:
            raise ValueError("Aligned/unmatched input row count mismatch.")
        groups, counts = load_groups(rows, calendar, concepts, registry, mode)
        if counts["expired_rows"] != expected["expired_before_alignment"] or counts["eligible_rows"] + counts["opening_balance_rows"] != expected["usable_rows"]:
            raise ValueError("Usable input reconciliation failed.")
        versions, validated = convert(groups, calendar, mode)
        datasets = snapshots(versions)
        out = output / mode
        out.mkdir()
        old = PROJECT_ROOT / "data" / "processed" / ("quarterly_financials" if mode == "strict" else "quarterly_financials_provisional")
        for filename, result in datasets.items():
            archived_path = old / filename
            pilot_hashes[str(archived_path)] = file_sha(archived_path)
            pilot_counts[f"{mode}/{filename}"] = compare_pilot(
                read_csv(archived_path), [r for r in result if r["cik"] in pilots])
            write_csv(out / filename, result, FIELDS)
        latest = datasets[FILES[2]]
        company, summary = coverage(latest, calendar, concepts, registry)
        write_csv(out / "quarterly_company_concept_coverage.csv", company, list(company[0]))
        write_csv(out / "quarterly_concept_coverage.csv", summary, list(summary[0]))
        company_summary = []
        by_company = defaultdict(Counter)
        for r in versions:
            by_company[r["cik"]][r["calculation_method"]] += 1
        for cik, reg in sorted(registry.items()):
            c = by_company[cik]
            company_summary.append(dict(cik=cik, ticker=reg["ticker"], sector=reg["sector"],
                                        direct=c["direct"], ytd_difference=c["ytd_difference"],
                                        annual_difference=c["annual_difference"], total_versions=sum(c.values())))
        write_csv(out / "quarterly_company_summary.csv", company_summary, list(company_summary[0]))
        quality = Counter(reason for r in versions for reason in json.loads(r["quality_reasons"]))
        write_csv(out / "quarterly_quality_reason_summary.csv",
                  [dict(quality_reason=k, historical_versions=v) for k,v in sorted(quality.items())],
                  ["quality_reason", "historical_versions"])
        counts.update(historical_versions=len(versions), original_observations=len(datasets[FILES[1]]),
                      latest_observations=len(latest), historical_groups=len(validated),
                      groups_without_open_version=len(validated)-len(latest),
                      flagged_versions=len(datasets[FILES[3]]), direct_derived_conflicts=len(datasets[FILES[4]]),
                      provisional_versions=sum(r["mapping_status"] == "provisional_candidate" for r in versions),
                      provisional_latest=sum(r["mapping_status"] == "provisional_candidate" for r in latest),
                      provisional_comparison_versions=sum(r["comparison_contains_provisional_inputs"] for r in versions))
        counts.update(Counter(r["calculation_method"] for r in versions))
        counts["unmatched_source_versions_preserved_upstream"] = len(unmatched)
        counts["unresolved_source_versions_preserved_upstream"] = sum(r["alignment_status"] == "unresolved_selection" for r in unmatched)
        if counts["original_observations"] != counts["historical_groups"] or counts["historical_versions"] != sum(counts[k] for k in ("direct","ytd_difference","annual_difference")):
            raise ValueError("Quarterly output reconciliation failed.")
        mode_counts[mode] = dict(counts)
        for k, n in sorted(counts.items()):
            print(f"  {k}: {n:,}")
        del rows, unmatched, groups, versions, validated, datasets, latest
    require_hash(manifest_path, alignment_hash, "alignment manifest")
    for name, h in am["output_sha256"].items():
        require_hash(ad / name, h, name)
    for name, h in pilot_hashes.items():
        require_hash(Path(name), h, "pilot quarterly output")
    manifest = dict(methodology=METHOD, source_snapshot_manifest_sha256=am["source_snapshot_manifest_sha256"],
                    calendar_manifest_sha256=am["calendar_manifest_sha256"],
                    alignment_manifest_sha256=alignment_hash,
                    financial_version_manifest_sha256=am["financial_version_manifest_sha256"],
                    semantic_recovery_manifest_sha256=am["semantic_recovery_manifest_sha256"],
                    alignment_dir=str(ad), calendar_dir=str(calendar_dir), issuer_count=len(registry),
                    configuration_sha256=am["configuration_sha256"],
                    complete_quarters=len(calendar), expected_quarters=am["expected_quarters"],
                    partial_quarters_excluded=len(partial), mode_counts=mode_counts,
                    pilot_quarterly_reconciliations=pilot_counts, pilot_quarterly_sha256=pilot_hashes,
                    missing_values_imputed=0, evidence_approvals=0, database_modifications=0,
                    network_requests=0, output_sha256={p.relative_to(output).as_posix():file_sha(p) for p in sorted(output.rglob("*.csv"))})
    (output / "quarterly_conversion_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("\nVALIDATION SUMMARY")
    print("Source manifests, exact accounting roles and complete calendar boundaries: PASSED")
    print("Lineage reconstruction, evidence isolation and availability intervals: PASSED")
    print("Original/latest snapshots and missingness reconciliation: PASSED")
    for name,n in pilot_counts.items():
        print(f"Pilot {name}: {n:,} rows reconciled")
    print("No imputation, approvals, database or pilot modifications.")
    print(f"Output: {output}")
    print("Expanded quarterly financial conversion: COMPLETED")


if __name__ == "__main__":
    main()
