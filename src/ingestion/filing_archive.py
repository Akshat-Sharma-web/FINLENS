
import argparse
import hashlib
import json
import os
import re
import tempfile
import time

from datetime import datetime, timezone
from pathlib import Path

import requests

from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parents[2]

ARCHIVE_DIR = (
    PROJECT_ROOT / "data" / "raw" / "filings"
)

SEC_ARCHIVE_URL = (
    "https://www.sec.gov/Archives/edgar/data"
)

MAX_FILE_BYTES = 100 * 1024 * 1024


class FilingArchiveClient:

    def __init__(self, cache_dir=ARCHIVE_DIR):
        config = dotenv_values(PROJECT_ROOT / ".env")

        user_agent = config.get("SEC_USER_AGENT", "")

        if not user_agent or "example.com" in user_agent:
            raise ValueError("Invalid SEC user agent.")

        self.requests_per_second = float(
            config.get("SEC_REQUESTS_PER_SECOND", 5)
        )

        self.timeout = float(
            config.get("SEC_REQUEST_TIMEOUT", 30)
        )

        if not 0 < self.requests_per_second <= 10:
            raise ValueError("Invalid SEC request rate.")

        if self.timeout <= 0:
            raise ValueError("Invalid request timeout.")

        self.cache_dir = Path(cache_dir)

        self.session = requests.Session()

        self.session.headers.update({
            "User-Agent": user_agent,
            "Accept": "*/*",
        })

        self.last_request = None
        self.network_requests = 0
        self.cache_hits = 0

    @staticmethod
    def normalize_cik(cik):
        cik = str(cik)

        if not re.fullmatch(r"[0-9]{1,10}", cik):
            raise ValueError("Invalid CIK.")

        if int(cik) == 0:
            raise ValueError("CIK cannot be zero.")

        return cik.zfill(10)

    @staticmethod
    def validate_accession(accession):
        if not re.fullmatch(
            r"[0-9]{10}-[0-9]{2}-[0-9]{6}",
            accession,
        ):
            raise ValueError("Invalid accession number.")

        return accession

    @staticmethod
    def validate_filename(filename):
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]*",
            filename,
        ):
            raise ValueError("Invalid archive filename.")

        if ".." in filename:
            raise ValueError("Unsafe archive filename.")

        return filename

    @staticmethod
    def sha256(content):
        return hashlib.sha256(content).hexdigest()

    @staticmethod
    def atomic_write(path, content):
        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        temporary_path = None

        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent,
                delete=False,
            ) as temporary:

                temporary_path = Path(temporary.name)

                temporary.write(content)
                temporary.flush()
                os.fsync(temporary.fileno())

            temporary_path.replace(path)

        finally:
            if (
                temporary_path is not None
                and temporary_path.exists()
            ):
                temporary_path.unlink()

    def rate_limit(self):
        interval = 1 / self.requests_per_second

        if self.last_request is not None:
            elapsed = (
                time.monotonic() - self.last_request
            )

            if elapsed < interval:
                time.sleep(interval - elapsed)

        self.last_request = time.monotonic()

    def request_bytes(self, url):
        for attempt in range(4):
            self.rate_limit()
            self.network_requests += 1

            try:
                with self.session.get(
                    url,
                    timeout=self.timeout,
                    stream=True,
                    allow_redirects=False,
                ) as response:

                    if response.status_code == 403:
                        raise PermissionError(
                            "SEC archive access denied. "
                            "Do not repeatedly retry."
                        )

                    if response.status_code == 429:
                        raise RuntimeError(
                            "SEC rate limit reached. "
                            "Stop and retry later."
                        )

                    if response.status_code in {
                        500, 502, 503, 504
                    } and attempt < 3:
                        time.sleep(2 ** attempt)
                        continue

                    response.raise_for_status()

                    if response.status_code != 200:
                        raise ValueError(
                            "Unexpected SEC response status."
                        )

                    chunks = []
                    total_bytes = 0

                    for chunk in response.iter_content(
                        chunk_size=65536
                    ):
                        if not chunk:
                            continue

                        total_bytes += len(chunk)

                        if total_bytes > MAX_FILE_BYTES:
                            raise ValueError(
                                "Archive file exceeds size limit."
                            )

                        chunks.append(chunk)

                    content = b"".join(chunks)

                    if not content:
                        raise ValueError(
                            "Empty SEC archive response."
                        )

                    return content

            except (
                requests.ConnectionError,
                requests.Timeout,
            ):
                if attempt == 3:
                    raise

                time.sleep(2 ** attempt)

        raise RuntimeError("SEC archive retrieval failed.")

    def filing_directory(self, cik, accession):
        cik = self.normalize_cik(cik)
        accession = self.validate_accession(accession)

        return (
            self.cache_dir
            / f"CIK{cik}"
            / accession
        )

    def document_url(self, cik, accession, filename):
        cik = self.normalize_cik(cik)
        accession = self.validate_accession(accession)
        filename = self.validate_filename(filename)

        return (
            f"{SEC_ARCHIVE_URL}/{int(cik)}/"
            f"{accession.replace('-', '')}/"
            f"{filename}"
        )

    def get_document(self, cik, accession, filename):
        filename = self.validate_filename(filename)

        directory = self.filing_directory(
            cik, accession
        )

        path = directory / filename

        metadata_path = directory / (
            filename + ".metadata.json"
        )

        url = self.document_url(
            cik, accession, filename
        )

        if path.exists() or metadata_path.exists():

            if not (
                path.exists() and metadata_path.exists()
            ):
                raise ValueError(
                    "Incomplete archive cache entry."
                )

            content = path.read_bytes()

            metadata = json.loads(
                metadata_path.read_text(
                    encoding="utf-8"
                )
            )

            if metadata["sha256"] != self.sha256(content):
                raise ValueError(
                    "Cached document checksum mismatch."
                )

            if metadata["size_bytes"] != len(content):
                raise ValueError(
                    "Cached document size mismatch."
                )

            if metadata["source_url"] != url:
                raise ValueError(
                    "Cached document source mismatch."
                )

            self.cache_hits += 1

            return path, metadata

        content = self.request_bytes(url)

        if filename.endswith(".json"):
            json.loads(content)

        if filename.endswith(".zip"):
            if not content.startswith(b"PK"):
                raise ValueError(
                    "Invalid ZIP response signature."
                )

        metadata = {
            "cik": self.normalize_cik(cik),
            "accession_number": accession,
            "filename": filename,
            "source_url": url,
            "size_bytes": len(content),
            "sha256": self.sha256(content),
            "retrieved_at_utc": datetime.now(
                timezone.utc
            ).isoformat(),
        }

        self.atomic_write(path, content)

        self.atomic_write(
            metadata_path,
            json.dumps(
                metadata,
                indent=2,
            ).encode("utf-8"),
        )

        return path, metadata

    def get_filing_index(self, cik, accession):
        path, _ = self.get_document(
            cik,
            accession,
            "index.json",
        )

        index = json.loads(
            path.read_text(encoding="utf-8")
        )

        items = index["directory"]["item"]

        if not isinstance(items, list) or not items:
            raise ValueError(
                "Invalid SEC filing directory."
            )

        return items

    def get_xbrl_package(self, cik, accession):
        items = self.get_filing_index(
            cik, accession
        )

        packages = [
            item["name"]
            for item in items
            if item["name"].endswith("-xbrl.zip")
        ]

        if len(packages) != 1:
            raise ValueError(
                f"Expected one XBRL package; "
                f"found {len(packages)}."
            )

        return self.get_document(
            cik,
            accession,
            packages[0],
        )

    def close(self):
        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--cik", required=True)
    parser.add_argument("--accession", required=True)

    args = parser.parse_args()

    with FilingArchiveClient() as client:

        print("=" * 70)
        print("SEC FILING ARCHIVE RETRIEVAL")
        print("=" * 70)

        items = client.get_filing_index(
            args.cik,
            args.accession,
        )

        path, metadata = client.get_xbrl_package(
            args.cik,
            args.accession,
        )

        print(f"Company CIK: {metadata['cik']}")
        print(f"Accession: {args.accession}")
        print(f"Available filing documents: {len(items)}")

        print("\nXBRL PACKAGE")

        print(f"Filename: {metadata['filename']}")
        print(f"Size: {metadata['size_bytes']:,} bytes")
        print(f"SHA-256: {metadata['sha256']}")
        print(f"Retrieved at: {metadata['retrieved_at_utc']}")

        print("\nVALIDATION SUMMARY")
        print(f"SEC network requests: {client.network_requests}")
        print(f"Cache hits: {client.cache_hits}")
        print("Document integrity: PASSED")
        print("ZIP extraction performed: No")
        print("Evidence approvals created: 0")
        print("Database records inserted: 0")

        print(f"\nCached package:\n{path}")

        print("\nSEC filing archive retrieval: COMPLETED")


if __name__ == "__main__":
    main()
