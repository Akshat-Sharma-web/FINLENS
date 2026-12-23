"""Build a historical SEC filing-based candidate frame, not a verified listing universe.

Run from FINLENS: python -m src.ingestion.inspect_historical_universe
Only reads the local SEC Financial Statement Data Sets ZIP and pilot registry.
Does not modify the pilot, database, raw data, or existing reports.
"""

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from zipfile import ZipFile


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = PROJECT_ROOT / "data" / "raw" / "universe"
OUTPUT_DIR = PROJECT_ROOT / "reports" / "data_quality" / "universe"
PILOT_PATH = PROJECT_ROOT / "config" / "pilot_companies.csv"
START = date(2014, 10, 1)
END = date(2014, 12, 31)
FORMS = {"10-K", "10-Q"}
SECTORS = ("Technology", "Retail", "Manufacturing")
METHODOLOGY = "historical_candidate_frame_v1"
REQUIRED = {"adsh", "cik", "name", "sic", "form", "filed"}
MAX_SUB_BYTES = 128 * 1024 * 1024


def digest_file(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def normalize_cik(value):
    value = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) == 0:
        raise ValueError(f"Invalid CIK: {value!r}")
    return value.zfill(10)


def classify(sic):
    """Operational SIC buckets; technology has priority over manufacturing."""
    if not re.fullmatch(r"[0-9]{1,4}", sic):
        return "Unknown"
    code = int(sic)
    if code == 0:
        return "Unknown"
    if (3570 <= code <= 3579 or 3660 <= code <= 3679
            or 7370 <= code <= 7379):
        return "Technology"
    if 5200 <= code <= 5999:
        return "Retail"
    if 2000 <= code <= 3999:
        return "Manufacturing"
    return "Outside scope"


def load_pilot(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    pilot = {normalize_cik(row["cik"]): row for row in rows}
    if len(pilot) != 6 or len(rows) != 6:
        raise ValueError("Expected the unchanged six-company pilot registry.")
    return pilot


def resolve_archive(explicit=None):
    if explicit:
        path = Path(explicit)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
    else:
        matches = sorted(p for p in RAW_DIR.iterdir()
                         if p.is_file() and p.suffix.lower() == ".zip")
        if len(matches) != 1:
            raise ValueError(
                f"Expected one ZIP in {RAW_DIR}; found {len(matches)}. "
                "Specify --archive if multiple ZIPs are present."
            )
        path = matches[0]
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def load_submissions(path):
    with ZipFile(path) as archive:
        members = [m for m in archive.infolist()
                   if not m.is_dir()
                   and m.filename.replace("\\", "/").rsplit("/", 1)[-1].lower()
                   == "sub.txt"]
        if len(members) != 1:
            raise ValueError(f"Expected one sub.txt member, found {len(members)}.")
        member = members[0]
        if member.file_size > MAX_SUB_BYTES:
            raise ValueError("Unexpectedly large sub.txt; inspection stopped.")
        content = archive.read(member)  # CRC checked; no extraction.
    encoding = "utf-8-sig"
    try:
        decoded = content.decode(encoding)
    except UnicodeDecodeError:
        encoding = "cp1252"
        decoded = content.decode(encoding)
    reader = csv.DictReader(io.StringIO(decoded, newline=""),
                            delimiter="\t", quoting=csv.QUOTE_NONE)
    if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError("Missing or duplicate SUB headers.")
    if not REQUIRED.issubset(reader.fieldnames):
        raise ValueError(f"Missing SUB fields: {sorted(REQUIRED - set(reader.fieldnames))}")
    return reader, {
        "submission_member": member.filename,
        "submission_size_bytes": len(content),
        "submission_sha256": hashlib.sha256(content).hexdigest(),
        "submission_encoding": encoding,
        "submission_columns": reader.fieldnames,
    }


def build_frame(reader, pilot):
    filings = defaultdict(list)
    counts = Counter()
    seen = set()
    for row in reader:
        counts["submission_rows"] += 1
        if None in row or any(row.get(key) is None for key in REQUIRED):
            raise ValueError(f"Malformed SUB row near line {reader.line_num}.")
        form = row["form"].strip().upper()
        if form not in FORMS:
            counts["other_forms"] += 1
            continue
        filed_text = row["filed"].strip()
        if not re.fullmatch(r"[0-9]{8}", filed_text):
            raise ValueError(f"Invalid filing date on line {reader.line_num}.")
        filed = datetime.strptime(filed_text, "%Y%m%d").date()
        if not START <= filed <= END:
            counts["outside_filing_window"] += 1
            continue
        cik = normalize_cik(row["cik"])
        accession = row["adsh"].strip()
        if not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession):
            raise ValueError(f"Invalid accession: {accession!r}")
        if accession in seen:
            raise ValueError(f"Duplicate eligible accession: {accession}")
        seen.add(accession)
        counts["eligible_filings"] += 1
        filings[cik].append({
            "accession": accession, "filed": filed, "form": form,
            "name": row["name"].strip(), "sic": row["sic"].strip(),
            "countryinc": (row.get("countryinc") or "").strip(),
            "countryba": (row.get("countryba") or "").strip(),
        })

    if not filings:
        raise ValueError("No eligible filings in 2014 Q4; check the archive.")
    candidates, audit = [], []
    for cik, records in sorted(filings.items()):
        records.sort(key=lambda r: (r["filed"], r["accession"]))
        latest = records[-1]
        sectors = {classify(r["sic"]) for r in records}
        if len(sectors) == 1 and next(iter(sectors)) in SECTORS:
            status, sector = "candidate", next(iter(sectors))
        elif len(sectors) > 1:
            status, sector = "classification_review_required", ""
        elif sectors == {"Unknown"}:
            status, sector = "unknown_sic", ""
        else:
            status, sector = "outside_sector_scope", ""
        pilot_entry = pilot.get(cik, {})
        entry = {
            "cik": cik,
            "historical_name": latest["name"],
            "sic": latest["sic"],
            "observed_sic_codes": json.dumps(sorted({r["sic"] for r in records})),
            "observed_sector_buckets": json.dumps(sorted(sectors)),
            "candidate_sector": sector,
            "candidate_status": status,
            "eligible_filings": len(records),
            "first_filed": records[0]["filed"].isoformat(),
            "last_filed": latest["filed"].isoformat(),
            "latest_accession": latest["accession"],
            "latest_form": latest["form"],
            "countryinc": latest["countryinc"],
            "countryba": latest["countryba"],
            "historical_listing_status": "unverified",
            "historical_ticker": "",
            "pilot_ticker": pilot_entry.get("ticker", ""),
            "pilot_sector": pilot_entry.get("sector", ""),
            "is_pilot": bool(pilot_entry),
        }
        counts[status] += 1
        audit.append(entry)
        if status == "candidate":
            candidates.append(entry)

    counts["unique_issuers"] = len(audit)
    if sum(counts[k] for k in ("candidate", "classification_review_required",
                               "unknown_sic", "outside_sector_scope")) != len(audit):
        raise ValueError("Issuer reconciliation failed.")
    if (counts["other_forms"] + counts["outside_filing_window"]
            + counts["eligible_filings"] != counts["submission_rows"]):
        raise ValueError("Filing reconciliation failed.")
    if sum(r["eligible_filings"] for r in audit) != counts["eligible_filings"]:
        raise ValueError("Grouped filing reconciliation failed.")
    return candidates, audit, counts


def write_csv(path, rows, fields):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", help="Optional path to the 2014 Q4 SEC ZIP.")
    args = parser.parse_args()
    archive = resolve_archive(args.archive)
    archive_hash = digest_file(archive)
    pilot_hash = digest_file(PILOT_PATH)
    pilot = load_pilot(PILOT_PATH)

    print("=" * 70)
    print("FINLENS HISTORICAL COMPANY UNIVERSE INSPECTION")
    print("=" * 70)
    print(f"Archive: {archive.name}")
    print(f"Historical filing window: {START} to {END}")

    reader, metadata = load_submissions(archive)
    candidates, audit, counts = build_frame(reader, pilot)
    if digest_file(archive) != archive_hash or digest_file(PILOT_PATH) != pilot_hash:
        raise ValueError("Source changed during inspection.")
    sector_counts = Counter(row["candidate_sector"] for row in candidates)
    audit_by_cik = {row["cik"]: row for row in audit}
    pilot_audit = []
    for cik, row in sorted(pilot.items(), key=lambda item: item[1]["ticker"]):
        found = audit_by_cik.get(cik, {})
        pilot_audit.append({
            "ticker": row["ticker"], "cik": cik, "pilot_sector": row["sector"],
            "historical_sector": found.get("candidate_sector", ""),
            "candidate_status": found.get("candidate_status", "not_in_filing_frame"),
            "sector_match": found.get("candidate_sector") == row["sector"],
            "historical_listing_status": "unverified",
        })

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = OUTPUT_DIR / f"2014q4_{archive_hash[:12]}_{stamp}"
    output.mkdir(parents=True, exist_ok=False)
    fields = list(audit[0])
    write_csv(output / "candidate_universe_2014q4.csv", candidates, fields)
    write_csv(output / "issuer_classification_audit.csv", audit, fields)
    write_csv(output / "pilot_universe_reconciliation.csv", pilot_audit, list(pilot_audit[0]))
    summary = [{"sector": sector, "candidate_issuers": sector_counts[sector],
                "historical_listings_verified": 0} for sector in SECTORS]
    write_csv(output / "universe_sector_summary.csv", summary, list(summary[0]))
    manifest = {
        "methodology": METHODOLOGY,
        "filing_window_start": START.isoformat(),
        "filing_window_end": END.isoformat(),
        "eligible_forms": sorted(FORMS),
        "classification_rules": {
            "Technology": ["3570-3579", "3660-3679", "7370-7379"],
            "Retail": ["5200-5999"],
            "Manufacturing": ["2000-3999 excluding Technology"],
            "uncertain_sector": "withheld for review",
        },
        "archive_name": archive.name,
        "archive_sha256": archive_hash,
        "pilot_registry_sha256": pilot_hash,
        **metadata,
        "counts": dict(counts),
        "sector_counts": dict(sector_counts),
        "historical_listing_verification": "not performed",
        "final_cohort_selected": False,
        "output_sha256": {path.name: digest_file(path)
                          for path in sorted(output.glob("*.csv"))},
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    print("\nFILING AND ISSUER COUNTS")
    for key in ("submission_rows", "other_forms", "outside_filing_window",
                "eligible_filings", "unique_issuers", "candidate",
                "classification_review_required", "unknown_sic", "outside_sector_scope"):
        print(f"{key}: {counts[key]:,}")
    print("\nSECTOR CANDIDATE COUNTS")
    for sector in SECTORS:
        print(f"{sector}: {sector_counts[sector]:,}")
    print("\nPILOT RECONCILIATION")
    for row in pilot_audit:
        print(f"{row['ticker']} | {row['candidate_status']} | "
              f"{row['historical_sector'] or 'unresolved'} | "
              f"sector_match={row['sector_match']}")
    print("\nVALIDATION SUMMARY")
    print("Filing and issuer reconciliation: PASSED")
    print("Source checksums: RECORDED")
    print("Historical exchange listings: NOT YET VERIFIED")
    print("Final company cohort selected: NO")
    print("Pilot configuration modified: 0")
    print("Network requests: 0")
    print("Database modifications: 0")
    print(f"\nReports: {output}")
    print("Historical universe inspection: COMPLETED")


if __name__ == "__main__":
    main()
