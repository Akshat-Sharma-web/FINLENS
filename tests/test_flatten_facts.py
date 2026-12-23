
"""Tests for FINLENS XBRL extraction and validation."""

import hashlib
import json

from datetime import date
from decimal import Decimal

import pytest

from src.preprocessing import flatten_facts as ff


@pytest.fixture
def sample_company(tmp_path, monkeypatch):
    """Create an isolated SEC CompanyFacts test dataset."""

    monkeypatch.setattr(ff, "RAW_DIR", tmp_path)

    observation = {
        "start": "2024-01-01",
        "end": "2024-03-31",
        "val": 125000000,
        "accn": "0000320193-24-000001",
        "fy": 2024,
        "fp": "Q1",
        "form": "10-Q",
        "filed": "2024-05-01"
    }

    payload = {
        "cik": 320193,
        "facts": {
            "us-gaap": {
                "Revenue": {
                    "units": {
                        "USD": [observation]
                    }
                }
            }
        }
    }

    path = tmp_path / "CIK0000320193.json"

    manifest = {
        "ticker": "AAPL",
        "cik": "0000320193",
        "raw_observations": "1",
        "status": "SUCCESS"
    }

    def write_payload():
        content = ff.canonical_json(payload).encode("utf-8")

        path.write_bytes(content)

        manifest["sha256"] = hashlib.sha256(
            content
        ).hexdigest()

    write_payload()

    return payload, observation, manifest, path, write_payload


def test_sha256():
    assert ff.calculate_sha256(b"hello") == (
        "2cf24dba5fb0a30e26e83b2ac5b9e29e"
        "1b161e5c1fa7425e73043362938b9824"
    )


def test_canonical_json_key_order():
    first = {"b": 2, "a": 1}
    second = {"a": 1, "b": 2}

    assert ff.canonical_json(first) == ff.canonical_json(second)


def test_canonical_json_decimal_precision():
    value = Decimal("123.1234567890123456789")

    encoded = ff.canonical_json({"val": value})

    decoded = json.loads(
        encoded,
        parse_float=Decimal
    )

    assert decoded["val"] == value


def test_non_finite_decimal():
    with pytest.raises(ValueError):
        ff.canonical_json(Decimal("NaN"))


def test_parse_valid_date():
    assert ff.parse_date("2024-03-31") == date(
        2024, 3, 31
    )


def test_parse_optional_date():
    assert ff.parse_date(None) is None


def test_parse_required_date():
    with pytest.raises(ValueError):
        ff.parse_date(None, required=True)


def test_parse_invalid_date():
    with pytest.raises(ValueError):
        ff.parse_date("2024-02-30")


def test_flatten_valid_company(sample_company):
    _, _, manifest, _, _ = sample_company

    records = ff.flatten_company(manifest)

    assert len(records) == 1

    record = records[0]

    assert record["ticker"] == "AAPL"
    assert record["cik"] == "0000320193"
    assert record["taxonomy"] == "us-gaap"
    assert record["xbrl_tag"] == "Revenue"
    assert record["unit"] == "USD"
    assert record["reported_value"] == Decimal("125000000")
    assert record["period_end"] == date(2024, 3, 31)
    assert record["form_type"] == "10-Q"


def test_source_hash_integrity(sample_company):
    _, _, manifest, _, _ = sample_company

    record = ff.flatten_company(manifest)[0]

    assert record["source_file_hash"] == manifest["sha256"]

    expected_hash = hashlib.sha256(
        record["source_record"].encode("utf-8")
    ).hexdigest()

    assert record["source_record_hash"] == expected_hash


def test_checksum_mismatch(sample_company):
    _, _, manifest, path, _ = sample_company

    path.write_text("corrupted content", encoding="utf-8")

    with pytest.raises(ValueError, match="checksum mismatch"):
        ff.flatten_company(manifest)


def test_cik_mismatch(sample_company):
    payload, _, manifest, _, write = sample_company

    payload["cik"] = 123456

    write()

    with pytest.raises(ValueError, match="CIK mismatch"):
        ff.flatten_company(manifest)


def test_observation_count_mismatch(sample_company):
    _, _, manifest, _, _ = sample_company

    manifest["raw_observations"] = "2"

    with pytest.raises(ValueError, match="expected 2 records"):
        ff.flatten_company(manifest)


@pytest.mark.parametrize(
    "field",
    ["val", "end", "accn", "form", "filed"]
)
def test_missing_required_field(sample_company, field):
    _, observation, manifest, _, write = sample_company

    del observation[field]

    write()

    with pytest.raises(ValueError, match="Missing fields"):
        ff.flatten_company(manifest)


def test_missing_period_start_allowed(sample_company):
    _, observation, manifest, _, write = sample_company

    del observation["start"]

    write()

    record = ff.flatten_company(manifest)[0]

    assert record["period_start"] is None


@pytest.mark.parametrize("value", [True, "125000000", []])
def test_invalid_numeric_value(sample_company, value):
    _, observation, manifest, _, write = sample_company

    observation["val"] = value

    write()

    with pytest.raises(ValueError, match="Invalid numeric"):
        ff.flatten_company(manifest)


def test_financial_decimal_precision(sample_company):
    _, observation, manifest, _, write = sample_company

    observation["val"] = Decimal(
        "123456789.123456789"
    )

    write()

    record = ff.flatten_company(manifest)[0]

    assert record["reported_value"] == Decimal(
        "123456789.123456789"
    )


def test_amended_filing_preserved(sample_company):
    _, observation, manifest, _, write = sample_company

    observation["form"] = "10-K/A"

    write()

    record = ff.flatten_company(manifest)[0]

    assert record["form_type"] == "10-K/A"


def test_early_filing_preserved(sample_company):
    _, observation, manifest, _, write = sample_company

    observation["filed"] = "2024-03-01"

    write()

    record = ff.flatten_company(manifest)[0]

    assert record["filing_date"] < record["period_end"]


def test_optional_metadata_missing(sample_company):
    _, observation, manifest, _, write = sample_company

    del observation["fy"]
    del observation["fp"]

    write()

    record = ff.flatten_company(manifest)[0]

    assert record["reported_fiscal_year"] is None
    assert record["reported_fiscal_period"] is None
    assert record["frame"] is None


def test_negative_financial_value(sample_company):
    _, observation, manifest, _, write = sample_company

    observation["val"] = -25000000

    write()

    record = ff.flatten_company(manifest)[0]

    assert record["reported_value"] == Decimal("-25000000")
