"""Extract and validate raw SEC XBRL financial observations."""

import argparse
import csv
import hashlib
import json

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
import re


PROJECT_ROOT = Path(__file__).resolve().parents[2]

RAW_DIR = PROJECT_ROOT / "data" / "raw" / "companyfacts"

MANIFEST_PATH = RAW_DIR / "download_manifest.csv"

REGISTRY_PATH = (
    PROJECT_ROOT / "config" / "pilot_companies.csv"
)


def calculate_sha256(content: bytes) -> str:
    """Calculate a SHA-256 checksum."""

    return hashlib.sha256(content).hexdigest()


def canonical_json(value) -> str:
    """Serialize JSON deterministically without losing decimals."""

    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Non-finite decimal value.")
        return str(value)

    if isinstance(value, dict):
        return "{" + ",".join(
            json.dumps(key, ensure_ascii=False)
            + ":"
            + canonical_json(value[key])
            for key in sorted(value)
        ) + "}"

    if isinstance(value, list):
        return "[" + ",".join(
            canonical_json(item) for item in value
        ) + "]"

    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":")
    )


def read_csv(path: Path) -> list[dict]:
    """Read CSV records without altering CIK identifiers."""

    with path.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:

        return list(csv.DictReader(file))


def load_manifest(expanded_run=None) -> list[dict]:
    """Validate the download manifest against the registry."""

    if expanded_run is not None:
        return load_expanded_snapshot(expanded_run).manifest

    manifest = read_csv(MANIFEST_PATH)
    registry = read_csv(REGISTRY_PATH)

    expected = {
        row["cik"]: row["ticker"]
        for row in registry
    }

    actual = {
        row["cik"]: row["ticker"]
        for row in manifest
    }

    if len(expected) != len(registry):
        raise ValueError("Duplicate CIK in company registry.")

    if len(actual) != len(manifest):
        raise ValueError("Duplicate CIK in download manifest.")

    if expected != actual:
        raise ValueError(
            "Manifest does not match company registry."
        )

    for row in manifest:

        if row["status"] != "SUCCESS":
            raise ValueError(
                f"Unsuccessful download: {row['ticker']}"
            )

        if int(row["raw_observations"]) <= 0:
            raise ValueError(
                f"Invalid observation count: {row['ticker']}"
            )

    return manifest


def parse_date(value, required=False):
    """Convert SEC date strings into Python date objects."""

    if value is None:

        if required:
            raise ValueError("Required date is missing.")

        return None

    return date.fromisoformat(value)


def _flatten_observation(observation, cik, ticker, xbrl_tag, unit, source_file_hash):
    """Preserve the original record schema and Decimal/canonical hash rules."""
    if not isinstance(observation, dict):
        raise ValueError(f"{ticker} | {xbrl_tag} | Observation is not an object.")
    required_fields = (
        "val", "end", "accn", "form", "filed"
    )

    missing = [
        field
        for field in required_fields
        if observation.get(field) is None
    ]

    if missing:
        raise ValueError(
            f"{ticker} | {xbrl_tag} | "
            f"Missing fields: {missing}"
        )

    value = observation["val"]

    if isinstance(value, bool) or not isinstance(
        value, (int, Decimal)
    ):
        raise ValueError(
            f"Invalid numeric value: {ticker} "
            f"| {xbrl_tag}"
        )

    reported_value = Decimal(value)

    if not reported_value.is_finite():
        raise ValueError(
            f"Non-finite value: {ticker} "
            f"| {xbrl_tag}"
        )

    source_record = canonical_json(observation)

    source_record_hash = calculate_sha256(
        source_record.encode("utf-8")
    )

    return {
        "ticker": ticker,
        "cik": cik,
        "taxonomy": "us-gaap",
        "xbrl_tag": xbrl_tag,
        "unit": unit,
        "reported_value": reported_value,
        "period_start": parse_date(
            observation.get("start")
        ),
        "period_end": parse_date(
            observation["end"],
            required=True
        ),
        "accession_number": observation["accn"],
        "form_type": observation["form"],
        "filing_date": parse_date(
            observation["filed"],
            required=True
        ),
        "reported_fiscal_year": observation.get(
            "fy"
        ),
        "reported_fiscal_period": observation.get(
            "fp"
        ),
        "frame": observation.get("frame"),
        "source_record": source_record,
        "source_record_hash": source_record_hash,
        "source_file_hash": source_file_hash
    }


def flatten_company(manifest_row: dict, *, raw_dir=None, reject_writer=None) -> list[dict]:
    """Extract US-GAAP observations, strict by default.

    An explicit raw_dir selects another validated source directory.
    reject_writer is only for diagnostic audit runs: invalid observations
    are documented rather than discarded silently. No pilot caller uses it.
    """
    cik = manifest_row["cik"]
    ticker = manifest_row["ticker"]
    path = (Path(raw_dir) if raw_dir is not None else RAW_DIR) / f"CIK{cik}.json"
    content = path.read_bytes()
    source_file_hash = calculate_sha256(content)
    if source_file_hash != manifest_row["sha256"].lower():
        raise ValueError(f"Source checksum mismatch: {ticker}")
    if raw_dir is not None and len(content) != int(manifest_row["size_bytes"]):
        raise ValueError(f"Source byte-size mismatch: {ticker}")
    payload = json.loads(content, parse_float=Decimal)
    if str(payload["cik"]).zfill(10) != cik:
        raise ValueError(f"Source CIK mismatch: {ticker}")
    concepts = payload["facts"]["us-gaap"]
    if raw_dir is not None and len(concepts) != int(manifest_row["financial_concepts"]):
        raise ValueError(f"Source concept count mismatch: {ticker}")

    records = []
    rejected = 0
    raw_count = 0
    for xbrl_tag, details in concepts.items():
        for unit, observations in details["units"].items():
            if not isinstance(observations, list):
                raise ValueError(f"Invalid observation collection: {cik}/{xbrl_tag}/{unit}")
            for index, observation in enumerate(observations):
                raw_count += 1
                try:
                    record = _flatten_observation(
                        observation, cik, ticker, xbrl_tag, unit, source_file_hash
                    )
                    # In expanded mode, require filing/form identity fields
                    # to be nonblank strings before downstream grouping.
                    if raw_dir is not None and (
                        not isinstance(record["accession_number"], str)
                        or not record["accession_number"].strip()
                        or not isinstance(record["form_type"], str)
                        or not record["form_type"].strip()
                    ):
                        raise ValueError("Invalid filing/accession identity.")
                    records.append(record)
                except (TypeError, ValueError, AttributeError) as error:
                    if reject_writer is None:
                        raise
                    rejected += 1
                    try:
                        serialized = canonical_json(observation)
                        record_hash = calculate_sha256(serialized.encode("utf-8"))
                    except (TypeError, ValueError):
                        serialized, record_hash = "", ""
                    reject_writer({
                        "ticker": ticker, "cik": cik, "taxonomy": "us-gaap",
                        "xbrl_tag": xbrl_tag, "unit": unit,
                        "observation_array_index": index,
                        "source_file_hash": source_file_hash,
                        "source_record_hash": record_hash,
                        "issue": "PARSE_REJECTED", "detail": str(error),
                        "source_record": serialized,
                    })
    expected_count = int(manifest_row["raw_observations"])
    if raw_count != expected_count or len(records) + rejected != expected_count:
        if reject_writer is None:
            raise ValueError(
                f"{ticker}: expected {expected_count} records, "
                f"extracted {len(records)}."
            )
        raise ValueError(
            f"{ticker}: expected {expected_count} records, "
            f"extracted {len(records)}; rejected {rejected}."
        )
    return records


def flatten_dataset(expanded_run=None):
    """Yield validated company batches. Never select expansion implicitly."""
    if expanded_run is None:
        for company in load_manifest():
            yield company, flatten_company(company)
        return
    snapshot = load_expanded_snapshot(expanded_run)
    for company in snapshot.manifest:
        if company["status"] != "SUCCESS":
            raise ValueError(f"Unresolved Company Facts availability: {company['cik']}")
        yield company, flatten_company(company, raw_dir=snapshot.raw_dir)


def main():
    """Run extraction and preliminary integrity checks."""

    print("=" * 65)
    print("FINLENS - XBRL FINANCIAL DATA EXTRACTION")
    print("=" * 65)

    total_records = 0
    total_companies = 0

    exact_duplicates = 0
    missing_period_start = 0
    invalid_periods = 0
    early_filings = 0

    for company, records in flatten_dataset():

        total_companies += 1
        total_records += len(records)

        seen = set()

        for record in records:

            key = (
                record["cik"],
                record["taxonomy"],
                record["xbrl_tag"],
                record["unit"],
                record["source_record_hash"],
                record["source_file_hash"]
            )

            if key in seen:
                exact_duplicates += 1

            seen.add(key)

            start = record["period_start"]
            end = record["period_end"]
            filed = record["filing_date"]

            if start is None:
                missing_period_start += 1

            elif start > end:
                invalid_periods += 1

            if filed < end:
                early_filings += 1

        print(
            f"{company['ticker']:5} | "
            f"{len(records):>7,} observations | PASSED"
        )

    print("\nEXTRACTION SUMMARY")
    print("-" * 65)

    print(f"Companies processed: {total_companies}")
    print(f"Total observations: {total_records:,}")
    print(f"Exact duplicate excess rows: {exact_duplicates:,}")
    print(f"Missing period starts: {missing_period_start:,}")
    print(f"Invalid period dates: {invalid_periods:,}")
    print(f"Filed before period end: {early_filings:,}")

    print("\nRaw files modified: 0")
    print("SEC API requests made: 0")
    print("Database records inserted: 0")

    print("\nXBRL extraction: COMPLETED")


# ---------------- Explicit expanded snapshot (does not alter pilot defaults) ----------------

EXPANDED_ROOT = PROJECT_ROOT / "data" / "raw" / "companyfacts_expanded"
AUDIT_ROOT = PROJECT_ROOT / "reports" / "data_quality" / "expanded_raw_facts"
SECTORS = ("Technology", "Retail", "Manufacturing")
START = date(2015, 1, 1)
END = date(2025, 12, 31)
LEFT_BOUNDARY = date(2014, 10, 1)
RIGHT_BOUNDARY = date(2026, 3, 31)
PERIODIC_FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A"}
HEX_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class ExpandedSnapshot:
    run_dir: Path
    raw_dir: Path
    manifest: list
    registry: list
    metadata: dict
    pilot_manifest: dict


def file_sha(path):
    return calculate_sha256(path.read_bytes())


def require_hash(path, expected, description):
    if not isinstance(expected, str) or not HEX_SHA256.fullmatch(expected.lower()):
        raise ValueError(f"Invalid expected checksum: {description}")
    if file_sha(path) != expected.lower():
        raise ValueError(f"Checksum mismatch: {description}")


def load_expanded_snapshot(expanded_run):
    """Validate the completed explicit expansion run and its input manifests.

    This is intentionally separate from load_manifest()'s pilot default.
    Source JSON hashes are rechecked during extraction, company by company.
    """
    run_dir = Path(expanded_run)
    if not run_dir.is_absolute():
        run_dir = PROJECT_ROOT / run_dir
    run_dir = run_dir.resolve()
    root = EXPANDED_ROOT.resolve()
    if not run_dir.is_relative_to(root) or run_dir.parent.name != "runs":
        raise ValueError("Specify an expanded snapshot run directory under companyfacts_expanded/.../runs/.")
    raw_dir = run_dir.parent.parent
    if raw_dir.parent != root:
        raise ValueError("Unexpected expanded snapshot directory layout.")

    snapshot_path = run_dir / "snapshot_manifest.json"
    meta = json.loads(snapshot_path.read_text(encoding="utf-8"))
    if meta["complete_request_processing"] is not True:
        raise ValueError("Expanded download run is incomplete.")
    if raw_dir.name != meta["cohort_sha256"][:16]:
        raise ValueError("Expanded raw directory/cohort checksum mismatch.")
    registry_path = raw_dir / "company_registry.csv"
    manifest_path = run_dir / "download_manifest.csv"
    require_hash(registry_path, meta["registry_sha256"], "expanded registry")
    require_hash(manifest_path, meta["output_sha256"]["download_manifest.csv"], "expanded manifest")

    # Cohort membership is independent of today's tickers and financial results.
    cohort_dir = Path(meta["cohort_dir"])
    if not cohort_dir.is_absolute():
        cohort_dir = PROJECT_ROOT / cohort_dir
    cohort_path = cohort_dir / "selected_company_cohort.csv"
    require_hash(cohort_path, meta["cohort_sha256"], "selected historical cohort")
    cohort = read_csv(cohort_path)
    registry = read_csv(registry_path)
    manifest = read_csv(manifest_path)

    def unique_by_cik(rows, description):
        result = {row["cik"]: row for row in rows}
        if len(result) != len(rows) or any(not re.fullmatch(r"[0-9]{10}", key)
                                           for key in result):
            raise ValueError(f"Duplicate or invalid CIK: {description}")
        return result

    expected = unique_by_cik(cohort, "cohort")
    reg = unique_by_cik(registry, "registry")
    actual = unique_by_cik(manifest, "download manifest")
    if (len(expected) != 120 or meta["company_count"] != 120
            or set(reg) != set(expected) or set(actual) != set(expected)):
        raise ValueError("Expanded 120-issuer identity/cardinality reconciliation failed.")
    if Counter(row["sector"] for row in cohort) != dict.fromkeys(SECTORS, 40):
        raise ValueError("Expanded historical sector quota mismatch.")
    if len({row["ticker"] for row in registry}) != len(registry):
        raise ValueError("Duplicate expanded company display labels.")
    if any(row["selection_status"] != "selected_evidence_screened" for row in cohort):
        raise ValueError("Unexpected historical cohort selection status.")

    require_hash(REGISTRY_PATH, meta["pilot_registry_sha256"], "original pilot registry")
    require_hash(MANIFEST_PATH, meta["pilot_download_manifest_sha256"], "original pilot manifest")
    pilot = unique_by_cik(read_csv(MANIFEST_PATH), "pilot manifest")
    original_registry = unique_by_cik(read_csv(REGISTRY_PATH), "pilot registry")
    pilot_ciks = {r["cik"] for r in cohort if r["pilot_ticker"]}
    if len(pilot_ciks) != 6 or set(pilot) != pilot_ciks or set(original_registry) != pilot_ciks:
        raise ValueError("Pilot identity differs from historical cohort.")

    unavailable = []
    for cik, row in actual.items():
        if (row["ticker"] != reg[cik]["ticker"]
                or row["sector"] != reg[cik]["sector"]
                or row["sector"] != expected[cik]["sector"]
                or reg[cik]["pilot_ticker"] != expected[cik]["pilot_ticker"]):
            raise ValueError(f"Ticker/sector identity mismatch: {cik}")
        if row["status"] not in ("SUCCESS", "UNAVAILABLE"):
            raise ValueError(f"Unexpected expanded download status: {cik}")
        payload_path = raw_dir / f"CIK{cik}.json"
        sidecar = json.loads(payload_path.with_name(payload_path.name + ".metadata.json").read_text(encoding="utf-8"))
        if (sidecar["sha256"] != row["sha256"]
                or int(sidecar["size_bytes"]) != int(row["size_bytes"])
                or sidecar["source_url"] != row["source_url"]
                or int(sidecar["http_status"]) != int(row["http_status"])):
            raise ValueError(f"Source sidecar mismatch: {cik}")
        if row["http_status"] == "200":
            # Restrict expanded data reads to its own immutable raw directory.
            relative_path = Path(row["file_path"])
            if relative_path.is_absolute() or (PROJECT_ROOT / relative_path).resolve() != payload_path.resolve():
                raise ValueError(f"Source path escaped expanded snapshot: {cik}")
            if payload_path.stat().st_size != int(row["size_bytes"]):
                raise ValueError(f"Source payload size mismatch: {cik}")
        elif row["http_status"] == "404" and row["status"] == "UNAVAILABLE":
            if payload_path.exists() or row["sha256"] or row["file_path"] or int(row["size_bytes"]):
                raise ValueError(f"Invalid unavailable source metadata: {cik}")
        else:
            raise ValueError(f"Unexpected source HTTP status: {cik}")
        if row["status"] == "SUCCESS":
            if row["http_status"] != "200" or int(row["raw_observations"]) <= 0:
                raise ValueError(f"Invalid successful source count: {cik}")
        else:
            unavailable.append(cik)
            if int(row["raw_observations"]) != 0:
                raise ValueError(f"Unavailable source has nonzero observation count: {cik}")
        if cik in pilot:
            old = pilot[cik]
            if (row["ticker"] != old["ticker"] or row["ticker"] != original_registry[cik]["ticker"]
                    or row["sha256"] != old["sha256"]
                    or row["raw_observations"] != old["raw_observations"]
                    or row["status"] != "SUCCESS" or sidecar["source_type"] != "PILOT_SNAPSHOT"):
                raise ValueError(f"Expanded pilot source differs from validated baseline: {cik}")
        elif sidecar["source_type"] != "SEC_DOWNLOAD":
            raise ValueError(f"Unexpected expanded source type: {cik}")

    if sum(int(r["raw_observations"]) for r in manifest) != meta["raw_observations"]:
        raise ValueError("Expanded manifest observation total does not reconcile.")
    if dict(Counter(r["status"] for r in manifest)) != meta["status_counts"]:
        raise ValueError("Expanded status counts do not reconcile.")
    if sorted(unavailable) != sorted(meta["unavailable_ciks"]):
        raise ValueError("Expanded unavailable CIK list does not reconcile.")
    return ExpandedSnapshot(run_dir, raw_dir, manifest, registry, meta, pilot)


ISSUE_FIELDS = [
    "ticker", "cik", "taxonomy", "xbrl_tag", "unit",
    "observation_array_index", "source_file_hash", "source_record_hash",
    "issue", "detail", "source_record",
]


def write_report(path, rows, fields=None):
    if fields is None:
        fields = list(rows[0])
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def calendar_bucket(end):
    if START <= end <= END:
        return "calendar_2015_2025"
    if LEFT_BOUNDARY <= end < START:
        return "2014_q4_boundary"
    if END < end <= RIGHT_BOUNDARY:
        return "2026_q1_boundary"
    return "outside_calendar_window"


def issue_from_record(record, issue, detail):
    return {
        "ticker": record["ticker"], "cik": record["cik"],
        "taxonomy": record["taxonomy"], "xbrl_tag": record["xbrl_tag"],
        "unit": record["unit"], "observation_array_index": "",
        "source_file_hash": record["source_file_hash"],
        "source_record_hash": record["source_record_hash"],
        "issue": issue, "detail": detail, "source_record": record["source_record"],
    }


def audit_expanded(expanded_run):
    """Read-only source/record audit. Writes reports, never raw or DB data."""
    snapshot = load_expanded_snapshot(expanded_run)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = AUDIT_ROOT / snapshot.raw_dir.name / stamp
    output.mkdir(parents=True, exist_ok=False)
    print("=" * 70)
    print("FINLENS EXPANDED RAW OBSERVATION AUDIT")
    print("=" * 70)
    print(f"Snapshot: {snapshot.raw_dir.name}")
    print(f"Expected issuers: {len(snapshot.manifest)}")
    print(f"Expected raw records: {snapshot.metadata['raw_observations']:,}")
    print("Manifest, registry, cohort and pilot-source identity: PASSED")

    companies = []
    forms, units, years, scopes = Counter(), Counter(), Counter(), Counter()
    accession_ids = set()
    pilot_matches = 0
    # Write exceptions incrementally instead of retaining them globally.
    with (output / "record_exceptions.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ISSUE_FIELDS)
        writer.writeheader()
        for index, company in enumerate(snapshot.manifest, 1):
            cik, ticker, sector = company["cik"], company["ticker"], company["sector"]
            expected = int(company["raw_observations"])
            counts = Counter()

            def reject(record):
                counts["parse_rejected"] += 1
                writer.writerow(record)

            if company["status"] != "SUCCESS":
                records = []
                # A valid HTTP-200 payload may lack US-GAAP observations.
                if company["http_status"] == "200":
                    p = snapshot.raw_dir / f"CIK{cik}.json"
                    require_hash(p, company["sha256"], f"unavailable issuer payload {cik}")
                    payload = json.loads(p.read_bytes(), parse_float=Decimal)
                    if str(payload["cik"]).zfill(10) != cik:
                        raise ValueError(f"Unavailable payload CIK mismatch: {cik}")
                    n = sum(len(o) for c in payload["facts"].get("us-gaap", {}).values()
                            for o in c["units"].values())
                    if n:
                        raise ValueError(f"Unavailability count mismatch: {cik}")
            else:
                records = flatten_company(company, raw_dir=snapshot.raw_dir, reject_writer=reject)

            # Ensure not only the byte-level pilot hashes but the flattened
            # records themselves (Decimal values and lineage) are identical.
            if cik in snapshot.pilot_manifest:
                legacy = flatten_company(snapshot.pilot_manifest[cik])
                if counts["parse_rejected"] or records != legacy:
                    raise ValueError(f"Pilot flattened records changed: {ticker}")
                pilot_matches += 1
                del legacy

            if len(records) + counts["parse_rejected"] != expected:
                raise ValueError(f"Record reconciliation failed: {cik}")
            seen = set()
            tags = set()
            quarter_ends = set()
            dates = []
            filing_pairs = set()
            for record in records:
                start, end, filed = record["period_start"], record["period_end"], record["filing_date"]
                identity = (record["taxonomy"], record["xbrl_tag"], record["unit"],
                            record["source_record_hash"], record["source_file_hash"])
                duplicate = identity in seen
                if duplicate:
                    counts["exact_duplicate_excess"] += 1
                seen.add(identity)
                tags.add(record["xbrl_tag"])
                filing_pairs.add(record["accession_number"])
                if start is None:
                    counts["missing_period_start"] += 1
                invalid_period = start is not None and start > end
                early = filed < end
                if invalid_period:
                    counts["invalid_period_order"] += 1
                    writer.writerow(issue_from_record(record, "PERIOD_START_AFTER_END",
                                                     f"{start} > {end}"))
                if early:
                    counts["filed_before_period_end"] += 1
                    writer.writerow(issue_from_record(record, "FILED_BEFORE_PERIOD_END",
                                                     f"{filed} < {end}"))
                if invalid_period or early:
                    counts["date_order_flagged_records"] += 1

                group = calendar_bucket(end)
                counts[group] += 1
                forms[record["form_type"]] += 1
                units[record["unit"]] += 1
                years[(sector, end.year)] += 1
                scopes[(sector, group)] += 1
                dates.append(end)
                if record["form_type"] in PERIODIC_FORMS:
                    counts["periodic_10k_10q_records"] += 1
                    if group == "calendar_2015_2025":
                        counts["calendar_window_periodic_records"] += 1
                        if not invalid_period and not early:
                            quarter_ends.add((end.year, (end.month - 1) // 3 + 1))
                # No accounting-period, semantic mapping or final eligibility
                # assertion here: actual fiscal calendars are built next.
            accession_ids.update((cik, accn) for accn in filing_pairs)
            if sum(counts[k] for k in ("calendar_2015_2025", "2014_q4_boundary",
                                       "2026_q1_boundary", "outside_calendar_window")) != len(records):
                raise ValueError(f"Calendar bucket reconciliation failed: {cik}")
            row = {
                "ticker": ticker, "cik": cik, "sector": sector,
                "status": company["status"], "pilot_source": cik in snapshot.pilot_manifest,
                "expected_raw_observations": expected,
                "parsed_observations": len(records), "parse_rejected": counts["parse_rejected"],
                "exact_duplicate_excess": counts["exact_duplicate_excess"],
                "missing_period_start": counts["missing_period_start"],
                "invalid_period_order": counts["invalid_period_order"],
                "filed_before_period_end": counts["filed_before_period_end"],
                "date_order_flagged_records": counts["date_order_flagged_records"],
                "distinct_tags": len(tags), "unique_cik_accessions": len(filing_pairs),
                "earliest_period_end": min(dates).isoformat() if dates else "",
                "latest_period_end": max(dates).isoformat() if dates else "",
                "calendar_2015_2025": counts["calendar_2015_2025"],
                "boundary_2014_q4": counts["2014_q4_boundary"],
                "boundary_2026_q1": counts["2026_q1_boundary"],
                "outside_calendar_window": counts["outside_calendar_window"],
                "periodic_10k_10q_records": counts["periodic_10k_10q_records"],
                "calendar_window_periodic_records": counts["calendar_window_periodic_records"],
                "calendar_quarter_buckets_with_periodic_facts": len(quarter_ends),
            }
            companies.append(row)
            print(f"[{index:3d}/120] {ticker:10s} | {sector:13s} | "
                  f"{expected:>7,} raw | {len(records):>7,} parsed | "
                  f"{counts['parse_rejected']} rejected | "
                  f"{counts['exact_duplicate_excess']} duplicate excess", flush=True)

    if len(companies) != len(snapshot.registry) or pilot_matches != 6:
        raise ValueError("Issuer/pilot extraction reconciliation failed.")
    total_expected = sum(r["expected_raw_observations"] for r in companies)
    total_parsed = sum(r["parsed_observations"] for r in companies)
    total_rejected = sum(r["parse_rejected"] for r in companies)
    if total_expected != snapshot.metadata["raw_observations"] or total_expected != total_parsed + total_rejected:
        raise ValueError("Dataset-wide source reconciliation failed.")
    if sum(forms.values()) != total_parsed or sum(units.values()) != total_parsed or sum(years.values()) != total_parsed:
        raise ValueError("Form/unit/year reconciliation failed.")

    write_report(output / "company_raw_audit.csv", companies)
    summary = []
    sum_fields = [
        "expected_raw_observations", "parsed_observations", "parse_rejected",
        "exact_duplicate_excess", "missing_period_start", "invalid_period_order",
        "filed_before_period_end", "date_order_flagged_records", "unique_cik_accessions",
        "calendar_2015_2025", "boundary_2014_q4", "boundary_2026_q1",
        "outside_calendar_window", "periodic_10k_10q_records",
        "calendar_window_periodic_records", "calendar_quarter_buckets_with_periodic_facts",
    ]
    for sector in SECTORS:
        group = [r for r in companies if r["sector"] == sector]
        if len(group) != 40:
            raise ValueError(f"Sector audit count mismatch: {sector}")
        summary.append({"sector": sector, "issuers": len(group),
                        "available_issuers": sum(r["status"] == "SUCCESS" for r in group),
                        **{k: sum(r[k] for r in group) for k in sum_fields}})
    write_report(output / "sector_raw_audit.csv", summary)
    write_report(output / "period_end_year_summary.csv",
                 [{"sector": s, "calendar_year_of_period_end": y, "parsed_observations": n}
                  for (s, y), n in sorted(years.items())],
                 ["sector", "calendar_year_of_period_end", "parsed_observations"])
    write_report(output / "calendar_scope_summary.csv",
                 [{"sector": s, "calendar_bucket": g, "parsed_observations": n}
                  for (s, g), n in sorted(scopes.items())],
                 ["sector", "calendar_bucket", "parsed_observations"])
    write_report(output / "form_summary.csv",
                 [{"form_type": k, "parsed_observations": v} for k, v in sorted(forms.items())],
                 ["form_type", "parsed_observations"])
    write_report(output / "unit_summary.csv",
                 [{"unit": k, "parsed_observations": v} for k, v in sorted(units.items())],
                 ["unit", "parsed_observations"])

    available_count = sum(r["status"] == "SUCCESS" for r in companies)
    passed = total_rejected == 0 and available_count == len(companies)
    totals = {k: sum(r[k] for r in companies) for k in sum_fields}
    manifest = {
        "source_run": str(snapshot.run_dir),
        "source_snapshot_manifest_sha256": file_sha(snapshot.run_dir / "snapshot_manifest.json"),
        "cohort_sha256": snapshot.metadata["cohort_sha256"],
        "issuer_count": len(companies), "available_issuers": available_count,
        "pilot_record_reconciliations": pilot_matches,
        "totals": totals, "unique_cik_accessions": len(accession_ids),
        "record_parse_gate_passed": passed,
        "fiscal_period_coverage_verified": False,
        "raw_and_database_modified": False,
        "output_sha256": {p.name: file_sha(p) for p in sorted(output.glob("*.csv"))},
    }
    (output / "audit_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print("\nSECTOR AUDIT SUMMARY")
    for row in summary:
        print(f"{row['sector']:13s} | {row['issuers']:2d} companies | "
              f"{row['parsed_observations']:>9,} parsed | {row['parse_rejected']} rejected")
    print("\nVALIDATION SUMMARY")
    print(f"Companies reconciled: {len(companies)}/120")
    print(f"Company Facts available: {available_count}/120")
    print(f"Expected raw observations: {total_expected:,}")
    print(f"Parsed raw observations: {total_parsed:,}")
    print(f"Parse-rejected observations: {total_rejected:,}")
    print(f"Exact duplicate excess rows (retained): {totals['exact_duplicate_excess']:,}")
    print(f"Missing period starts (not automatically invalid): {totals['missing_period_start']:,}")
    print(f"Invalid period order: {totals['invalid_period_order']:,}")
    print(f"Filed before period end: {totals['filed_before_period_end']:,}")
    print(f"Unique issuer-accession pairs: {len(accession_ids):,}")
    print(f"Calendar 2015-2025 period ends: {totals['calendar_2015_2025']:,}")
    print(f"2014 Q4 boundary period ends: {totals['boundary_2014_q4']:,}")
    print(f"2026 Q1 boundary period ends: {totals['boundary_2026_q1']:,}")
    print(f"Other calendar period ends: {totals['outside_calendar_window']:,}")
    print(f"Pilot flattened source records identical: {pilot_matches}/6")
    print("Source identity, checksum and count reconciliation: PASSED")
    print("Fiscal-quarter coverage: NOT YET VERIFIED")
    print("Raw files/database records modified: 0")
    print(f"Reports: {output}")
    print("Expanded raw extraction audit: " + ("PASSED" if passed else "REVIEW REQUIRED"))
    return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run", type=Path,
                        help="Explicit completed expanded snapshot run; default preserves pilot audit.")
    args = parser.parse_args()
    if args.expanded_run is None:
        main()
    else:
        raise SystemExit(audit_expanded(args.expanded_run))
