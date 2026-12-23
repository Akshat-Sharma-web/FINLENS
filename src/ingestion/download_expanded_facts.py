"""FINLENS: retrieve the 120-company cohort into an isolated raw snapshot.

Run: python -m src.ingestion.download_expanded_facts
Uses exact cached bytes for the six pilot companies and SEC Company Facts for
the other 114 CIKs. A missing current ticker or unavailable Company Facts
response does NOT remove an issuer. Never writes the pilot config, pilot raw
cache, or PostgreSQL database. No financial-period or outcome filter applied.
"""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import requests
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "reports" / "data_quality" / "universe"
PILOT_RAW = ROOT / "data" / "raw" / "companyfacts"
PILOT_REGISTRY = ROOT / "config" / "pilot_companies.csv"
EXPANSION = ROOT / "data" / "raw" / "companyfacts_expanded"
SEC_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/"
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
SECTORS = ("Technology", "Retail", "Manufacturing")
MAX_BYTES = 128 * 1024 * 1024


def sha(content):
    return hashlib.sha256(content).hexdigest()


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def csv_content(rows, fields):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def immutable_write(path, data):
    """Create only, or reconcile an identical existing artifact."""
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"Existing artifact differs: {path}")
        return
    temp = path.with_name(path.name + ".tmp")
    with temp.open("wb") as file:
        file.write(data)
    # No concurrent execution is supported.
    os.replace(temp, path)


def json_bytes(payload):
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def load_cohort(path):
    if path is None:
        choices = sorted(p for p in REPORTS.glob("cohort_*")
                         if (p / "manifest.json").is_file()
                         and (p / "selected_company_cohort.csv").is_file())
        if not choices:
            raise FileNotFoundError("Run build_company_cohort first.")
        path = choices[-1]
    path = Path(path)
    meta = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    cohort_path = path / "selected_company_cohort.csv"
    digest = sha(cohort_path.read_bytes())
    if digest != meta["output_sha256"][cohort_path.name]:
        raise ValueError("Selected cohort checksum mismatch.")
    rows = read_csv(cohort_path)
    if (not meta["complete"] or meta["cutoff"] != "2014-12-31"
            or len(rows) != 120 or len({r["cik"] for r in rows}) != 120
            or Counter(r["sector"] for r in rows) != dict.fromkeys(SECTORS, 40)
            or any(r["selection_status"] != "selected_evidence_screened"
                   or r["listing_evidence_status"] != "equity_exchange_evidence_found"
                   or not re.fullmatch(r"[0-9]{10}", r["cik"]) for r in rows)):
        raise ValueError("Cohort must contain 120 unique evidence-screened issuers.")
    return path, rows, digest


def load_pilot(cohort):
    manifest_path = PILOT_RAW / "download_manifest.csv"
    registry_sha = sha(PILOT_REGISTRY.read_bytes())
    manifest_sha = sha(manifest_path.read_bytes())
    registry = read_csv(PILOT_REGISTRY)
    rows = read_csv(manifest_path)
    reg = {r["cik"]: r for r in registry}
    pilot = {r["cik"]: r for r in rows}
    expected = {r["cik"]: r["pilot_ticker"] for r in cohort if r["pilot_ticker"]}
    if len(rows) != 6 or len(registry) != 6 or len(pilot) != 6 or len(reg) != 6:
        raise ValueError("Pilot registry/manifest must have six unique issuers.")
    if (expected != {cik: r["ticker"] for cik, r in reg.items()}
            or expected != {cik: r["ticker"] for cik, r in pilot.items()}):
        raise ValueError("Cohort pilot identities differ from validated baseline.")
    for row in cohort:
        if row["cik"] in reg and row["sector"] != reg[row["cik"]]["sector"]:
            raise ValueError("Pilot sector mismatch.")
    for cik, record in pilot.items():
        path = PILOT_RAW / f"CIK{cik}.json"
        data = path.read_bytes()
        if (record["status"] != "SUCCESS"
                or sha(data) != record["sha256"].lower()
                or len(data) != int(record["size_bytes"])):
            raise ValueError(f"Pilot source integrity failed: {cik}")
    return pilot, registry_sha, manifest_sha


class SourceCache:
    def __init__(self, root):
        self.root = root
        config = dotenv_values(ROOT / ".env")
        ua = os.environ.get("SEC_USER_AGENT") or config.get("SEC_USER_AGENT")
        if not ua or "@" not in ua:
            raise ValueError("Valid contact-bearing SEC_USER_AGENT required in .env.")
        rate = min(2.0, float(config.get("SEC_REQUESTS_PER_SECOND") or 2))
        if rate <= 0:
            raise ValueError("SEC request rate must be positive.")
        self.interval = 1.0 / rate
        self.timeout = float(config.get("SEC_REQUEST_TIMEOUT") or 30)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
        self.last = 0.0
        self.fetches = 0
        self.hits = 0

    def paths(self, name):
        path = self.root / name
        return path, path.with_name(name + ".metadata.json")

    def cached(self, name, url):
        path, sidecar = self.paths(name)
        if not path.exists() and not sidecar.exists():
            return None
        if not sidecar.is_file():
            raise ValueError(f"Incomplete expansion cache: {path.name}")
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        if meta["source_url"] != url:
            raise ValueError(f"Source URL mismatch: {path.name}")
        if meta["http_status"] == 404:
            if path.exists() or meta["sha256"] or meta["size_bytes"] != 0:
                raise ValueError(f"Invalid unavailable entry: {name}")
            data = None
        elif meta["http_status"] == 200:
            if not path.is_file():
                raise ValueError(f"Missing cached data: {name}")
            data = path.read_bytes()
            if sha(data) != meta["sha256"] or len(data) != meta["size_bytes"]:
                raise ValueError(f"Cached data integrity failed: {name}")
        else:
            raise ValueError(f"Invalid cached HTTP status: {name}")
        self.hits += 1
        return data, meta

    def save(self, name, meta, data):
        path, sidecar = self.paths(name)
        if data is not None:
            immutable_write(path, data)
        immutable_write(sidecar, json_bytes(meta))

    def get(self, name, url, allow_missing=False, validator=None):
        previous = self.cached(name, url)
        if previous is not None:
            data, meta = previous
            if data is None and not allow_missing:
                raise ValueError(f"Required SEC source missing: {name}")
            if data is not None and validator is not None:
                validator(data)
            return data, meta, "CACHE"
        time.sleep(max(0.0, self.interval - (time.monotonic() - self.last)))
        self.last = time.monotonic()
        self.fetches += 1
        with self.session.get(url, stream=True, timeout=self.timeout,
                              allow_redirects=False) as response:
            status = response.status_code
            if status in (403, 429):
                raise RuntimeError(f"SEC access restricted (HTTP {status}); stop and wait.")
            if status == 404 and allow_missing:
                data = None
            elif status == 200:
                content = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    content.extend(chunk)
                    if len(content) > MAX_BYTES:
                        raise ValueError(f"SEC data exceeds size limit: {name}")
                data = bytes(content)
                if validator is not None:
                    validator(data)
            else:
                raise RuntimeError(f"SEC HTTP {status}: {url}")
        meta = {"source_url": url, "http_status": status, "retrieved_at_utc": utcnow(),
                "sha256": sha(data) if data is not None else "",
                "size_bytes": len(data) if data is not None else 0,
                "source_type": "SEC_DOWNLOAD"}
        self.save(name, meta, data)
        return data, meta, "DOWNLOAD" if data is not None else "HTTP_404"

    def from_pilot(self, cik, record):
        name = f"CIK{cik}.json"
        url = record["source_url"]
        data = (PILOT_RAW / name).read_bytes()
        if sha(data) != record["sha256"].lower():
            raise ValueError(f"Pilot checksum changed: {cik}")
        previous = self.cached(name, url)
        if previous is not None:
            old, meta = previous
            if old != data or meta["source_type"] != "PILOT_SNAPSHOT":
                raise ValueError(f"Expanded pilot copy differs from baseline: {cik}")
            return old, meta, "PILOT_CACHE"
        meta = {"source_url": url, "http_status": 200,
                "retrieved_at_utc": record["retrieved_at_utc"],
                "sha256": sha(data), "size_bytes": len(data), "source_type": "PILOT_SNAPSHOT"}
        self.save(name, meta, data)
        return data, meta, "PILOT_COPY"


def parse_tickers(content):
    payload = json.loads(content)
    if not isinstance(payload, dict) or not payload:
        raise ValueError("Unexpected SEC ticker lookup response.")
    result = defaultdict(set)
    for row in payload.values():
        if not isinstance(row, dict) or not {"cik_str", "ticker"}.issubset(row):
            raise ValueError("Unexpected SEC ticker record.")
        cik = str(row["cik_str"]).zfill(10)
        ticker = str(row["ticker"]).strip().upper()
        if re.fullmatch(r"[0-9]{10}", cik) and re.fullmatch(r"[A-Z0-9.-]{1,10}", ticker):
            result[cik].add(ticker)
    return result


def build_registry(cohort, ticker_map):
    # CIK is identity. Current tickers are labels, not historical-listing
    # evidence. Choose a deterministic unambiguous label, or use the CIK.
    owners = defaultdict(set)
    for cik, symbols in ticker_map.items():
        for symbol in symbols:
            owners[symbol].add(cik)
    used = {row["pilot_ticker"] for row in cohort if row["pilot_ticker"]}
    result = []
    for row in sorted(cohort, key=lambda r: (r["sector"], int(r["sector_rank"]))):
        cik = row["cik"]
        symbols = sorted(ticker_map.get(cik, set()))
        pilot_ticker = row["pilot_ticker"]
        if pilot_ticker:
            label, label_type = pilot_ticker, "pilot_label"
        else:
            available = [s for s in symbols if len(owners[s]) == 1 and s not in used
                         and not s.isdigit()]
            if available:
                label, label_type = available[0], "current_sec_label"
            else:
                label, label_type = cik, "cik_fallback_not_a_ticker"
            if label in used:
                raise ValueError(f"Duplicate company label: {label}")
            used.add(label)
        result.append({"ticker": label, "cik": cik, "company_name": row["historical_name"],
                       "sector": row["sector"], "ticker_label_type": label_type,
                       "current_ticker_candidates": json.dumps(symbols),
                       "historical_exchange_evidence": row["exchange"],
                       "historical_listing_cutoff": "2014-12-31",
                       "pilot_ticker": pilot_ticker})
    if len({r["ticker"] for r in result}) != len(result):
        raise ValueError("Registry display-label collision.")
    return result


def summarize_facts(content, cik):
    # Parse numeric fractions exactly; raw bytes remain unaltered.
    payload = json.loads(content, parse_float=Decimal)
    if not isinstance(payload, dict) or str(payload.get("cik", "")).zfill(10) != cik:
        raise ValueError(f"SEC Company Facts CIK mismatch: {cik}")
    if not isinstance(payload.get("entityName"), str) or not isinstance(payload.get("facts"), dict):
        raise ValueError(f"Malformed Company Facts response: {cik}")
    concepts = payload["facts"].get("us-gaap", {})
    if not isinstance(concepts, dict):
        raise ValueError(f"Invalid US-GAAP concept dictionary: {cik}")
    observations = 0
    for name, details in concepts.items():
        if not isinstance(details, dict) or not isinstance(details.get("units"), dict):
            raise ValueError(f"Malformed US-GAAP concept {cik}/{name}.")
        for records in details["units"].values():
            if not isinstance(records, list):
                raise ValueError(f"Malformed unit observations: {cik}/{name}.")
            observations += len(records)
    return payload["entityName"], len(concepts), observations, ";".join(sorted(payload["facts"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort-dir", type=Path)
    args = parser.parse_args()
    cohort_dir, cohort, cohort_hash = load_cohort(args.cohort_dir)
    pilot, pilot_registry_hash, pilot_manifest_hash = load_pilot(cohort)
    raw_root = EXPANSION / cohort_hash[:16]
    raw_root.mkdir(parents=True, exist_ok=True)
    run = raw_root / "runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run.mkdir(parents=True, exist_ok=False)
    client = SourceCache(raw_root)
    results = []
    registry = []
    finished = False
    print("=" * 70)
    print("FINLENS EXPANDED SEC COMPANY FACTS INGESTION")
    print("=" * 70)
    print("Research cohort: 120 | Pilot source snapshots: 6 | New issuers: 114")
    print(f"Isolated raw snapshot: {raw_root}", flush=True)
    try:
        tickers, ticker_meta, _ = client.get("company_tickers.json", SEC_TICKERS,
                                             validator=parse_tickers)
        registry = build_registry(cohort, parse_tickers(tickers))
        registry_path = raw_root / "company_registry.csv"
        registry_data = csv_content(registry, list(registry[0]))
        immutable_write(registry_path, registry_data)
        for idx, row in enumerate(registry, 1):
            cik, label = row["cik"], row["ticker"]
            filename = f"CIK{cik}.json"
            if cik in pilot:
                content, meta, mode = client.from_pilot(cik, pilot[cik])
            else:
                content, meta, mode = client.get(
                    filename, SEC_FACTS + filename, allow_missing=True,
                    validator=lambda data, cik=cik: summarize_facts(data, cik))
            if content is None:
                entity_name, concepts, observations, taxonomies = "", 0, 0, ""
                status, reason = "UNAVAILABLE", "companyfacts_http_404"
            else:
                entity_name, concepts, observations, taxonomies = summarize_facts(content, cik)
                status = "SUCCESS" if observations else "UNAVAILABLE"
                reason = "" if observations else "no_us_gaap_observations"
            if cik in pilot:
                if status != "SUCCESS" or observations != int(pilot[cik]["raw_observations"]):
                    raise ValueError(f"Pilot raw observation count differs: {cik}")
            results.append({
                "ticker": label, "cik": cik, "company_name": entity_name or row["company_name"],
                "historical_name": row["company_name"], "sector": row["sector"],
                "ticker_label_type": row["ticker_label_type"], "source_url": meta["source_url"],
                "retrieved_at_utc": meta["retrieved_at_utc"], "processed_at_utc": utcnow(),
                "financial_concepts": concepts, "raw_observations": observations,
                "file_size_mb": round(meta["size_bytes"] / 1024**2, 2),
                "size_bytes": meta["size_bytes"], "sha256": meta["sha256"],
                "file_path": (raw_root / filename).relative_to(ROOT).as_posix() if content is not None else "",
                "retrieval_mode": mode, "status": status, "error": reason,
                "http_status": meta["http_status"], "taxonomies": taxonomies,
            })
            print(f"[{idx:3d}/120] {row['sector']:14s} | {label:10s} | "
                  f"{cik} | {observations:>7,} | {mode} | {status}"
                  + (f" ({reason})" if reason else ""), flush=True)
        if len(results) != 120 or {r["cik"] for r in results} != {r["cik"] for r in cohort}:
            raise ValueError("Download reconciliation failed.")
        _, registry_hash_after, manifest_hash_after = load_pilot(cohort)
        if registry_hash_after != pilot_registry_hash or manifest_hash_after != pilot_manifest_hash:
            raise ValueError("Pilot registry or manifest changed during ingestion.")
        finished = True
    finally:
        client.session.close()
        if results:
            name = "download_manifest.csv" if finished else "partial_download_manifest.csv"
            immutable_write(run / name, csv_content(results, list(results[0])))
        if not finished:
            print(f"\nIngestion stopped after {len(results)} completed issuers. Cache preserved.")
            print(f"Partial run directory: {run}")

    summary = []
    for sector in SECTORS:
        group = [r for r in results if r["sector"] == sector]
        summary.append({"sector": sector, "cohort_issuers": len(group),
                        "successful_issuers": sum(r["status"] == "SUCCESS" for r in group),
                        "unavailable_issuers": sum(r["status"] != "SUCCESS" for r in group),
                        "raw_observations": sum(r["raw_observations"] for r in group)})
    immutable_write(run / "sector_ingestion_summary.csv", csv_content(summary, list(summary[0])))
    status_counts = Counter(r["status"] for r in results)
    label_counts = Counter(r["ticker_label_type"] for r in registry)
    unavailable = [r for r in results if r["status"] != "SUCCESS"]
    immutable_write(run / "unavailable_companyfacts.csv", csv_content(unavailable, list(results[0])))
    manifest = {"cohort_dir": str(cohort_dir), "cohort_sha256": cohort_hash,
                "registry_sha256": sha(registry_data), "ticker_lookup_sha256": ticker_meta["sha256"],
                "ticker_lookup_retrieved_at": ticker_meta["retrieved_at_utc"],
                "pilot_registry_sha256": pilot_registry_hash,
                "pilot_download_manifest_sha256": pilot_manifest_hash,
                "company_count": len(results), "status_counts": dict(status_counts),
                "label_counts": dict(label_counts), "raw_observations": sum(r["raw_observations"] for r in results),
                "unavailable_ciks": [r["cik"] for r in unavailable],
                "complete_request_processing": True, "all_companyfacts_available": not unavailable,
                "current_ticker_used_as_selection_filter": False,
                "output_sha256": {p.name: sha(p.read_bytes()) for p in sorted(run.glob("*.csv"))}}
    immutable_write(run / "snapshot_manifest.json", json_bytes(manifest))
    print("\nSECTOR INGESTION SUMMARY")
    for row in summary:
        print(f"{row['sector']} | {row['successful_issuers']}/{row['cohort_issuers']} "
              f"available | {row['unavailable_issuers']} unavailable | {row['raw_observations']:,} raw observations")
    print("\nVALIDATION SUMMARY")
    print("Cohort identity and cardinality: PASSED")
    print("Pilot source checksums and observation counts: PASSED")
    print("Original pilot datasets and configuration: UNCHANGED")
    print(f"Successful Company Facts: {status_counts['SUCCESS']}/120")
    print(f"Unavailable Company Facts: {status_counts['UNAVAILABLE']}/120")
    print(f"CIK fallback labels: {label_counts['cik_fallback_not_a_ticker']}")
    print(f"Total raw observations: {manifest['raw_observations']:,}")
    print(f"Total source payload size: {sum(r['size_bytes'] for r in results)/1024**2:,.2f} MiB")
    print(f"Network requests: {client.fetches}")
    print(f"Cache hits: {client.hits}")
    print("Companies removed: 0")
    print("Database records inserted: 0")
    print(f"Registry: {registry_path}")
    print(f"Manifest: {run / 'download_manifest.csv'}")
    print(f"Snapshot manifest: {run / 'snapshot_manifest.json'}")
    print("Expanded Company Facts ingestion: COMPLETED"
          + (" WITH AVAILABILITY EXCEPTIONS" if unavailable else ""))


if __name__ == "__main__":
    main()
