
from datetime import date

import pandas as pd
import pytest

from src.preprocessing.scope_evidence import (
    ScopeEvidenceRegistry,
    EvidenceStatus,
    REQUIRED_COLUMNS,
)


@pytest.fixture
def evidence_row():
    return {
        "evidence_id": "EV000001",
        "cik": "0000315189",
        "concept_code": "revenue",
        "taxonomy": "us-gaap",
        "xbrl_tag": "Revenues",
        "period_start": "2014-11-01",
        "period_end": "2015-01-31",
        "accession_number": "0001104659-15-014162",
        "source_record_hash": "a" * 64,
        "evidence_filing_date": "2015-02-26",
        "evidence_url": (
            "https://www.sec.gov/Archives/edgar/data/"
            "315189/000110465915014162/"
            "a14-24632_110q.htm"
        ),
        "evidence_excerpt": "Synthetic revenue evidence",
        "verification_status": "approved",
        "reviewed_at_utc": "2026-12-15T18:30:00+00:00",
        "review_notes": "Synthetic test approval",
    }


@pytest.fixture
def observation():
    return {
        "cik": "0000315189",
        "taxonomy": "us-gaap",
        "xbrl_tag": "Revenues",
        "period_start": date(2014, 11, 1),
        "period_end": date(2015, 1, 31),
        "filing_date": date(2015, 2, 26),
        "accession_number": "0001104659-15-014162",
        "source_record_hash": "a" * 64,
    }


@pytest.fixture
def create_registry(tmp_path):
    def create(rows):
        path = tmp_path / "evidence.csv"

        pd.DataFrame(
            rows,
            columns=REQUIRED_COLUMNS,
        ).to_csv(path, index=False)

        return ScopeEvidenceRegistry(path)

    return create


@pytest.fixture
def registry(create_registry, evidence_row):
    return create_registry([evidence_row])


@pytest.mark.parametrize(
    "cutoff",
    [
        date(2015, 2, 26),
        date(2025, 12, 31),
    ],
)
def test_approved_evidence(
    registry, observation, cutoff
):
    result = registry.evaluate(
        "revenue",
        observation,
        as_of=cutoff,
    )

    assert result.status == EvidenceStatus.APPROVED
    assert result.verified
    assert result.evidence_id == "EV000001"


def test_evidence_before_filing(registry, observation):
    result = registry.evaluate(
        "revenue",
        observation,
        as_of=date(2015, 2, 25),
    )

    assert result.status == EvidenceStatus.NOT_YET_AVAILABLE
    assert not result.verified


def test_rejected_evidence(
    create_registry, evidence_row, observation
):
    evidence_row["verification_status"] = "rejected"

    registry = create_registry([evidence_row])

    result = registry.evaluate(
        "revenue",
        observation,
        as_of=date(2015, 2, 26),
    )

    assert result.status == EvidenceStatus.REJECTED
    assert not result.verified


def test_empty_registry(create_registry, observation):
    registry = create_registry([])

    result = registry.evaluate(
        "revenue",
        observation,
        as_of=date(2015, 2, 26),
    )

    assert result.status == EvidenceStatus.NOT_FOUND
    assert not result.verified


@pytest.mark.parametrize(
    "field,value",
    [
        ("cik", "0000320193"),
        ("taxonomy", "ifrs-full"),
        ("xbrl_tag", "SalesRevenueNet"),
        ("period_start", date(2014, 12, 1)),
        ("period_end", date(2015, 2, 1)),
        ("accession_number", "0001104659-15-014163"),
        ("source_record_hash", "b" * 64),
    ],
)
def test_exact_observation_matching(
    registry, observation, field, value
):
    observation[field] = value

    result = registry.evaluate(
        "revenue",
        observation,
        as_of=date(2015, 2, 26),
    )

    assert result.status == EvidenceStatus.NOT_FOUND
    assert not result.verified


def test_wrong_concept(registry, observation):
    result = registry.evaluate(
        "cost_of_revenue",
        observation,
        as_of=date(2015, 2, 26),
    )

    assert result.status == EvidenceStatus.NOT_FOUND
    assert not result.verified


def test_filing_date_mismatch(registry, observation):
    observation["filing_date"] = date(2015, 2, 27)

    with pytest.raises(ValueError):
        registry.evaluate(
            "revenue",
            observation,
            as_of=date(2015, 3, 1),
        )


def test_instant_observation(
    create_registry, evidence_row, observation
):
    evidence_row["period_start"] = ""
    evidence_row["concept_code"] = "cash_and_equivalents"
    evidence_row["xbrl_tag"] = (
        "CashAndCashEquivalentsAtCarryingValue"
    )

    observation["period_start"] = None
    observation["xbrl_tag"] = evidence_row["xbrl_tag"]

    registry = create_registry([evidence_row])

    result = registry.evaluate(
        "cash_and_equivalents",
        observation,
        as_of=date(2015, 2, 26),
    )

    assert result.verified


def test_duplicate_evidence_id(
    create_registry, evidence_row
):
    second = {
        **evidence_row,
        "source_record_hash": "b" * 64,
    }

    with pytest.raises(ValueError, match="Duplicate evidence IDs"):
        create_registry([evidence_row, second])


def test_duplicate_observation(
    create_registry, evidence_row
):
    second = {
        **evidence_row,
        "evidence_id": "EV000002",
    }

    with pytest.raises(
        ValueError,
        match="Duplicate observation evidence",
    ):
        create_registry([evidence_row, second])


@pytest.mark.parametrize(
    "field,value",
    [
        ("evidence_id", "INVALID"),
        ("cik", "315189"),
        ("cik", "0000000000"),
        ("accession_number", "invalid"),
        ("source_record_hash", "invalid"),
        ("source_record_hash", "A" * 64),
        ("verification_status", "pending"),
        ("period_start", "2015-02-01"),
        ("period_end", "invalid-date"),
        ("evidence_filing_date", "2015-01-01"),
        ("reviewed_at_utc", "2026-12-15T18:30:00"),
        ("reviewed_at_utc", "2014-01-01T00:00:00+00:00"),
        ("evidence_url", "https://example.com/filing"),
        ("evidence_url", "http://www.sec.gov/filing"),
        ("evidence_url", "https://www.sec.gov/invalid"),
        ("evidence_excerpt", ""),
        ("review_notes", "   "),
    ],
)
def test_invalid_evidence_metadata(
    create_registry, evidence_row, field, value
):
    evidence_row[field] = value

    with pytest.raises(ValueError):
        create_registry([evidence_row])


def test_invalid_registry_columns(tmp_path):
    path = tmp_path / "invalid.csv"

    pd.DataFrame(
        columns=["evidence_id", "cik"]
    ).to_csv(path, index=False)

    with pytest.raises(
        ValueError,
        match="Invalid evidence registry columns",
    ):
        ScopeEvidenceRegistry(path)
