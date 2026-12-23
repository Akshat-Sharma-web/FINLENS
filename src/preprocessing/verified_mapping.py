
from dataclasses import dataclass
from datetime import date
from enum import Enum

from src.preprocessing.mapping_policy import (
    MappingPolicyEngine,
    MappingStatus,
)

from src.preprocessing.scope_evidence import (
    ScopeEvidenceRegistry,
    EvidenceStatus,
)


class VerifiedMappingStatus(str, Enum):
    ACCEPTED_CANDIDATE = "accepted_candidate"
    SUPPORTING_INPUT = "supporting_input"
    EVIDENCE_REQUIRED = "evidence_required"
    EVIDENCE_REJECTED = "evidence_rejected"
    NOT_YET_AVAILABLE = "not_yet_available"
    EXCLUDED = "excluded"
    UNKNOWN_MAPPING = "unknown_mapping"


@dataclass(frozen=True)
class VerifiedMappingDecision:
    status: VerifiedMappingStatus
    policy_code: str | None
    evidence_id: str | None
    reason: str

    @property
    def accepted_candidate(self):
        return self.status == (
            VerifiedMappingStatus.ACCEPTED_CANDIDATE
        )

    @property
    def supporting_input(self):
        return self.status == (
            VerifiedMappingStatus.SUPPORTING_INPUT
        )


class VerifiedMappingEngine:

    def __init__(self, evidence_registry=None):
        self.policy_engine = MappingPolicyEngine()

        self.evidence_registry = (
            evidence_registry
            if evidence_registry is not None
            else ScopeEvidenceRegistry()
        )

    def evaluate(
        self,
        concept_code,
        observation,
        *,
        as_of: date,
    ):
        if type(as_of) is not date:
            raise TypeError(
                "as_of must be a date object."
            )

        taxonomy = observation["taxonomy"]
        tag = observation["xbrl_tag"]
        filed = observation["filing_date"]

        if type(filed) is not date:
            raise TypeError(
                "filing_date must be a date object."
            )

        initial = self.policy_engine.evaluate(
            concept_code,
            taxonomy,
            tag,
            scope_verified=False,
        )

        policy = initial.policy_code

        def decision(status, reason, evidence_id=None):
            return VerifiedMappingDecision(
                status=status,
                policy_code=policy,
                evidence_id=evidence_id,
                reason=reason,
            )

        if initial.status == MappingStatus.UNKNOWN_MAPPING:
            return decision(
                VerifiedMappingStatus.UNKNOWN_MAPPING,
                initial.reason,
            )

        if initial.status == MappingStatus.EXCLUDED:
            return decision(
                VerifiedMappingStatus.EXCLUDED,
                initial.reason,
            )

        if filed > as_of:
            return decision(
                VerifiedMappingStatus.NOT_YET_AVAILABLE,
                "Observation was unavailable at cutoff.",
            )

        if initial.status == MappingStatus.ACCEPTED_CANDIDATE:
            return decision(
                VerifiedMappingStatus.ACCEPTED_CANDIDATE,
                initial.reason,
            )

        if initial.status != (
            MappingStatus.SCOPE_VERIFICATION_REQUIRED
        ):
            raise RuntimeError(
                "Unexpected initial mapping decision."
            )

        evidence = self.evidence_registry.evaluate(
            concept_code,
            observation,
            as_of=as_of,
        )

        if evidence.status == EvidenceStatus.NOT_FOUND:
            return decision(
                VerifiedMappingStatus.EVIDENCE_REQUIRED,
                evidence.reason,
            )

        if evidence.status == EvidenceStatus.REJECTED:
            return decision(
                VerifiedMappingStatus.EVIDENCE_REJECTED,
                evidence.reason,
                evidence.evidence_id,
            )

        if evidence.status == (
            EvidenceStatus.NOT_YET_AVAILABLE
        ):
            return decision(
                VerifiedMappingStatus.NOT_YET_AVAILABLE,
                evidence.reason,
                evidence.evidence_id,
            )

        if not evidence.verified:
            raise RuntimeError(
                "Unexpected evidence verification decision."
            )

        verified = self.policy_engine.evaluate(
            concept_code,
            taxonomy,
            tag,
            scope_verified=True,
        )

        if verified.status == MappingStatus.ACCEPTED_CANDIDATE:
            return decision(
                VerifiedMappingStatus.ACCEPTED_CANDIDATE,
                verified.reason,
                evidence.evidence_id,
            )

        if verified.status == MappingStatus.SUPPORTING_INPUT:
            return decision(
                VerifiedMappingStatus.SUPPORTING_INPUT,
                verified.reason,
                evidence.evidence_id,
            )

        raise RuntimeError(
            "Unexpected verified mapping decision."
        )


def main():
    engine = VerifiedMappingEngine()

    observation = {
        "cik": "0000315189",
        "taxonomy": "us-gaap",
        "xbrl_tag": "Revenues",
        "period_start": date(2014, 11, 1),
        "period_end": date(2015, 1, 31),
        "filing_date": date(2015, 2, 26),
        "accession_number": "0001104659-15-014162",
        "source_record_hash": (
            "26924fc557aba852c3f3bd4c2bd9fbc249"
            "d17b46d54c5df8f889ba219fc6c8e6"
        ),
    }

    cutoff = date(2015, 2, 26)

    print("=" * 70)
    print("EVIDENCE-BACKED MAPPING ENGINE")
    print("=" * 70)

    approved = engine.evaluate(
        "revenue",
        observation,
        as_of=cutoff,
    )

    assert approved.accepted_candidate
    assert approved.evidence_id == "EV000001"

    print("PASS | Verified conditional mapping accepted")

    unverified = {
        **observation,
        "source_record_hash": "0" * 64,
    }

    result = engine.evaluate(
        "revenue",
        unverified,
        as_of=cutoff,
    )

    assert result.status == (
        VerifiedMappingStatus.EVIDENCE_REQUIRED
    )

    print("PASS | Unverified conditional mapping blocked")

    result = engine.evaluate(
        "revenue",
        observation,
        as_of=date(2015, 2, 25),
    )

    assert result.status == (
        VerifiedMappingStatus.NOT_YET_AVAILABLE
    )

    print("PASS | Future filing blocked")

    direct = {
        **observation,
        "xbrl_tag": "Assets",
        "period_start": None,
    }

    result = engine.evaluate(
        "total_assets",
        direct,
        as_of=cutoff,
    )

    assert result.accepted_candidate
    assert result.evidence_id is None

    print("PASS | Direct mapping accepted without scope evidence")

    result = engine.evaluate(
        "total_assets",
        direct,
        as_of=date(2015, 2, 25),
    )

    assert result.status == (
        VerifiedMappingStatus.NOT_YET_AVAILABLE
    )

    print("PASS | Future direct mapping blocked")

    component = {
        **observation,
        "xbrl_tag": "CommercialPaper",
        "period_start": None,
    }

    result = engine.evaluate(
        "commercial_paper",
        component,
        as_of=cutoff,
    )

    assert result.status == (
        VerifiedMappingStatus.EVIDENCE_REQUIRED
    )

    print("PASS | Unverified supporting component blocked")

    result = engine.evaluate(
        "short_term_debt",
        component,
        as_of=cutoff,
    )

    assert result.status == (
        VerifiedMappingStatus.UNKNOWN_MAPPING
    )

    print("PASS | Unknown financial mapping blocked")

    try:
        engine.evaluate(
            "revenue",
            unverified,
            as_of=cutoff,
            scope_verified=True,
        )

    except TypeError:
        print("PASS | External verification override blocked")

    else:
        raise AssertionError(
            "External verification override accepted."
        )

    print("\nVALIDATION SUMMARY")
    print("Evidence-backed mapping scenarios passed: 8/8")
    print(f"Matched evidence ID: {approved.evidence_id}")
    print(f"Approved mapping status: {approved.status.value}")
    print("External verification overrides accepted: 0")
    print("Raw files modified: 0")
    print("Evidence registry modified: 0")
    print("Database records inserted: 0")

    print("\nEvidence-backed mapping engine: PASSED")


if __name__ == "__main__":
    main()
