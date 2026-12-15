"""Persistent raw financial data cache for FINLENS."""

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class FinancialDataCache:
    """Manage cached financial facts and historical snapshots."""

    def __init__(self, root=None):

        self.root = (
            Path(root)
            if root is not None
            else PROJECT_ROOT / "data" / "raw" / "companyfacts"
        )

        self.snapshot_dir = self.root / "snapshots"

        self.root.mkdir(parents=True, exist_ok=True)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _normalize_cik(cik):

        cik = str(cik).strip()

        if (
            not cik.isascii()
            or not cik.isdigit()
            or len(cik) > 10
            or int(cik) == 0
        ):
            raise ValueError(f"Invalid CIK: {cik}")

        return cik.zfill(10)

    def _path(self, cik):

        cik = self._normalize_cik(cik)

        return self.root / f"CIK{cik}.json"

    @staticmethod
    def checksum(content):

        return hashlib.sha256(content).hexdigest()

    @staticmethod
    def _atomic_write(path, content):

        path.parent.mkdir(parents=True, exist_ok=True)

        temporary_path = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=path.parent,
                delete=False
            ) as file:

                temporary_path = Path(file.name)

                file.write(content)
                file.flush()
                os.fsync(file.fileno())

            temporary_path.replace(path)

        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _validate(self, cik, data):

        if not isinstance(data, dict):
            raise ValueError("Invalid financial data structure.")

        if self._normalize_cik(data["cik"]) != cik:
            raise ValueError("Cached CIK does not match requested CIK.")

        if not data.get("facts", {}).get("us-gaap"):
            raise ValueError("Missing US-GAAP financial facts.")

    def exists(self, cik):

        return self._path(cik).is_file()

    def load(self, cik):

        cik = self._normalize_cik(cik)
        path = self._path(cik)

        content = path.read_bytes()

        data = json.loads(content)

        self._validate(cik, data)

        return data

    def archive_existing(self, cik):

        cik = self._normalize_cik(cik)
        path = self._path(cik)

        if not path.exists():
            return None

        content = path.read_bytes()

        data = json.loads(content)

        self._validate(cik, data)

        digest = self.checksum(content)

        company_dir = self.snapshot_dir / f"CIK{cik}"

        snapshot_path = company_dir / f"{digest}.json"

        if not snapshot_path.exists():

            self._atomic_write(snapshot_path, content)

        if self.checksum(snapshot_path.read_bytes()) != digest:
            raise ValueError("Snapshot checksum verification failed.")

        return snapshot_path

    def save(self, cik, data):

        cik = self._normalize_cik(cik)

        self._validate(cik, data)

        path = self._path(cik)

        content = json.dumps(
            data,
            ensure_ascii=False
        ).encode("utf-8")

        if path.exists():

            previous_data = self.load(cik)

            if previous_data == data:
                return path

            self.archive_existing(cik)

        self._atomic_write(path, content)

        return path

    def metadata(self, cik):

        cik = self._normalize_cik(cik)
        path = self._path(cik)

        content = path.read_bytes()

        data = json.loads(content)

        self._validate(cik, data)

        return {
            "cik": cik,
            "file_name": path.name,
            "size_bytes": len(content),
            "sha256": self.checksum(content),
            "modified_at_utc": datetime.fromtimestamp(
                path.stat().st_mtime,
                tz=timezone.utc
            ).isoformat()
        }
