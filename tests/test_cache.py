"""Automated tests for financial data caching and versioning."""

import copy
import json

import pytest

from src.ingestion.cache import FinancialDataCache


CIK = "0000320193"


@pytest.fixture
def sample_facts():

    return {
        "cik": 320193,
        "entityName": "Synthetic Test Company",
        "facts": {
            "us-gaap": {
                "Assets": {
                    "units": {
                        "USD": [
                            {
                                "end": "2024-12-31",
                                "val": 1000000
                            }
                        ]
                    }
                }
            }
        }
    }


@pytest.fixture
def cache(tmp_path):

    return FinancialDataCache(root=tmp_path)


def test_cache_initially_empty(cache):

    assert not cache.exists(CIK)


def test_save_and_load(cache, sample_facts):

    path = cache.save(CIK, sample_facts)

    assert path.exists()
    assert cache.exists(CIK)
    assert cache.load(CIK) == sample_facts


def test_cik_normalization(cache, sample_facts):

    cache.save(320193, sample_facts)

    assert cache.exists("0000320193")
    assert cache.load("320193") == sample_facts


def test_checksum_metadata(cache, sample_facts):

    path = cache.save(CIK, sample_facts)

    metadata = cache.metadata(CIK)

    assert metadata["cik"] == CIK
    assert len(metadata["sha256"]) == 64
    assert metadata["size_bytes"] == path.stat().st_size

    assert metadata["sha256"] == cache.checksum(
        path.read_bytes()
    )


def test_identical_data_does_not_create_snapshot(
    cache, sample_facts
):

    cache.save(CIK, sample_facts)
    cache.save(CIK, sample_facts)

    snapshots = list(
        cache.snapshot_dir.rglob("*.json")
    )

    assert len(snapshots) == 0


def test_updated_data_preserves_previous_version(
    cache, sample_facts
):

    path = cache.save(CIK, sample_facts)

    original_bytes = path.read_bytes()
    original_hash = cache.checksum(original_bytes)

    updated_facts = copy.deepcopy(sample_facts)

    updated_facts["facts"]["us-gaap"]["Assets"][
        "units"
    ]["USD"][0]["val"] = 1200000

    cache.save(CIK, updated_facts)

    snapshot_path = (
        cache.snapshot_dir
        / f"CIK{CIK}"
        / f"{original_hash}.json"
    )

    assert snapshot_path.exists()
    assert snapshot_path.read_bytes() == original_bytes

    assert json.loads(
        snapshot_path.read_bytes()
    ) == sample_facts

    assert cache.load(CIK) == updated_facts


def test_duplicate_snapshots_are_not_created(
    cache, sample_facts
):

    cache.save(CIK, sample_facts)

    first = cache.archive_existing(CIK)
    second = cache.archive_existing(CIK)

    assert first == second

    snapshots = list(
        cache.snapshot_dir.rglob("*.json")
    )

    assert len(snapshots) == 1


def test_mismatched_cik_is_rejected(cache, sample_facts):

    with pytest.raises(ValueError):
        cache.save("0000789019", sample_facts)


def test_missing_financial_facts_are_rejected(
    cache, sample_facts
):

    sample_facts["facts"] = {}

    with pytest.raises(ValueError):
        cache.save(CIK, sample_facts)


def test_corrupted_json_is_detected(cache, sample_facts):

    path = cache.save(CIK, sample_facts)

    path.write_text(
        "invalid json content",
        encoding="utf-8"
    )

    with pytest.raises(json.JSONDecodeError):
        cache.load(CIK)


@pytest.mark.parametrize(
    "invalid_cik",
    ["", "ABC", "-123", "0", "12345678901"]
)
def test_invalid_cik_is_rejected(cache, invalid_cik):

    with pytest.raises(ValueError):
        cache.exists(invalid_cik)


def test_corrupted_snapshot_is_detected(
    cache, sample_facts
):

    cache.save(CIK, sample_facts)

    snapshot = cache.archive_existing(CIK)

    snapshot.write_bytes(b"corrupted snapshot")

    with pytest.raises(
        ValueError,
        match="Snapshot checksum verification failed"
    ):
        cache.archive_existing(CIK)
