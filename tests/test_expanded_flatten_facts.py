"""Regression tests for explicit expanded snapshot extraction (no SEC or DB)."""
import contextlib
import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from src.preprocessing import flatten_facts as m


class ExpandedFlattenTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        pilot_raw = self.root / "data/raw/companyfacts"
        self.patcher = patch.multiple(
            m,
            PROJECT_ROOT=self.root,
            RAW_DIR=pilot_raw,
            REGISTRY_PATH=self.root / "config/pilot_companies.csv",
            MANIFEST_PATH=pilot_raw / "download_manifest.csv",
            EXPANDED_ROOT=self.root / "data/raw/companyfacts_expanded",
            AUDIT_ROOT=self.root / "reports/data_quality/expanded_raw_facts",
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.make_snapshot()

    @staticmethod
    def putcsv(path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        m.write_report(path, rows)

    @staticmethod
    def putjson(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def make_snapshot(self):
        cohort_dir = self.root / "reports/data_quality/universe/cohort_fixture"
        cohort, registry = [], []
        pilot_registry, pilot_manifest = [], []
        for i in range(120):
            cik = str(i + 1).zfill(10)
            sector = m.SECTORS[i // 40]
            pilot = f"P{i+1}" if i % 40 < 2 else ""
            cohort.append(dict(cik=cik, sector=sector, pilot_ticker=pilot,
                               selection_status="selected_evidence_screened"))
            registry.append(dict(cik=cik, ticker=pilot or cik, sector=sector,
                                 pilot_ticker=pilot))
        self.putcsv(cohort_dir / "selected_company_cohort.csv", cohort)
        cohort_hash = m.file_sha(cohort_dir / "selected_company_cohort.csv")
        self.raw = m.EXPANDED_ROOT / cohort_hash[:16]
        self.run = self.raw / "runs" / "fixture"
        self.run.mkdir(parents=True)
        self.putcsv(self.raw / "company_registry.csv", registry)
        self.manifest = []
        for row in registry:
            cik = row["cik"]
            # Deliberately preserve a high-precision decimal string as JSON
            # numeric syntax (not as a quoted number).
            payload = ('{"cik":' + str(int(cik))
                       + ',"entityName":"Fixture","facts":{"us-gaap":{"Revenue":'
                       '{"units":{"USD":[{"val":1.123456789123456789,'
                       '"start":"2015-01-01","end":"2015-03-31",'
                       '"accn":"fixture","form":"10-Q",'
                       '"filed":"2015-04-01","fy":2015,"fp":"Q1"}]}}}}}')
            data = payload.encode("utf-8")
            path = self.raw / f"CIK{cik}.json"
            path.write_bytes(data)
            sidecar = dict(
                sha256=m.calculate_sha256(data), size_bytes=len(data),
                source_url="fixture", http_status=200,
                source_type="PILOT_SNAPSHOT" if row["pilot_ticker"] else "SEC_DOWNLOAD",
            )
            self.putjson(path.with_name(path.name + ".metadata.json"), sidecar)
            entry = dict(
                cik=cik, ticker=row["ticker"], sector=row["sector"],
                status="SUCCESS", raw_observations=1, financial_concepts=1,
                sha256=sidecar["sha256"], size_bytes=len(data),
                source_url="fixture", http_status=200,
                file_path=path.relative_to(self.root).as_posix(),
            )
            self.manifest.append(entry)
            if row["pilot_ticker"]:
                p = m.RAW_DIR / path.name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
                pilot_registry.append(dict(cik=cik, ticker=row["ticker"], sector=row["sector"]))
                pilot_manifest.append(entry)
        self.putcsv(m.REGISTRY_PATH, pilot_registry)
        self.putcsv(m.MANIFEST_PATH, pilot_manifest)
        self.putcsv(self.run / "download_manifest.csv", self.manifest)
        self.putjson(self.run / "snapshot_manifest.json", dict(
            complete_request_processing=True, cohort_sha256=cohort_hash,
            registry_sha256=m.file_sha(self.raw / "company_registry.csv"),
            output_sha256={
                "download_manifest.csv": m.file_sha(self.run / "download_manifest.csv")
            },
            cohort_dir=str(cohort_dir), company_count=120,
            pilot_registry_sha256=m.file_sha(m.REGISTRY_PATH),
            pilot_download_manifest_sha256=m.file_sha(m.MANIFEST_PATH),
            raw_observations=120, status_counts={"SUCCESS": 120},
            unavailable_ciks=[],
        ))

    def test_explicit_snapshot_keeps_pilot_default_and_decimal_lineage(self):
        pilot = {company["cik"]: rows for company, rows in m.flatten_dataset()}
        self.assertEqual(len(pilot), 6)
        expanded = dict((company["cik"], rows) for company, rows in m.flatten_dataset(self.run))
        self.assertEqual(len(expanded), 120)
        for cik, rows in pilot.items():
            self.assertEqual(rows, expanded[cik])
        for rows in expanded.values():
            self.assertEqual(rows[0]["reported_value"], Decimal("1.123456789123456789"))
            self.assertEqual(
                rows[0]["source_record_hash"],
                m.calculate_sha256(rows[0]["source_record"].encode("utf-8")),
            )

    def test_full_audit_reconciles_and_does_not_claim_fiscal_coverage(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m.audit_expanded(self.run), 0)
        report = next(m.AUDIT_ROOT.glob("*/*/audit_manifest.json"))
        audit = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(audit["totals"]["parsed_observations"], 120)
        self.assertEqual(audit["pilot_record_reconciliations"], 6)
        self.assertTrue(audit["record_parse_gate_passed"])
        self.assertFalse(audit["fiscal_period_coverage_verified"])

    def test_parse_rejection_and_source_tamper_are_not_ignored(self):
        row = dict(self.manifest[-1])
        path = self.raw / f"CIK{row['cik']}.json"
        data = path.read_bytes().replace(b"1.123456789123456789", b'"invalid"')
        path.write_bytes(data)
        row["sha256"], row["size_bytes"] = m.calculate_sha256(data), len(data)
        rejects = []
        self.assertEqual(m.flatten_company(row, raw_dir=self.raw, reject_writer=rejects.append), [])
        self.assertEqual(len(rejects), 1)
        self.assertEqual(rejects[0]["issue"], "PARSE_REJECTED")
        self.assertTrue(rejects[0]["source_record_hash"])
        with self.assertRaises(ValueError):
            m.flatten_company(row, raw_dir=self.raw)
        with self.assertRaisesRegex(ValueError, "checksum"):
            m.flatten_company(self.manifest[-1], raw_dir=self.raw)

    def test_changed_registry_manifest_is_blocked(self):
        path = self.raw / "company_registry.csv"
        with path.open("ab") as file:
            file.write(b"\n")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            m.load_expanded_snapshot(self.run)


if __name__ == "__main__":
    unittest.main()
