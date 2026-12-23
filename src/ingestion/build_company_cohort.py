"""FINLENS: select an auditable, historically evidence-screened 120-CIK cohort.

Run: python -m src.ingestion.build_company_cohort
Requires completed inspect_historical_universe and verify_historical_listings.
Selection: two existing pilots plus 38 additional issuers per sector, from the
precommitted hash-ranked queue. A dated positive equity/exchange disclosure is
required. Unresolved cases are withheld, not asserted to be unlisted.

The current company/ticker list, post-2014 data and financial performance play
no role in selection. No existing config, raw cache entries or database tables
are overwritten. New SEC source prefixes are cached by the existing client.
"""

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from src.ingestion.verify_historical_listings import (
    ArchiveCache,
    BASE,
    END,
    INDEX_MAX,
    PREFIX_BYTES,
    REPORTS,
    SECTORS,
    SEED,
    cover_evidence,
    load_candidates,
    parse_index,
    rank_candidates,
    sha,
    write_csv,
)

TARGET_PER_SECTOR = 40
PILOT_STATUS = "equity_exchange_evidence_found"
METHODOLOGY = "historical_equity_evidence_cohort_v1"


def checked_csv(path, manifest):
    raw = path.read_bytes()
    if sha(raw) != manifest["output_sha256"][path.name]:
        raise ValueError(f"Checksum mismatch: {path}")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def load_validated_pilot(directory):
    if directory is None:
        options = sorted(p for p in REPORTS.glob("listing_pilot_*")
                         if (p / "manifest.json").is_file())
        if not options:
            raise FileNotFoundError("Run verify_historical_listings first.")
        directory = options[-1]
    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest["sampling_seed"] != SEED or manifest["cutoff"] != END.isoformat():
        raise ValueError("Pilot methodology does not match locked sampling rules.")
    source, rows, source_hash = load_candidates(Path(manifest["candidate_frame"]))
    if source_hash != manifest["candidate_sha256"]:
        raise ValueError("Candidate source changed after pilot.")
    ranked = rank_candidates(rows)
    queue = checked_csv(directory / "ranked_candidate_queue.csv", manifest)
    expected = [{k: str(v) for k, v in row.items()} for row in ranked]
    if queue != expected:
        raise ValueError("Ranked candidate queue does not reproduce from source.")
    pilot = checked_csv(directory / "pilot_listing_evidence.csv", manifest)
    if len(pilot) != 6 or len({r["cik"] for r in pilot}) != 6:
        raise ValueError("Expected six unique pilot evidence records.")
    if any(r["listing_evidence_status"] != PILOT_STATUS for r in pilot):
        raise ValueError("Unresolved pilot listings must be reviewed before expansion.")
    pilot_ciks = {r["cik"] for r in queue if r["pilot_ticker"]}
    if pilot_ciks != {r["cik"] for r in pilot}:
        raise ValueError("Pilot CIK mismatch.")
    if Counter(r["candidate_sector"] for r in queue if r["pilot_ticker"]) != dict.fromkeys(SECTORS, 2):
        raise ValueError("Pilot sector balance changed.")
    return directory, manifest, queue, {r["cik"]: r for r in pilot}


def load_indexes(client, manifest, candidate_ids):
    annual = defaultdict(list)
    withdrawals = defaultdict(list)
    accessions = defaultdict(set)
    source_metadata = []
    if len(manifest["index_sources"]) != 4:
        raise ValueError("Expected all four pilot index sources.")
    for quarter, original in enumerate(manifest["index_sources"], 1):
        data, metadata = client.get(
            f"edgar/full-index/2014/QTR{quarter}/master.idx",
            f"2014q{quarter}_master.idx", INDEX_MAX,
        )
        if (metadata["sha256"] != original["sha256"] or
                metadata["source_url"] != original["source_url"] or
                not metadata["source_complete"] or original["quarter"] != quarter):
            raise ValueError(f"2014 Q{quarter} index no longer matches pilot.")
        aa, ww, ii, count = parse_index(data, candidate_ids)
        if count != original["index_rows"]:
            raise ValueError(f"2014 Q{quarter} index row count changed.")
        for cik, entries in aa.items():
            annual[cik].extend(entries)
        for cik, entries in ww.items():
            withdrawals[cik].extend(entries)
        for cik, entries in ii.items():
            accessions[cik].update(entries)
        source_metadata.append(dict(metadata, quarter=quarter, index_rows=count))
    return annual, withdrawals, accessions, source_metadata


def base_record(row):
    return {
        "cik": row["cik"],
        "historical_name": row["historical_name"],
        "sector": row["candidate_sector"],
        "sic": row["sic"],
        "pilot_ticker": row["pilot_ticker"],
        "sector_rank": int(row["sector_rank"]),
        "sampling_key": row["sampling_key"],
        "q4_latest_accession": row["latest_accession"],
        "q4_last_filed": row["last_filed"],
        "q4_accession_found_in_index": "",
        "annual_filing_date": "",
        "annual_accession": "",
        "exchange": "",
        "evidence_url": "",
        "source_prefix_sha256": "",
        "cached_bytes": "",
        "source_complete": "",
        "evidence_excerpt": "",
        "subsequent_withdrawal_forms": "",
        "listing_evidence_status": "not_assessed",
        "selection_status": "not_reached_after_sector_quota",
        "sector_selection_number": "",
    }


def assess(row, client, annual, withdrawal, accession):
    out = base_record(row)
    cik = row["cik"]
    out["q4_accession_found_in_index"] = row["latest_accession"] in accession[cik]
    if not out["q4_accession_found_in_index"]:
        out["listing_evidence_status"] = "q4_accession_review_required"
        return out
    options = sorted(set(annual[cik]), reverse=True)
    if not options:
        out["listing_evidence_status"] = "no_2014_10k_review_required"
        return out
    filed, accn, filename, _ = options[0]
    if filed > END:
        raise ValueError("Annual filing is after the selection cutoff.")
    out.update(annual_filing_date=filed.isoformat(), annual_accession=accn)
    notices = sorted(x for x in set(withdrawal[cik]) if filed <= x[0] <= END)
    out["subsequent_withdrawal_forms"] = json.dumps(
        [{"form": x[3], "date": x[0].isoformat(), "accession": x[1]} for x in notices]
    )
    if notices:
        out["listing_evidence_status"] = "withdrawal_notice_review_required"
        return out
    # Transport, HTTP and cache-integrity failures intentionally halt the run.
    # Do not skip a ranked candidate because of a temporary connection problem.
    data, meta = client.get(filename, f"{cik}_{accn}_cover.prefix",
                            PREFIX_BYTES, prefix=True)
    status, exchange, excerpt = cover_evidence(data)
    out.update(evidence_url=meta["source_url"],
               source_prefix_sha256=meta["sha256"],
               cached_bytes=meta["size_bytes"],
               source_complete=meta["source_complete"],
               listing_evidence_status=status, exchange=exchange,
               evidence_excerpt=excerpt)
    return out


def compare_pilot(row, previous):
    for field in ("cik", "sector", "sector_rank", "q4_accession_found_in_index",
                  "annual_filing_date", "annual_accession", "exchange", "evidence_url",
                  "source_prefix_sha256", "evidence_excerpt", "listing_evidence_status"):
        if str(row[field]) != previous[field]:
            raise ValueError(f"Pilot evidence changed for {row['cik']}: {field}")
    if row["listing_evidence_status"] != PILOT_STATUS:
        raise ValueError(f"Pilot no longer passes: {row['cik']}")


def select_cohort(queue, pilot, assess_one, target=TARGET_PER_SECTOR, progress=None):
    selected = []
    audit = []
    counts = Counter()
    for row in queue:
        sector = row["candidate_sector"]
        if counts[sector] >= target:
            if row["cik"] in pilot:
                raise ValueError("Pilot would be excluded by quota.")
            audit.append(base_record(row))
            continue
        out = assess_one(row)
        if row["cik"] in pilot:
            compare_pilot(out, pilot[row["cik"]])
        if out["listing_evidence_status"] == PILOT_STATUS:
            if not out["exchange"] or not out["evidence_excerpt"] or not out["source_prefix_sha256"]:
                raise ValueError("Positive listing evidence lacks required provenance.")
            out["selection_status"] = "selected_evidence_screened"
            counts[sector] += 1
            out["sector_selection_number"] = counts[sector]
            selected.append(out)
        else:
            out["selection_status"] = "withheld_for_review"
        audit.append(out)
        if progress:
            progress(out, counts[sector], target)
    if len(audit) != len(queue) or len({r["cik"] for r in audit}) != len(queue):
        raise ValueError("Candidate audit reconciliation failed.")
    if not set(pilot).issubset(r["cik"] for r in selected):
        raise ValueError("Pilot preservation failed.")
    if any(counts[sector] > target for sector in SECTORS):
        raise ValueError("Sector quota exceeded.")
    if len(selected) != sum(counts.values()):
        raise ValueError("Selected cohort reconciliation failed.")
    return selected, audit, counts


def progress(row, count, target):
    print(f"{row['sector']:14s} | rank {row['sector_rank']:4d} | "
          f"{row['cik']} | {row['exchange'] or '-':15s} | "
          f"{row['selection_status']} | {count}/{target}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot-dir", type=Path, help="Completed listing pilot report directory.")
    args = parser.parse_args()
    pilot_dir, pilot_manifest, queue, pilot = load_validated_pilot(args.pilot_dir)
    print("=" * 70)
    print("FINLENS EVIDENCE-SCREENED COMPANY COHORT")
    print("=" * 70)
    print(f"Historical candidates: {len(queue):,}")
    print(f"Target: {TARGET_PER_SECTOR * len(SECTORS)} issuers")
    print("Sampling: fixed CIK hash order; six pilot companies retained.")
    client = ArchiveCache()
    try:
        annual, withdrawal, accession, sources = load_indexes(
            client, pilot_manifest, {r["cik"] for r in queue})
        print("Cached historical index reconciliation: PASSED")
        selected, audit, counts = select_cohort(
            queue, pilot,
            lambda row: assess(row, client, annual, withdrawal, accession),
            progress=progress,
        )
    finally:
        client.session.close()

    complete = all(counts[sector] == TARGET_PER_SECTOR for sector in SECTORS)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = REPORTS / f"cohort_{stamp}"
    output.mkdir(parents=True, exist_ok=False)
    fields = list(audit[0])
    selected_filename = "selected_company_cohort.csv" if complete else "incomplete_cohort.csv"
    write_csv(output / selected_filename, selected, fields)
    write_csv(output / "candidate_selection_audit.csv", audit, fields)
    summary = []
    for sector in SECTORS:
        group = [r for r in audit if r["sector"] == sector]
        status = Counter(r["selection_status"] for r in group)
        summary.append({"sector": sector, "target": TARGET_PER_SECTOR,
                        "selected": status["selected_evidence_screened"],
                        "pilot_selected": sum(bool(r["pilot_ticker"]) and
                                              r["selection_status"] == "selected_evidence_screened" for r in group),
                        "withheld_review": status["withheld_for_review"],
                        "not_assessed_after_quota": status["not_reached_after_sector_quota"],
                        "candidate_count": len(group)})
    write_csv(output / "sector_selection_summary.csv", summary, list(summary[0]))
    reviewed_status = Counter(r["listing_evidence_status"] for r in audit
                              if r["selection_status"] != "not_reached_after_sector_quota")
    manifest = {
        "methodology": METHODOLOGY, "cutoff": END.isoformat(),
        "sampling_seed": SEED, "candidate_frame_sha256": pilot_manifest["candidate_sha256"],
        "ranked_queue_sha256": pilot_manifest["output_sha256"]["ranked_candidate_queue.csv"],
        "listing_pilot_manifest_sha256": sha((pilot_dir / "manifest.json").read_bytes()),
        "index_sources": sources, "sector_target": TARGET_PER_SECTOR,
        "sector_counts": dict(counts), "candidate_count": len(queue),
        "selected_count": len(selected), "complete": complete,
        "listing_eligibility_definition": (
            "2014 10-K positive common/ordinary equity or ADS exchange evidence, "
            "Q4 filing present in index, no indexed withdrawal notice between annual filing and cutoff."
        ),
        "listing_limitation": (
            "Dated filing evidence only; uninterrupted listing through cutoff not guaranteed. "
            "Automated extraction not individual manual review. Withheld does not imply unlisted."
        ),
        "current_tickers_used_for_selection": False,
        "financial_results_used_for_selection": False,
        "listing_evidence_counts": dict(reviewed_status),
        "output_sha256": {p.name: sha(p.read_bytes()) for p in sorted(output.glob("*.csv"))},
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("\nSECTOR SELECTION SUMMARY")
    for row in summary:
        print(f"{row['sector']:14s} | {row['selected']}/{row['target']} selected | "
              f"{row['pilot_selected']} pilot | {row['withheld_review']} withheld | "
              f"{row['not_assessed_after_quota']} not reached")
    print("\nLISTING EVIDENCE STATUS")
    for key, value in sorted(reviewed_status.items()):
        print(f"{key}: {value}")
    print("\nVALIDATION SUMMARY")
    print(f"Selected companies: {len(selected)}")
    print(f"Unique candidate audit rows: {len(audit):,}")
    print("Pilot preservation: PASSED")
    print("Candidate and index integrity: PASSED")
    print(f"Sector quotas: {'PASSED' if complete else 'INCOMPLETE'}")
    print("Current ticker and financial outcome selection filters: NONE")
    print("Individual manual listing approvals: 0")
    print(f"Network requests: {client.network}")
    print(f"Cache hits: {client.hits}")
    print("Pilot configuration modified: 0")
    print("Database modifications: 0")
    print(f"Reports: {output}")
    if not complete:
        raise SystemExit("Cohort incomplete. Inspect the audit; do not ingest.")
    print("Historical evidence-screened cohort selection: COMPLETED")


if __name__ == "__main__":
    main()
