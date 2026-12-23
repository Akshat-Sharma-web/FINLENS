
from datetime import date, datetime

import pandas as pd
import pytest

from src.preprocessing.scope_evidence import (
    ScopeEvidenceRegistry,
    REQUIRED_COLUMNS,
)

from src.preprocessing.verified_mapping import (
    VerifiedMappingEngine,
    VerifiedMappingStatus,
)


CUTOFF = date(2015, 2, 26)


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
            "synthetic.htm"
        ),
        "evidence_excerpt": "Synthetic financial evidence",
        "verification_status": "approved",
        "reviewed_at_utc": "2026-12-15T18:30:00+00:00",
        "review_notes": "Synthetic integration test",
    }


@pytest.fixture
def create_engine(tmp_path):
    def create(rows):
        path = tmp_path / "evidence.csv"

        pd.DataFrame(
            rows,
            columns=REQUIRED_COLUMNS,
        ).to_csv(path, index=False)

        registry = ScopeEvidenceRegistry(path)

        return VerifiedMappingEngine(
            evidence_registry=registry
        )

    return create


@pytest.fixture
def engine(create_engine, evidence_row):
    return create_engine([evidence_row])


def test_verified_conditional_mapping(engine, observation):
    result = engine.evaluate(
        "revenue",
        observation,
        as_of=CUTOFF,
    )

    assert result.accepted_candidate
    assert result.policy_code == "conditional"
    assert result.evidence_id == "EV000001"
    assert not result.supporting_input


def test_missing_evidence(create_engine, observation):
    engine = create_engine([])

    result = engine.evaluate(
        "revenue",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.EVIDENCE_REQUIRED
    )

    assert not result.accepted_candidate
    assert result.evidence_id is None


def test_rejected_evidence(
    create_engine, evidence_row, observation
):
    evidence_row["verification_status"] = "rejected"

    engine = create_engine([evidence_row])

    result = engine.evaluate(
        "revenue",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.EVIDENCE_REJECTED
    )

    assert result.evidence_id == "EV000001"
    assert not result.accepted_candidate


@pytest.mark.parametrize(
    "field,value",
    [
        ("cik", "0000320193"),
        ("period_start", date(2014, 12, 1)),
        ("period_end", date(2015, 2, 1)),
        ("accession_number", "0001104659-15-014163"),
        ("source_record_hash", "b" * 64),
    ],
)
def test_evidence_reuse_blocked(
    engine, observation, field, value
):
    observation[field] = value

    result = engine.evaluate(
        "revenue",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.EVIDENCE_REQUIRED
    )


def test_future_conditional_observation(
    engine, observation
):
    result = engine.evaluate(
        "revenue",
        observation,
        as_of=date(2015, 2, 25),
    )

    assert result.status == (
        VerifiedMappingStatus.NOT_YET_AVAILABLE
    )


def test_direct_mapping(create_engine, observation):
    engine = create_engine([])

    observation["xbrl_tag"] = "Assets"
    observation["period_start"] = None

    result = engine.evaluate(
        "total_assets",
        observation,
        as_of=CUTOFF,
    )

    assert result.accepted_candidate
    assert result.policy_code == "direct"
    assert result.evidence_id is None


def test_future_direct_mapping(engine, observation):
    observation["xbrl_tag"] = "Assets"
    observation["period_start"] = None

    result = engine.evaluate(
        "total_assets",
        observation,
        as_of=date(2015, 2, 25),
    )

    assert result.status == (
        VerifiedMappingStatus.NOT_YET_AVAILABLE
    )


def test_unverified_component(engine, observation):
    observation["xbrl_tag"] = "CommercialPaper"
    observation["period_start"] = None

    result = engine.evaluate(
        "commercial_paper",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.EVIDENCE_REQUIRED
    )

    assert not result.supporting_input


def test_verified_component(
    create_engine, evidence_row, observation
):
    evidence_row["concept_code"] = "commercial_paper"
    evidence_row["xbrl_tag"] = "CommercialPaper"
    evidence_row["period_start"] = ""

    observation["xbrl_tag"] = "CommercialPaper"
    observation["period_start"] = None

    engine = create_engine([evidence_row])

    result = engine.evaluate(
        "commercial_paper",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.SUPPORTING_INPUT
    )

    assert result.supporting_input
    assert not result.accepted_candidate
    assert result.policy_code == "component"
    assert result.evidence_id == "EV000001"


def test_rejected_component(
    create_engine, evidence_row, observation
):
    evidence_row["concept_code"] = "commercial_paper"
    evidence_row["xbrl_tag"] = "CommercialPaper"
    evidence_row["period_start"] = ""
    evidence_row["verification_status"] = "rejected"

    observation["xbrl_tag"] = "CommercialPaper"
    observation["period_start"] = None

    engine = create_engine([evidence_row])

    result = engine.evaluate(
        "commercial_paper",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.EVIDENCE_REJECTED
    )

    assert not result.supporting_input


def test_component_cannot_replace_total_debt(
    engine, observation
):
    observation["xbrl_tag"] = "CommercialPaper"
    observation["period_start"] = None

    result = engine.evaluate(
        "short_term_debt",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.UNKNOWN_MAPPING
    )


def test_unknown_taxonomy(engine, observation):
    observation["taxonomy"] = "ifrs-full"

    result = engine.evaluate(
        "revenue",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.UNKNOWN_MAPPING
    )


def test_unknown_concept(engine, observation):
    result = engine.evaluate(
        "unknown_concept",
        observation,
        as_of=CUTOFF,
    )

    assert result.status == (
        VerifiedMappingStatus.UNKNOWN_MAPPING
    )


@pytest.mark.parametrize(
    "override", [True, False, "true", 1]
)
def test_external_verification_override(
    engine, observation, override
):
    with pytest.raises(TypeError):
        engine.evaluate(
            "revenue",
            observation,
            as_of=CUTOFF,
            scope_verified=override,
        )


@pytest.mark.parametrize(
    "invalid_cutoff",
    [
        "2015-02-26",
        None,
        20150226,
        datetime(2015, 2, 26),
    ],
)
def test_invalid_cutoff(
    engine, observation, invalid_cutoff
):
    with pytest.raises(TypeError):
        engine.evaluate(
            "revenue",
            observation,
            as_of=invalid_cutoff,
        )


@pytest.mark.parametrize(
    "invalid_date",
    [
        "2015-02-26",
        None,
        datetime(2015, 2, 26),
    ],
)
def test_invalid_filing_date(
    engine, observation, invalid_date
):
    observation["filing_date"] = invalid_date

    with pytest.raises(TypeError):
        engine.evaluate(
            "revenue",
            observation,
            as_of=CUTOFF,
        )


def test_evidence_filing_date_mismatch(
    engine, observation
):
    observation["filing_date"] = date(2015, 2, 27)

    with pytest.raises(
        ValueError,
        match="filing dates differ",
    ):
        engine.evaluate(
            "revenue",
            observation,
            as_of=date(2015, 3, 1),
        )
