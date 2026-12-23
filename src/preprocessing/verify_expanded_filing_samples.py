"""Resumable technical and presentation verification of expanded FINLENS samples.

No mapping approvals, rule promotion, financial mutation, or database writes.
Run only one process against a worklist at a time. SEC requests use the existing
rate-limited archive client and cache. Completed filings are never fetched again
by this script; explicitly retry failed retrievals with --retry-failed.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

METHOD = "expanded_filing_verification_v1"
SECTORS = ("Technology", "Retail", "Manufacturing")
GROUP_FIELDS = ("cik", "ticker", "sector", "concept_code", "taxonomy", "xbrl_tag",
                "policy_code", "alignment_type", "priority")
KEY_FIELDS = ("cik", "accession_number")
SOURCE_FIELDS = ("cik", "ticker", "taxonomy", "xbrl_tag", "unit", "period_start",
                 "period_end", "accession_number", "filing_date", "form_type",
                 "source_record_hash", "source_file_hash")
WORKLIST_FILES = {"representative_verification_worklist.csv",
                  "prioritized_filing_worklist.csv", "scope_role_group_summary.csv",
                  "pending_scope_group_disposition.csv", "verification_concept_summary.csv"}


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def canonical_hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def atomic_write(path, write):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            write(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def write_json(path, data):
    atomic_write(path, lambda f: json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False))


def write_csv(path, rows, base=()):
    fields = list(dict.fromkeys([*base, *(k for row in rows for k in row)]))
    def write(handle):
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    atomic_write(path, write)


def filing_key(row):
    return tuple(row[k] for k in KEY_FIELDS)


def validate_input(samples, filings, groups, meta, snapshot):
    by_filing = defaultdict(list)
    by_group = defaultdict(list)
    registry = {r["cik"]: r for r in snapshot.registry}
    sources = {r["cik"]: r for r in snapshot.manifest}
    if (len(samples) != meta["representative_observations"]
            or len(filings) != meta["unique_filings"]
            or len(groups) != meta["scope_role_groups"]
            or len({r["review_id"] for r in samples}) != len(samples)):
        raise ValueError("Worklist cardinality or review ID reconciliation failed.")
    for row in samples:
        cik, accession = filing_key(row)
        if (not re.fullmatch(r"[0-9]{10}", cik)
                or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
                or cik not in registry or cik in snapshot.pilot_manifest
                or row["ticker"] != registry[cik]["ticker"]
                or row["sector"] != registry[cik]["sector"]
                or row["source_file_hash"] != sources[cik]["sha256"]
                or sources[cik]["status"] != "SUCCESS"
                or row["taxonomy"] != "us-gaap" or row["unit"] != "USD"
                or row["verification_status"] != "pending"
                or row["policy_code"] != "conditional"
                or row["source_same_day_conflict"].lower() not in {"true", "false"}
                or not Decimal(row["reported_value"]).is_finite()):
            raise ValueError(f"Invalid worklist source: {row['review_id']}")
        by_filing[(cik, accession)].append(row)
        by_group[row["scope_group_id"]].append(row)
    scheduled = {r["scope_group_id"]: r for r in groups if r["status"] == "scheduled"}
    if (len({r["scope_group_id"] for r in groups}) != len(groups)
            or len(scheduled) != meta["scheduled_scope_role_groups"]
            or set(scheduled) != set(by_group)
            or len({r["cik"] for r in samples}) != meta["companies_selected"]
            or meta["sample_minimum_distinct_filings"] != 3):
        raise ValueError("Scope-group reconciliation failed.")
    for gid, rows in by_group.items():
        group = scheduled[gid]
        if (len(rows) != 3 or int(group["scheduled_samples"]) != 3
                or len({(r["period_start"], r["period_end"]) for r in rows}) != 3
                or len({filing_key(r) for r in rows}) != 3
                or {r["sample_type"] for r in rows} != {"earliest_period", "middle_period", "latest_period"}
                or any(any(r[k] != group[k] for k in GROUP_FIELDS) for r in rows)):
            raise ValueError(f"Invalid distinct sample group: {gid}")
    if (len({filing_key(r) for r in filings}) != len(filings)
            or {filing_key(r) for r in filings} != set(by_filing)):
        raise ValueError("Filing queue reconciliation failed.")
    for filing in filings:
        rows = by_filing[filing_key(filing)]
        if (int(filing["representative_observations"]) != len(rows)
                or int(filing["priority"]) != min(int(r["priority"]) for r in rows)
                or any(any(r[k] != filing[k] for k in ("ticker", "sector", "filing_date"))
                       for r in rows)):
            raise ValueError("Filing attributes do not reconcile.")
    return by_filing, by_group


def choose_filings(filings, receipts, *, pilot=False, max_filings=6, all_filings=False,
                   retry_failed=False):
    pending = [f for f in filings if filing_key(f) not in receipts
               or (retry_failed and receipts[filing_key(f)]["status"] == "failed")]
    if pilot:
        # Fixed six-filing cohort, even if rerun after interruption.
        selected = []
        for sector in SECTORS:
            issuers = set()
            for filing in filings:
                if filing["sector"] == sector and filing["cik"] not in issuers:
                    selected.append(filing)
                    issuers.add(filing["cik"])
                    if len(issuers) == 2:
                        break
            if len(issuers) != 2:
                raise ValueError(f"Not enough distinct pilot issuers in {sector}.")
        keys = {filing_key(f) for f in selected}
        return [f for f in pending if filing_key(f) in keys]
    return pending if all_filings else pending[:max_filings]


def source_key(row):
    return (row["cik"], row["accession_number"], row["source_record_hash"])


def source_equal(sample, record):
    return (all(str(record[k] if record[k] is not None else "") == sample[k]
                for k in SOURCE_FIELDS)
            and Decimal(sample["reported_value"]) == record["reported_value"])


def build_observation_index(snapshot, samples, flatten_company):
    wanted = defaultdict(list)
    for row in samples:
        wanted[source_key(row)].append(row)
    manifests = {r["cik"]: r for r in snapshot.manifest}
    result = defaultdict(list)
    for cik in sorted({row["cik"] for row in samples}):
        records = flatten_company(manifests[cik], raw_dir=snapshot.raw_dir)
        for record in records:
            key = source_key(record)
            if key in wanted and any(source_equal(sample, record) for sample in wanted[key]):
                result[key].append(record)
    for sample in samples:
        matches = [r for r in result[source_key(sample)]
                   if r["xbrl_tag"] == sample["xbrl_tag"] and r["unit"] == "USD"]
        if len(matches) != 1 or not source_equal(sample, matches[0]):
            raise ValueError(f"Source observation resolution failed: {sample['review_id']} "
                             f"({len(matches)} matching source records)")
    return result


def receipt_path(directory, key):
    return directory / f"{key[0]}_{key[1]}.json"


def validate_receipt(receipt, fingerprint, key, samples):
    if (receipt["methodology"] != METHOD or receipt["input_fingerprint"] != fingerprint
            or tuple(receipt["filing_key"]) != key
            or receipt["status"] not in {"completed", "failed"}):
        raise ValueError(f"Checkpoint belongs to another run: {key}")
    if canonical_hash({k: v for k, v in receipt.items() if k != "receipt_sha256"}) != receipt["receipt_sha256"]:
        raise ValueError(f"Checkpoint checksum mismatch: {key}")
    expected = {r["review_id"]: r for r in samples}
    rows = receipt["observations"]
    if len(rows) != len(expected) or {r["review_id"] for r in rows} != set(expected):
        raise ValueError(f"Checkpoint sample mismatch: {key}")
    for row in rows:
        if (any(row.get(k) != v for k, v in expected[row["review_id"]].items())
                or row.get("semantic_verification_status") != "pending"
                or not row.get("match_status") or not row.get("scope_status")):
            raise ValueError(f"Checkpoint source identity/status mismatch: {key}")
    if (receipt["status"] == "completed") != (not receipt["errors"]):
        raise ValueError(f"Checkpoint error/status mismatch: {key}")


def load_receipts(directory, fingerprint, by_filing):
    result = {}
    for path in sorted(directory.glob("*.json")):
        receipt = read_json(path)
        key = tuple(receipt["filing_key"])
        if key not in by_filing or path != receipt_path(directory, key):
            raise ValueError(f"Unexpected checkpoint: {path}")
        validate_receipt(receipt, fingerprint, key, by_filing[key])
        result[key] = receipt
    return result


def process_filing(filing, rows, observation_index, client, loader,
                   verify_filing, extract_presentation_index, assess_observation, dataframe,
                   fingerprint):
    key = filing_key(filing)
    errors = {}
    try:
        verified = verify_filing(loader, filing["ticker"], *key, dataframe(rows), observation_index)
        if len(verified) != len(rows) or {r["review_id"] for r in verified} != {r["review_id"] for r in rows}:
            raise ValueError("Technical results do not reconcile.")
    except Exception as exc:
        errors["technical"] = f"{type(exc).__name__}: {exc}"
        verified = [dict(r, match_status="filing_failed", match_reason=errors["technical"],
                         semantic_verification_status="pending") for r in rows]
    try:
        presentation = extract_presentation_index(client, *key)
        assessed = [assess_observation(r, presentation) for r in verified]
    except Exception as exc:
        errors["presentation"] = f"{type(exc).__name__}: {exc}"
        assessed = [dict(r, scope_status="presentation_failed",
                         presentation_error=errors["presentation"]) for r in verified]
    receipt = dict(methodology=METHOD, input_fingerprint=fingerprint, filing_key=list(key),
                   status="failed" if errors else "completed", processed_at_utc=now(),
                   errors=errors, observations=assessed)
    receipt["receipt_sha256"] = canonical_hash(receipt)
    validate_receipt(receipt, fingerprint, key, rows)
    return receipt


def group_report(by_group, results):
    report = []
    for gid, samples in sorted(by_group.items()):
        found = [results[r["review_id"]] for r in samples if r["review_id"] in results]
        exact = sum(r["match_status"] == "exact_match" for r in found)
        primary = sum(r["scope_status"] == "primary_statement_candidate" for r in found)
        conflicts = sum(r["source_same_day_conflict"].lower() == "true" for r in samples)
        if len(found) < len(samples):
            status = "pending_samples"
        elif any(r["match_status"] == "filing_failed" or r["scope_status"] == "presentation_failed"
                 for r in found):
            status = "retrieval_review_required"
        elif conflicts or exact != len(samples):
            status = "technical_review_required"
        elif primary != len(samples):
            status = "scope_review_required"
        else:
            status = "all_exact_primary_candidates"
        report.append(dict(scope_group_id=gid, **{k:samples[0][k] for k in GROUP_FIELDS},
                           scheduled_samples=len(samples), processed_samples=len(found),
                           exact_matches=exact, primary_statement_candidates=primary,
                           same_day_conflict_samples=conflicts, evidence_status=status,
                           semantic_verification_status="pending", approved=False))
    return report


def publish_reports(output, filings, by_group, receipts, fingerprint):
    results = {r["review_id"]: r for rec in receipts.values() for r in rec["observations"]}
    observations = sorted(results.values(), key=lambda r:r["review_id"])
    filing_rows = []
    for f in filings:
        rec = receipts.get(filing_key(f))
        filing_rows.append(dict(f, status=rec["status"] if rec else "pending",
                                processed_observations=len(rec["observations"]) if rec else 0,
                                exact_matches=sum(r["match_status"]=="exact_match" for r in rec["observations"]) if rec else 0,
                                errors=json.dumps(rec["errors"]) if rec else ""))
    groups = group_report(by_group, results)
    concepts = []
    for concept in sorted({r["concept_code"] for r in groups}):
        subset = [r for r in groups if r["concept_code"] == concept]
        concepts.append(dict(concept_code=concept, scheduled_groups=len(subset),
                             **dict(Counter(r["evidence_status"] for r in subset))))
    scope_counts = Counter(r["scope_status"] for r in observations)
    match_counts = Counter(r["match_status"] for r in observations)
    group_counts = Counter(r["evidence_status"] for r in groups)
    filing_counts = Counter(r["status"] for r in filing_rows)
    files = {"verification_observation_results.csv": observations,
             "verification_filing_results.csv": filing_rows,
             "verification_scope_group_results.csv": groups,
             "verification_concept_summary.csv": concepts}
    for name, rows in files.items():
        write_csv(output/name, rows, ("review_id", "match_status", "scope_status") if "observation" in name else ())
    summary = dict(methodology=METHOD, input_fingerprint=fingerprint, generated_at_utc=now(),
                   total_filings=len(filings), filing_status=dict(filing_counts),
                   total_samples=sum(len(r) for r in by_group.values()), processed_samples=len(observations),
                   match_status=dict(match_counts), scope_status=dict(scope_counts),
                   group_status=dict(group_counts), evidence_approvals=0, database_modifications=0,
                   output_sha256={name:sha(output/name) for name in files},
                   checkpoint_sha256={f"{k[0]}_{k[1]}.json":r["receipt_sha256"] for k,r in sorted(receipts.items())})
    write_json(output/"verification_summary.json", summary)
    print("\nCUMULATIVE FILING STATUS")
    for status, count in sorted(filing_counts.items()):
        print(f"{status}: {count:,}")
    print(f"Processed samples: {len(observations):,}/{summary['total_samples']:,}")
    for label, counts in (("TECHNICAL MATCH STATUS", match_counts),
                          ("PRESENTATION SCOPE STATUS", scope_counts),
                          ("SCOPE GROUP STATUS", group_counts)):
        print(f"\n{label}")
        for status, count in sorted(counts.items()):
            print(f"{status}: {count:,}")
    print("\nVALIDATION SUMMARY")
    print("Source and worklist checksums: PASSED")
    print("Checkpoint identity and sample reconciliation: PASSED")
    print("Semantic approvals created: 0")
    print("Pilot datasets modified: 0")
    print("Database modifications: 0")
    print(f"Reports: {output}")
    return summary


def main():
    from src.preprocessing.flatten_facts import PROJECT_ROOT, load_expanded_snapshot, flatten_company
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run", type=Path, required=True)
    parser.add_argument("--calendar-dir", type=Path, required=True)
    parser.add_argument("--version-dir", type=Path, required=True)
    parser.add_argument("--worklist-dir", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pilot", action="store_true")
    mode.add_argument("--max-filings", type=int, default=6)
    mode.add_argument("--all", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args()
    if args.max_filings < 1:
        parser.error("--max-filings must be positive.")
    def project_path(path):
        return path if path.is_absolute() else PROJECT_ROOT/path
    snapshot = load_expanded_snapshot(args.expanded_run)
    worklist = project_path(args.worklist_dir)
    meta_path = worklist/"worklist_manifest.json"
    meta = read_json(meta_path)
    if (meta["methodology"] != "expanded_representative_worklist_v1"
            or meta["evidence_approvals"] != 0
            or set(meta["output_sha256"]) != WORKLIST_FILES):
        raise ValueError("Unexpected worklist manifest.")
    expected = [(snapshot.run_dir/"snapshot_manifest.json", meta["source_snapshot_manifest_sha256"]),
                (project_path(args.calendar_dir)/"calendar_manifest.json", meta["calendar_manifest_sha256"]),
                (project_path(args.version_dir)/"financial_version_manifest.json", meta["financial_version_manifest_sha256"])]
    expected += [(worklist/name, digest) for name,digest in meta["output_sha256"].items()]
    expected += [(PROJECT_ROOT/"config"/name, digest) for name,digest in meta["configuration_sha256"].items()]
    for path, digest in expected:
        if sha(path) != digest:
            raise ValueError(f"Input checksum mismatch: {path}")
    samples = read_csv(worklist/"representative_verification_worklist.csv")
    filings = read_csv(worklist/"prioritized_filing_worklist.csv")
    groups = read_csv(worklist/"scope_role_group_summary.csv")
    by_filing, by_group = validate_input(samples, filings, groups, meta, snapshot)
    fingerprint = sha(meta_path)
    output = worklist/"filing_verification"
    checkpoints = output/"checkpoints"
    receipts = load_receipts(checkpoints, fingerprint, by_filing)
    selected = choose_filings(filings, receipts, pilot=args.pilot, max_filings=args.max_filings,
                              all_filings=args.all, retry_failed=args.retry_failed)
    print("="*70)
    print("FINLENS EXPANDED TECHNICAL AND PRESENTATION VERIFICATION")
    print("="*70)
    print(f"Scheduled filings: {len(filings):,}")
    print(f"Existing checkpoints: {len(receipts):,}")
    print(f"Batch filings: {len(selected):,}")
    if selected:
        print("Resolving exact raw source observations before requesting SEC filings...")
        requested = [r for f in selected for r in by_filing[filing_key(f)]]
        observation_index = build_observation_index(snapshot, requested, flatten_company)
        print(f"Source samples resolved: {len(requested):,}")
        import pandas as pd
        from src.ingestion.filing_archive import FilingArchiveClient
        from src.ingestion.xbrl_instance import XBRLInstanceLoader
        from src.preprocessing.batch_verify_facts import verify_filing
        from src.preprocessing.extract_presentation_scope import extract_presentation_index, assess_observation
        failures = 0
        with FilingArchiveClient() as client:
            loader = XBRLInstanceLoader(client)
            try:
                for i, filing in enumerate(selected, 1):
                    key = filing_key(filing)
                    print(f"[{i}/{len(selected)}] {filing['ticker']} | {key[1]}", flush=True)
                    receipt = process_filing(filing, by_filing[key], observation_index, client, loader,
                                             verify_filing, extract_presentation_index, assess_observation,
                                             pd.DataFrame, fingerprint)
                    path = receipt_path(checkpoints, key)
                    if key in receipts:
                        # Retain previous failed attempt before replacing current checkpoint.
                        history = output/"failed_attempts"/f"{receipts[key]['receipt_sha256']}.json"
                        write_json(history, receipts[key])
                    write_json(path, receipt)
                    receipts[key] = receipt
                    counts = Counter(r["match_status"] for r in receipt["observations"])
                    print(f"  {receipt['status']} | {dict(counts)}", flush=True)
                    if receipt["errors"]:
                        print(f"  {receipt['errors']}", flush=True)
                    failures = failures+1 if receipt["status"] == "failed" else 0
                    if failures >= 3:
                        print("Stopped after three consecutive filing failures; inspect diagnostics before continuing.")
                        break
            except KeyboardInterrupt:
                print("\nInterrupted. Committed per-filing checkpoints preserved.")
            print(f"\nBatch network requests: {client.network_requests}")
            print(f"Batch cache hits: {client.cache_hits}")
    publish_reports(output, filings, by_group, receipts, fingerprint)
    print("\nExpanded filing verification batch: COMPLETED")


if __name__ == "__main__":
    main()
