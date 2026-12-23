import json
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

try:
    from src.preprocessing import verify_expanded_filing_samples as v
except ModuleNotFoundError as exc:
    if exc.name != "src":
        raise
    import verify_expanded_filing_samples as v


def fixture():
    cik = "0000000011"
    registry = dict(cik=cik, ticker="NEW", sector="Retail")
    samples = []
    for i, kind in enumerate(("earliest_period", "middle_period", "latest_period"), 1):
        samples.append(dict(**registry, review_id=f"XR{i:06d}", scope_group_id="G1",
                            concept_code="revenue", taxonomy="us-gaap", xbrl_tag="Revenues",
                            policy_code="conditional", alignment_type="annual_total", priority="1",
                            period_start=f"202{i}-01-01", period_end=f"202{i}-12-31",
                            filing_date=f"202{i+1}-02-28", form_type="10-K",
                            accession_number=f"0000000011-2{i+1}-000001", unit="USD",
                            reported_value="100.00", source_record_hash=str(i)*64,
                            source_file_hash="a"*64, sample_type=kind,
                            source_same_day_conflict="False", verification_status="pending"))
    filings = [dict(**registry, accession_number=r["accession_number"], priority="1",
                    filing_date=r["filing_date"], representative_observations="1") for r in samples]
    group = dict(scope_group_id="G1", **{k:samples[0][k] for k in v.GROUP_FIELDS},
                 scheduled_samples="3", status="scheduled")
    meta = dict(representative_observations=3, unique_filings=3, scope_role_groups=1,
                scheduled_scope_role_groups=1, companies_selected=1, sample_minimum_distinct_filings=3)
    snapshot = SimpleNamespace(registry=[registry], manifest=[dict(**registry, status="SUCCESS",
                                                                  sha256="a"*64)],
                               raw_dir=Path("."), pilot_manifest={})
    return samples, filings, [group], meta, snapshot


def record(sample):
    r = dict(sample)
    for k in ("period_start", "period_end", "filing_date"):
        r[k] = date.fromisoformat(r[k]) if r[k] else None
    r["reported_value"] = Decimal(r["reported_value"])
    return r


def fake_verify(loader, ticker, cik, accession, rows, index):
    return [dict(r, match_status="exact_match", match_reason="test",
                 semantic_verification_status="pending") for r in rows]


def fake_presentation(client, cik, accession):
    return {}


def fake_assess(row, presentation):
    return dict(row, scope_status="primary_statement_candidate", semantic_verification_status="pending")


class TestExpandedFilingSamples(unittest.TestCase):
    def test_worklist_reconciliation(self):
        args = fixture()
        by_filing, by_group = v.validate_input(*args)
        self.assertEqual(len(by_filing), 3)
        self.assertEqual(len(by_group["G1"]), 3)

    def test_duplicate_review_id_rejected(self):
        args = fixture()
        args[0][1]["review_id"] = args[0][0]["review_id"]
        with self.assertRaises(ValueError):
            v.validate_input(*args)

    def test_pilot_isolation(self):
        args = fixture()
        args[-1].pilot_manifest = {args[0][0]["cik"]: {}}
        with self.assertRaises(ValueError):
            v.validate_input(*args)

    def test_distinct_periods_enforced(self):
        args = fixture()
        for key in ("period_start", "period_end"):
            args[0][1][key] = args[0][0][key]
        with self.assertRaises(ValueError):
            v.validate_input(*args)

    def test_decimal_source_match_and_hash(self):
        samples, _, _, _, snapshot = fixture()
        records = [record(r) for r in samples]
        records[0]["reported_value"] = Decimal("100")
        index = v.build_observation_index(snapshot, samples, lambda *a, **k: records)
        self.assertEqual(len(index), 3)
        records[0]["source_file_hash"] = "b"*64
        with self.assertRaises(ValueError):
            v.build_observation_index(snapshot, samples, lambda *a, **k: records)

    def test_source_duplicates_fail_closed(self):
        samples, _, _, _, snapshot = fixture()
        records = [record(r) for r in samples]
        with self.assertRaises(ValueError):
            v.build_observation_index(snapshot, samples, lambda *a, **k: records+[records[0]])

    def test_balanced_pilot_and_resume(self):
        filings = [dict(cik=str(i), accession_number=str(i), sector=sector)
                   for n, sector in enumerate(v.SECTORS) for i in range(n*3,n*3+3)]
        pilot = v.choose_filings(filings, {}, pilot=True)
        self.assertEqual(len(pilot), 6)
        receipts = {v.filing_key(pilot[0]): {"status":"completed"},
                    v.filing_key(pilot[1]): {"status":"failed"}}
        self.assertEqual(len(v.choose_filings(filings, receipts, pilot=True)), 4)
        self.assertEqual(len(v.choose_filings(filings, receipts, pilot=True, retry_failed=True)), 5)
        self.assertEqual(len(v.choose_filings(filings, receipts, max_filings=2)), 2)

    def test_receipt_and_resume_integrity(self):
        samples, filings, *_ = fixture()
        first = samples[:1]
        result = v.process_filing(filings[0], first, {}, None, None, fake_verify,
                                  fake_presentation, fake_assess, lambda x:x, "hash")
        self.assertEqual(result["status"], "completed")
        key = v.filing_key(filings[0])
        self.assertEqual(result["observations"][0]["semantic_verification_status"], "pending")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path = v.receipt_path(folder, key)
            v.write_json(path, result)
            self.assertEqual(v.load_receipts(folder, "hash", {key:first})[key], result)
            corrupt = json.loads(path.read_text())
            corrupt["observations"][0]["reported_value"] = "999"
            v.write_json(path, corrupt)
            with self.assertRaises(ValueError):
                v.load_receipts(folder, "hash", {key:first})
            v.write_json(path, result)
            with self.assertRaises(ValueError):
                v.load_receipts(folder, "other", {key:first})

    def test_failed_presentation_preserves_technical_evidence(self):
        samples, filings, *_ = fixture()
        def fail(*args):
            raise OSError("test retrieval failure")
        result = v.process_filing(filings[0], samples[:1], {}, None, None, fake_verify,
                                  fail, fake_assess, lambda x:x, "hash")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["observations"][0]["match_status"], "exact_match")
        self.assertEqual(result["observations"][0]["scope_status"], "presentation_failed")

    def test_group_status_never_approves(self):
        samples, *_ = fixture()
        groups = {"G1":samples}
        results = {r["review_id"]:dict(r, match_status="exact_match",
                                      scope_status="primary_statement_candidate") for r in samples}
        report = v.group_report(groups, results)[0]
        self.assertEqual(report["evidence_status"], "all_exact_primary_candidates")
        self.assertFalse(report["approved"])
        self.assertEqual(report["semantic_verification_status"], "pending")
        results[samples[0]["review_id"]]["scope_status"] = "other_role_only"
        self.assertEqual(v.group_report(groups, results)[0]["evidence_status"], "scope_review_required")
        results.pop(samples[1]["review_id"])
        self.assertEqual(v.group_report(groups, results)[0]["evidence_status"], "pending_samples")


if __name__ == "__main__":
    unittest.main()
