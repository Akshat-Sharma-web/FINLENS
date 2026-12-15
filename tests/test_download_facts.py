"""Integration tests for FINLENS financial data ingestion."""

import copy
import json
from unittest.mock import patch

import pandas as pd
import pytest
import requests

from src.ingestion import download_facts as downloader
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
def environment(tmp_path, monkeypatch):

    registry = tmp_path / "pilot_companies.csv"
    raw_dir = tmp_path / "data" / "raw" / "companyfacts"

    pd.DataFrame([{
        "ticker": "TEST",
        "cik": CIK,
        "company_name": "Synthetic Test Company",
        "sector": "Technology"
    }]).to_csv(registry, index=False)

    monkeypatch.setattr(
        downloader, "PROJECT_ROOT", tmp_path
    )

    monkeypatch.setattr(
        downloader, "REGISTRY_PATH", registry
    )

    monkeypatch.setattr(
        downloader, "RAW_DIR", raw_dir
    )

    return FinancialDataCache(root=raw_dir)


def read_manifest(cache):

    return pd.read_csv(
        cache.root / "download_manifest.csv",
        dtype={"cik": str},
        keep_default_na=False
    )


def test_initial_download(environment, sample_facts):

    with patch.object(
        downloader.SECClient,
        "get_company_facts",
        return_value=sample_facts
    ) as fetch:

        result = downloader.download_company_facts()

        assert result == 0
        assert fetch.call_count == 1

    assert environment.load(CIK) == sample_facts

    manifest = read_manifest(environment)

    assert manifest.iloc[0]["retrieval_mode"] == "DOWNLOAD"
    assert manifest.iloc[0]["status"] == "SUCCESS"


def test_cache_hit_avoids_api(environment, sample_facts):

    environment.save(CIK, sample_facts)

    with patch.object(
        downloader.SECClient,
        "get_company_facts"
    ) as fetch:

        result = downloader.download_company_facts()

        assert result == 0
        fetch.assert_not_called()

    manifest = read_manifest(environment)

    assert manifest.iloc[0]["retrieval_mode"] == "CACHE"


def test_refresh_preserves_previous_version(
    environment, sample_facts
):

    original_path = environment.save(CIK, sample_facts)

    original_bytes = original_path.read_bytes()
    original_hash = environment.checksum(original_bytes)

    updated = copy.deepcopy(sample_facts)

    updated["facts"]["us-gaap"]["Assets"][
        "units"
    ]["USD"][0]["val"] = 1500000

    with patch.object(
        downloader.SECClient,
        "get_company_facts",
        return_value=updated
    ) as fetch:

        result = downloader.download_company_facts(
            refresh=True
        )

        assert result == 0
        assert fetch.call_count == 1

    assert environment.load(CIK) == updated

    snapshot = (
        environment.snapshot_dir
        / f"CIK{CIK}"
        / f"{original_hash}.json"
    )

    assert snapshot.exists()
    assert snapshot.read_bytes() == original_bytes
    assert json.loads(snapshot.read_bytes()) == sample_facts

    manifest = read_manifest(environment)

    assert manifest.iloc[0]["retrieval_mode"] == "REFRESH"


def test_identical_refresh_creates_no_snapshot(
    environment, sample_facts
):

    environment.save(CIK, sample_facts)

    with patch.object(
        downloader.SECClient,
        "get_company_facts",
        return_value=sample_facts
    ):

        result = downloader.download_company_facts(
            refresh=True
        )

    assert result == 0

    assert not list(
        environment.snapshot_dir.rglob("*.json")
    )


def test_failed_refresh_preserves_existing_data(
    environment, sample_facts
):

    environment.save(CIK, sample_facts)

    with patch.object(
        downloader.SECClient,
        "get_company_facts"
    ):

        assert downloader.download_company_facts() == 0

    manifest_path = (
        environment.root / "download_manifest.csv"
    )

    original_manifest = manifest_path.read_bytes()

    original_hash = environment.metadata(CIK)["sha256"]

    with patch.object(
        downloader.SECClient,
        "get_company_facts",
        side_effect=requests.Timeout("Simulated failure")
    ):

        result = downloader.download_company_facts(
            refresh=True
        )

    assert result == 1

    assert environment.load(CIK) == sample_facts

    assert (
        environment.metadata(CIK)["sha256"]
        == original_hash
    )

    assert manifest_path.read_bytes() == original_manifest

    assert (
        environment.root / "failed_run_manifest.csv"
    ).exists()


def test_cache_preserves_retrieval_timestamp(
    environment, sample_facts
):

    with patch.object(
        downloader.SECClient,
        "get_company_facts",
        return_value=sample_facts
    ):

        assert downloader.download_company_facts() == 0

    first = read_manifest(environment).iloc[0]

    with patch.object(
        downloader.SECClient,
        "get_company_facts"
    ) as fetch:

        assert downloader.download_company_facts() == 0

        fetch.assert_not_called()

    second = read_manifest(environment).iloc[0]

    assert first["retrieved_at_utc"]
    assert (
        first["retrieved_at_utc"]
        == second["retrieved_at_utc"]
    )

    assert first["sha256"] == second["sha256"]


def test_manifest_checksum_mismatch_is_detected(
    environment, sample_facts
):

    environment.save(CIK, sample_facts)

    with patch.object(
        downloader.SECClient,
        "get_company_facts"
    ):

        assert downloader.download_company_facts() == 0

    path = environment.root / f"CIK{CIK}.json"

    altered = copy.deepcopy(sample_facts)

    altered["entityName"] = "Altered Company"

    path.write_text(
        json.dumps(altered),
        encoding="utf-8"
    )

    with patch.object(
        downloader.SECClient,
        "get_company_facts"
    ) as fetch:

        result = downloader.download_company_facts()

        fetch.assert_not_called()

    assert result == 1

    failure = pd.read_csv(
        environment.root / "failed_run_manifest.csv"
    )

    assert "checksum mismatch" in failure.iloc[0]["error"]
