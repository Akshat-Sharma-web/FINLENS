"""Pilot historical exchange-listing evidence collection for FINLENS.

Run: python -m src.ingestion.verify_historical_listings
Reads the completed 2014Q4 universe report. Downloads only the four 2014
EDGAR master indexes and bounded prefixes of the six pilot annual filings.
No company approvals, database changes, or pilot configuration changes.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

import requests
from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "reports" / "data_quality" / "universe"
CACHE = ROOT / "data" / "raw" / "universe" / "listing_evidence"
BASE = "https://www.sec.gov/Archives/"
END = date(2014, 12, 31)
START = date(2014, 1, 1)
SEED = "FINLENS-2014Q4-cohort-v1"
SECTORS = ("Technology", "Retail", "Manufacturing")
PREFIX_BYTES = 512 * 1024
INDEX_MAX = 64 * 1024 * 1024
INDEX_HEADER = "CIK|Company Name|Form Type|Date Filed|Filename"
FILE_PATH = re.compile(r"edgar/data/[0-9]+/([0-9]{10}-[0-9]{2}-[0-9]{6})\.txt")
REG_START = re.compile(r"securities\s+registered\s+(?:pursuant\s+to|under)\s+section\s+12\s*\(\s*b\s*\)", re.I)
REG_END = re.compile(r"securities\s+registered\s+(?:pursuant\s+to|under)\s+section\s+12\s*\(\s*g\s*\)|indicate\s+by\s+check\s+mark", re.I)
EQUITY = re.compile(r"\b(?:common\s+(?:stock|shares)|ordinary\s+(?:stock|shares)|american\s+deposit[ao]ry\s+(?:shares|receipts)|capital\s+stock)\b", re.I)
MIXED = re.compile(r"\b(?:notes?|debentures?|bonds?|preferred|warrants?|units?)\b", re.I)
EXCHANGES = (
    ("NASDAQ", re.compile(r"\bNASDAQ\b", re.I)),
    ("NYSE", re.compile(r"\bNew York Stock Exchange\b|\bNYSE\b", re.I)),
    ("NYSE MKT / AMEX", re.compile(r"\bNYSE\s+(?:MKT|American)\b|\bAmerican Stock Exchange\b|\bAMEX\b", re.I)),
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_atomic(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_csv(path, rows, fields):
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


class ArchiveCache:
    def __init__(self):
        config = dotenv_values(ROOT / ".env")
        user_agent = os.environ.get("SEC_USER_AGENT") or config.get("SEC_USER_AGENT")
        if not user_agent or "@" not in user_agent:
            raise ValueError("Configure a valid contact-bearing SEC_USER_AGENT in .env.")
        rate = min(2.0, float(config.get("SEC_REQUESTS_PER_SECOND") or 2))
        if rate <= 0:
            raise ValueError("SEC_REQUESTS_PER_SECOND must be positive.")
        self.interval = 1 / rate
        self.timeout = float(config.get("SEC_REQUEST_TIMEOUT") or 30)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent,
                                     "Accept-Encoding": "gzip, deflate"})
        self.last = 0.0
        self.network = 0
        self.hits = 0

    def get(self, relative, name, limit, prefix=False):
        url = BASE + relative
        path = CACHE / name
        meta_path = CACHE / (name + ".metadata.json")
        if path.exists() or meta_path.exists():
            if not path.is_file() or not meta_path.is_file():
                raise ValueError(f"Incomplete cache: {name}")
            data = path.read_bytes()
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if (meta["sha256"] != sha(data) or meta["size_bytes"] != len(data)
                    or meta["source_url"] != url or meta["prefix_limit"] != (limit if prefix else None)):
                raise ValueError(f"Cache integrity failure: {name}")
            self.hits += 1
            return data, meta

        time.sleep(max(0, self.interval - (time.monotonic() - self.last)))
        self.last = time.monotonic()
        self.network += 1
        with self.session.get(url, stream=True, timeout=self.timeout,
                              allow_redirects=False) as response:
            if response.status_code in (403, 429):
                raise RuntimeError("SEC access restricted. Stopping; do not retry immediately.")
            if response.status_code != 200:
                raise RuntimeError(f"SEC HTTP {response.status_code}: {url}")
            chunks = bytearray()
            complete = True
            for chunk in response.iter_content(chunk_size=65536):
                if len(chunks) + len(chunk) > limit:
                    if not prefix:
                        raise ValueError(f"Index exceeds configured size limit: {name}")
                    chunks.extend(chunk[:limit - len(chunks)])
                    complete = False
                    break
                chunks.extend(chunk)
            data = bytes(chunks)
        if prefix:
            if not re.search(rb"<DOCUMENT\s*>", data, re.I):
                raise ValueError(f"No SEC submission document in response: {name}")
        elif INDEX_HEADER.encode() not in data:
            raise ValueError(f"Master index header missing: {name}")
        meta = {
            "source_url": url, "sha256": sha(data), "size_bytes": len(data),
            "source_complete": complete, "prefix_limit": limit if prefix else None,
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        CACHE.mkdir(parents=True, exist_ok=True)
        write_atomic(path, data)
        write_atomic(meta_path, json.dumps(meta, indent=2).encode("utf-8"))
        return data, meta


def load_candidates(report_dir):
    if report_dir is None:
        choices = [p for p in REPORTS.glob("2014q4_*") if (p / "manifest.json").is_file()]
        if not choices:
            raise FileNotFoundError("Run inspect_historical_universe first.")
        report_dir = max(choices, key=lambda p: p.name.rsplit("_", 1)[-1])
    path = Path(report_dir)
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    source = path / "candidate_universe_2014q4.csv"
    data = source.read_bytes()
    if sha(data) != manifest["output_sha256"][source.name]:
        raise ValueError("Candidate frame checksum mismatch.")
    if manifest["filing_window_end"] != END.isoformat() or manifest["final_cohort_selected"]:
        raise ValueError("Unexpected candidate frame.")
    pilot = ROOT / "config" / "pilot_companies.csv"
    if sha(pilot.read_bytes()) != manifest["pilot_registry_sha256"]:
        raise ValueError("Pilot registry differs from candidate frame.")
    with source.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    if len(rows) != manifest["counts"]["candidate"] or len({r["cik"] for r in rows}) != len(rows):
        raise ValueError("Candidate frame reconciliation failed.")
    if any(r["candidate_sector"] not in SECTORS or r["candidate_status"] != "candidate"
           or not re.fullmatch(r"[0-9]{10}", r["cik"]) for r in rows):
        raise ValueError("Invalid candidate row.")
    return path, rows, sha(data)


def rank_candidates(rows):
    queue = []
    for sector in SECTORS:
        items = [dict(row, sampling_key=sha(f"{SEED}:{row['cik']}".encode()))
                 for row in rows if row["candidate_sector"] == sector]
        items.sort(key=lambda row: (not bool(row["pilot_ticker"]), row["sampling_key"], row["cik"]))
        for rank, row in enumerate(items, 1):
            queue.append(dict(row, sector_rank=rank))
    return queue


def parse_index(data, candidate_ids):
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = data.decode("latin-1")
    seen_header = False
    annual, withdrawal, accession = defaultdict(list), defaultdict(list), defaultdict(set)
    row_count = 0
    for line in content.splitlines():
        if line.strip() == INDEX_HEADER:
            seen_header = True
            continue
        if not seen_header or not line.strip() or set(line.strip()) == {"-"}:
            continue
        fields = line.split("|")
        if len(fields) != 5:
            raise ValueError("Malformed EDGAR master index row.")
        raw_cik, name, form, filed, filename = (s.strip() for s in fields)
        if not raw_cik.isdigit():
            raise ValueError("Malformed CIK in master index.")
        cik = raw_cik.zfill(10)
        filed_date = date.fromisoformat(filed) if "-" in filed else datetime.strptime(filed, "%Y%m%d").date()
        if not START <= filed_date <= END:
            raise ValueError("Index contains filing outside 2014.")
        row_count += 1
        if cik not in candidate_ids:
            continue
        match = FILE_PATH.fullmatch(filename)
        if not match:
            raise ValueError(f"Unexpected EDGAR path for CIK {cik}: {filename}")
        accn = match.group(1)
        accession[cik].add(accn)
        entry = (filed_date, accn, filename, form)
        if form == "10-K":
            annual[cik].append(entry)
        elif form.startswith("25") or form.startswith("15-") or form == "15":
            withdrawal[cik].append(entry)
    if not seen_header or not row_count:
        raise ValueError("Empty EDGAR master index.")
    return annual, withdrawal, accession, row_count


class CoverParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.row = 0
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        elif tag == "tr":
            self.parts.append("\n")
            self.row += 1
        elif tag in {"td", "th"}:
            self.parts.append(" | ")
        elif tag in {"p", "div", "br", "table"} and not self.row:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        elif tag == "tr":
            self.parts.append("\n")
            self.row = max(0, self.row - 1)
        elif tag in {"td", "th"}:
            self.parts.append(" | ")
        elif tag in {"p", "div", "table"} and not self.row:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def cover_evidence(data):
    # SEC complete submission SGML: parse only the primary 10-K document's TEXT.
    match = re.search(rb"<DOCUMENT\s*>\s*<TYPE>\s*10-K\s*(?:\r?\n|<)", data, re.I)
    if not match:
        return "primary_10k_not_found", "", ""
    document = re.split(rb"</DOCUMENT\s*>", data[match.start():], maxsplit=1, flags=re.I)[0]
    text = re.search(rb"<TEXT\s*>(.*)", document, re.I | re.S)
    if not text:
        return "primary_text_not_found", "", ""
    try:
        raw = text.group(1).decode("utf-8")
    except UnicodeDecodeError:
        raw = text.group(1).decode("latin-1")
    parser = CoverParser()
    parser.feed(raw)
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    cover = "\n".join(line for line in lines if line)[:30000]
    start = REG_START.search(cover)
    if not start:
        return "section_12b_not_found", "", ""
    end = REG_END.search(cover, start.end())
    if not end or end.start() - start.end() > 5000:
        return "section_boundary_unresolved", "", ""
    section = cover[start.start():end.start()].strip()
    evidence = []
    exchanges = set()
    for line in section.splitlines():
        if not EQUITY.search(line) or MIXED.search(line):
            continue
        # Require a security class and exchange on the same rendered row/line.
        found = {name for name, pattern in EXCHANGES if pattern.search(line)}
        if "NYSE MKT / AMEX" in found:
            found.discard("NYSE")
        if found:
            evidence.append(line)
            exchanges.update(found)
    if not exchanges:
        return "equity_exchange_row_review_required", "", section
    return "equity_exchange_evidence_found", ";".join(sorted(exchanges)), "\n".join(evidence)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--universe-dir", type=Path)
    args = parser.parse_args()
    source_dir, rows, frame_hash = load_candidates(args.universe_dir)
    queue = rank_candidates(rows)
    pilot = [row for row in queue if row["pilot_ticker"]]
    if len(pilot) != 6 or Counter(r["candidate_sector"] for r in pilot) != dict.fromkeys(SECTORS, 2):
        raise ValueError("Six-company pilot not reconciled.")
    print("=" * 70)
    print("FINLENS HISTORICAL LISTING EVIDENCE PILOT")
    print("=" * 70)
    print(f"Candidate frame: {len(queue):,} issuers")
    print(f"Verification pilot: {len(pilot)} issuers")
    client = ArchiveCache()
    annual, withdrawal, accession = defaultdict(list), defaultdict(list), defaultdict(set)
    index_manifest = []
    candidate_ids = {r["cik"] for r in queue}
    for quarter in range(1, 5):
        print(f"Reading 2014 Q{quarter} SEC master index...", flush=True)
        data, metadata = client.get(f"edgar/full-index/2014/QTR{quarter}/master.idx",
                                    f"2014q{quarter}_master.idx", INDEX_MAX)
        aa, ww, ii, n = parse_index(data, candidate_ids)
        for cik, entries in aa.items():
            annual[cik].extend(entries)
        for cik, entries in ww.items():
            withdrawal[cik].extend(entries)
        for cik, entries in ii.items():
            accession[cik].update(entries)
        index_manifest.append(dict(metadata, index_rows=n, quarter=quarter))

    results = []
    try:
        for row in sorted(pilot, key=lambda item: item["pilot_ticker"]):
            cik = row["cik"]
            out = {"ticker": row["pilot_ticker"], "cik": cik,
                   "sector": row["candidate_sector"], "sector_rank": row["sector_rank"],
                   "q4_accession_found_in_index": row["latest_accession"] in accession[cik],
                   "annual_filing_date": "", "annual_accession": "",
                   "evidence_url": "", "source_prefix_sha256": "",
                   "cached_bytes": "", "source_complete": "", "exchange": "",
                   "evidence_excerpt": "", "subsequent_withdrawal_forms": "",
                   "listing_evidence_status": "", "cohort_approved": False}
            options = sorted(set(annual[cik]), reverse=True)
            if not options:
                out["listing_evidence_status"] = "no_2014_10k_review_required"
            else:
                filed, accn, filename, _ = options[0]
                out.update(annual_filing_date=filed.isoformat(), annual_accession=accn)
                data, meta = client.get(filename, f"{cik}_{accn}_cover.prefix",
                                        PREFIX_BYTES, prefix=True)
                status, exchange, excerpt = cover_evidence(data)
                notices = sorted(x for x in set(withdrawal[cik]) if x[0] >= filed)
                out.update(evidence_url=meta["source_url"],
                           source_prefix_sha256=meta["sha256"],
                           cached_bytes=meta["size_bytes"],
                           source_complete=meta["source_complete"],
                           exchange=exchange, evidence_excerpt=excerpt,
                           subsequent_withdrawal_forms=json.dumps(
                               [{"form": x[3], "date": x[0].isoformat(), "accession": x[1]}
                                for x in notices]),
                           listing_evidence_status=("withdrawal_notice_review_required" if notices
                               else "q4_accession_review_required" if not out["q4_accession_found_in_index"]
                               else status))
            results.append(out)
            print(f"{out['ticker']} | {out['annual_filing_date']} | "
                  f"{out['exchange'] or '-'} | {out['listing_evidence_status']}", flush=True)
    finally:
        client.session.close()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = REPORTS / f"listing_pilot_{stamp}"
    output.mkdir(parents=True, exist_ok=False)
    write_csv(output / "ranked_candidate_queue.csv", queue, list(queue[0]))
    write_csv(output / "pilot_listing_evidence.csv", results, list(results[0]))
    summary = Counter(r["listing_evidence_status"] for r in results)
    manifest = {"candidate_frame": str(source_dir), "candidate_sha256": frame_hash,
                "sampling_seed": SEED, "sampling_method": "pilot first; SHA256 CIK order within sector",
                "cutoff": END.isoformat(), "index_sources": index_manifest,
                "status_counts": dict(summary), "cohort_approved": False,
                "output_sha256": {p.name: sha(p.read_bytes()) for p in output.glob("*.csv")}}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("\nLISTING EVIDENCE SUMMARY")
    for key, value in sorted(summary.items()):
        print(f"{key}: {value}")
    print(f"Network requests: {client.network}")
    print(f"Cache hits: {client.hits}")
    print("Candidate queue reconciliation: PASSED")
    print("Final company approvals: 0")
    print("Pilot configuration modified: 0")
    print("Database modifications: 0")
    print(f"Reports: {output}")
    print("Historical listing evidence pilot: COMPLETED")


if __name__ == "__main__":
    main()
