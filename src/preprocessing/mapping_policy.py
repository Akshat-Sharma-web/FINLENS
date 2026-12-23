
from dataclasses import dataclass
from enum import Enum

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


CONFIG_DIR = PROJECT_ROOT / "config"

MAPPING_PATH = CONFIG_DIR / "concept_mappings.csv"
POLICY_PATH = CONFIG_DIR / "mapping_policies.csv"
ASSIGNMENT_PATH = CONFIG_DIR / "mapping_policy_assignments.csv"

KEY_COLUMNS = [
    "concept_code",
    "taxonomy",
    "xbrl_tag",
]

EXPECTED_POLICIES = {
    "direct": (True, False),
    "conditional": (False, True),
    "component": (False, True),
    "excluded": (False, False),
}


class MappingStatus(str, Enum):
    ACCEPTED_CANDIDATE = "accepted_candidate"
    SUPPORTING_INPUT = "supporting_input"
    SCOPE_VERIFICATION_REQUIRED = "scope_verification_required"
    EXCLUDED = "excluded"
    UNKNOWN_MAPPING = "unknown_mapping"


@dataclass(frozen=True)
class MappingDecision:
    status: MappingStatus
    policy_code: str
    reason: str

    @property
    def accepted_candidate(self) -> bool:
        return self.status == MappingStatus.ACCEPTED_CANDIDATE

    @property
    def supporting_input(self) -> bool:
        return self.status == MappingStatus.SUPPORTING_INPUT


class MappingPolicyEngine:

    def __init__(self):
        mappings = pd.read_csv(
            MAPPING_PATH,
            keep_default_na=False,
        )

        policies = pd.read_csv(
            POLICY_PATH,
            keep_default_na=False,
        )

        assignments = pd.read_csv(
            ASSIGNMENT_PATH,
            keep_default_na=False,
        )

        self._validate_configuration(
            mappings,
            policies,
            assignments,
        )

        self.assignments = {
            (
                row["concept_code"],
                row["taxonomy"],
                row["xbrl_tag"],
            ): row
            for row in assignments.to_dict("records")
        }

    @staticmethod
    def _validate_configuration(
        mappings,
        policies,
        assignments,
    ):
        for name, frame in [
            ("Mappings", mappings),
            ("Policies", policies),
            ("Assignments", assignments),
        ]:
            if frame.empty:
                raise ValueError(f"{name} cannot be empty.")

            if frame.eq("").any().any():
                raise ValueError(f"{name} contain empty fields.")

        if mappings.duplicated(KEY_COLUMNS).any():
            raise ValueError("Duplicate mapping keys.")

        if assignments.duplicated(KEY_COLUMNS).any():
            raise ValueError("Duplicate assignment keys.")

        if policies["policy_code"].duplicated().any():
            raise ValueError("Duplicate policy codes.")

        mapping_keys = set(
            mappings[KEY_COLUMNS].itertuples(
                index=False,
                name=None,
            )
        )

        assignment_keys = set(
            assignments[KEY_COLUMNS].itertuples(
                index=False,
                name=None,
            )
        )

        if mapping_keys != assignment_keys:
            raise ValueError(
                "Mapping and policy assignment keys do not match."
            )

        actual_policies = {}

        for row in policies.to_dict("records"):
            automatic = row["automatic_selection"]
            verification = row["requires_scope_verification"]

            if not isinstance(automatic, bool):
                raise ValueError("Invalid automatic selection flag.")

            if not isinstance(verification, bool):
                raise ValueError("Invalid scope verification flag.")

            actual_policies[row["policy_code"]] = (
                automatic,
                verification,
            )

        if actual_policies != EXPECTED_POLICIES:
            raise ValueError(
                "Policy definitions differ from enforcement rules."
            )

        if not assignments["policy_code"].isin(
            EXPECTED_POLICIES
        ).all():
            raise ValueError("Unknown assigned policy.")

    def evaluate(
        self,
        concept_code: str,
        taxonomy: str,
        xbrl_tag: str,
        *,
        scope_verified: bool = False,
    ) -> MappingDecision:

        if not isinstance(scope_verified, bool):
            raise TypeError("scope_verified must be a boolean.")

        key = (
            concept_code,
            taxonomy,
            xbrl_tag,
        )

        assignment = self.assignments.get(key)

        if assignment is None:
            return MappingDecision(
                MappingStatus.UNKNOWN_MAPPING,
                "unknown",
                "Mapping is not configured.",
            )

        policy = assignment["policy_code"]
        reason = assignment["policy_reason"]

        if policy == "excluded":
            return MappingDecision(
                MappingStatus.EXCLUDED,
                policy,
                reason,
            )

        if policy == "direct":
            return MappingDecision(
                MappingStatus.ACCEPTED_CANDIDATE,
                policy,
                reason,
            )

        if not scope_verified:
            return MappingDecision(
                MappingStatus.SCOPE_VERIFICATION_REQUIRED,
                policy,
                reason,
            )

        if policy == "conditional":
            return MappingDecision(
                MappingStatus.ACCEPTED_CANDIDATE,
                policy,
                reason,
            )

        if policy == "component":
            return MappingDecision(
                MappingStatus.SUPPORTING_INPUT,
                policy,
                reason,
            )

        return MappingDecision(
            MappingStatus.EXCLUDED,
            policy,
            "Unsupported policy blocked by default.",
        )


def main():
    engine = MappingPolicyEngine()

    scenarios = [
        (
            "Direct mapping",
            "total_assets",
            "us-gaap",
            "Assets",
            False,
            MappingStatus.ACCEPTED_CANDIDATE,
        ),
        (
            "Unverified conditional mapping",
            "revenue",
            "us-gaap",
            "Revenues",
            False,
            MappingStatus.SCOPE_VERIFICATION_REQUIRED,
        ),
        (
            "Verified conditional mapping",
            "revenue",
            "us-gaap",
            "Revenues",
            True,
            MappingStatus.ACCEPTED_CANDIDATE,
        ),
        (
            "Unverified supporting component",
            "commercial_paper",
            "us-gaap",
            "CommercialPaper",
            False,
            MappingStatus.SCOPE_VERIFICATION_REQUIRED,
        ),
        (
            "Verified supporting component",
            "commercial_paper",
            "us-gaap",
            "CommercialPaper",
            True,
            MappingStatus.SUPPORTING_INPUT,
        ),
        (
            "Unknown mapping",
            "short_term_debt",
            "us-gaap",
            "CommercialPaper",
            False,
            MappingStatus.UNKNOWN_MAPPING,
        ),
        (
            "Unknown mapping with verification",
            "short_term_debt",
            "us-gaap",
            "CommercialPaper",
            True,
            MappingStatus.UNKNOWN_MAPPING,
        ),
    ]

    print("=" * 70)
    print("MAPPING POLICY ENFORCEMENT")
    print("=" * 70)

    passed = 0

    for (
        name,
        concept,
        taxonomy,
        tag,
        verified,
        expected,
    ) in scenarios:

        decision = engine.evaluate(
            concept,
            taxonomy,
            tag,
            scope_verified=verified,
        )

        if decision.status != expected:
            raise AssertionError(
                f"{name}: expected {expected.value}, "
                f"received {decision.status.value}"
            )

        passed += 1

        print(
            f"PASS | {name} | {decision.status.value}"
        )

    print("\nVALIDATION SUMMARY")
    print(f"Loaded mappings: {len(engine.assignments)}")
    print(f"Scenarios passed: {passed}/{len(scenarios)}")
    print("Raw files modified: 0")
    print("Database records inserted: 0")
    print("\nMapping policy enforcement: PASSED")


if __name__ == "__main__":
    main()
