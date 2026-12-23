
import pandas as pd
import pytest

from src.preprocessing.mapping_policy import (
    MappingPolicyEngine,
    MappingStatus,
)


@pytest.fixture
def engine():
    return MappingPolicyEngine()


@pytest.fixture
def configuration():
    mappings = pd.DataFrame([
        {
            "concept_code": "total_assets",
            "taxonomy": "us-gaap",
            "xbrl_tag": "Assets",
        }
    ])

    policies = pd.DataFrame([
        {
            "policy_code": code,
            "automatic_selection": automatic,
            "requires_scope_verification": verification,
        }
        for code, automatic, verification in [
            ("direct", True, False),
            ("conditional", False, True),
            ("component", False, True),
            ("excluded", False, False),
        ]
    ])

    assignments = mappings.copy()
    assignments["policy_code"] = "direct"
    assignments["policy_reason"] = "Test mapping"

    return mappings, policies, assignments


@pytest.mark.parametrize("verified", [False, True])
def test_direct_mapping(engine, verified):
    decision = engine.evaluate(
        "total_assets",
        "us-gaap",
        "Assets",
        scope_verified=verified,
    )

    assert decision.status == MappingStatus.ACCEPTED_CANDIDATE
    assert decision.accepted_candidate
    assert not decision.supporting_input


def test_unverified_conditional_mapping(engine):
    decision = engine.evaluate(
        "revenue", "us-gaap", "Revenues"
    )

    assert decision.status == (
        MappingStatus.SCOPE_VERIFICATION_REQUIRED
    )
    assert not decision.accepted_candidate


def test_verified_conditional_mapping(engine):
    decision = engine.evaluate(
        "revenue",
        "us-gaap",
        "Revenues",
        scope_verified=True,
    )

    assert decision.accepted_candidate


def test_unverified_component(engine):
    decision = engine.evaluate(
        "commercial_paper",
        "us-gaap",
        "CommercialPaper",
    )

    assert decision.status == (
        MappingStatus.SCOPE_VERIFICATION_REQUIRED
    )
    assert not decision.supporting_input


def test_verified_component(engine):
    decision = engine.evaluate(
        "commercial_paper",
        "us-gaap",
        "CommercialPaper",
        scope_verified=True,
    )

    assert decision.status == MappingStatus.SUPPORTING_INPUT
    assert decision.supporting_input
    assert not decision.accepted_candidate


@pytest.mark.parametrize("verified", [False, True])
def test_unknown_mapping(engine, verified):
    decision = engine.evaluate(
        "short_term_debt",
        "us-gaap",
        "CommercialPaper",
        scope_verified=verified,
    )

    assert decision.status == MappingStatus.UNKNOWN_MAPPING
    assert not decision.accepted_candidate


def test_unknown_taxonomy(engine):
    decision = engine.evaluate(
        "total_assets",
        "unknown-taxonomy",
        "Assets",
    )

    assert decision.status == MappingStatus.UNKNOWN_MAPPING


@pytest.mark.parametrize("verified", [False, True])
def test_excluded_mapping(engine, verified):
    key = ("test_concept", "us-gaap", "TestTag")

    engine.assignments[key] = {
        "policy_code": "excluded",
        "policy_reason": "Prohibited test mapping",
    }

    decision = engine.evaluate(
        *key,
        scope_verified=verified,
    )

    assert decision.status == MappingStatus.EXCLUDED
    assert not decision.accepted_candidate
    assert not decision.supporting_input


@pytest.mark.parametrize(
    "invalid_value",
    ["true", "false", 1, 0, None],
)
def test_invalid_verification_flag(engine, invalid_value):
    with pytest.raises(TypeError):
        engine.evaluate(
            "revenue",
            "us-gaap",
            "Revenues",
            scope_verified=invalid_value,
        )


def test_valid_configuration(configuration):
    MappingPolicyEngine._validate_configuration(
        *configuration
    )


def test_duplicate_mappings(configuration):
    mappings, policies, assignments = configuration

    mappings = pd.concat(
        [mappings, mappings],
        ignore_index=True,
    )

    with pytest.raises(ValueError, match="Duplicate mapping"):
        MappingPolicyEngine._validate_configuration(
            mappings, policies, assignments
        )


def test_duplicate_assignments(configuration):
    mappings, policies, assignments = configuration

    assignments = pd.concat(
        [assignments, assignments],
        ignore_index=True,
    )

    with pytest.raises(ValueError, match="Duplicate assignment"):
        MappingPolicyEngine._validate_configuration(
            mappings, policies, assignments
        )


def test_duplicate_policies(configuration):
    mappings, policies, assignments = configuration

    policies = pd.concat(
        [policies, policies],
        ignore_index=True,
    )

    with pytest.raises(ValueError, match="Duplicate policy"):
        MappingPolicyEngine._validate_configuration(
            mappings, policies, assignments
        )


def test_assignment_key_mismatch(configuration):
    mappings, policies, assignments = configuration

    assignments.loc[0, "xbrl_tag"] = "DifferentTag"

    with pytest.raises(ValueError, match="keys do not match"):
        MappingPolicyEngine._validate_configuration(
            mappings, policies, assignments
        )


def test_unknown_policy(configuration):
    mappings, policies, assignments = configuration

    assignments.loc[0, "policy_code"] = "unrecognized"

    with pytest.raises(ValueError, match="Unknown assigned policy"):
        MappingPolicyEngine._validate_configuration(
            mappings, policies, assignments
        )


def test_modified_policy_definition(configuration):
    mappings, policies, assignments = configuration

    policies.loc[
        policies["policy_code"] == "conditional",
        "automatic_selection",
    ] = True

    with pytest.raises(ValueError, match="Policy definitions differ"):
        MappingPolicyEngine._validate_configuration(
            mappings, policies, assignments
        )


def test_empty_configuration(configuration):
    mappings, policies, assignments = configuration

    with pytest.raises(ValueError, match="cannot be empty"):
        MappingPolicyEngine._validate_configuration(
            mappings.iloc[0:0],
            policies,
            assignments,
        )


def test_empty_assignment_field(configuration):
    mappings, policies, assignments = configuration

    assignments.loc[0, "policy_reason"] = ""

    with pytest.raises(ValueError, match="empty fields"):
        MappingPolicyEngine._validate_configuration(
            mappings, policies, assignments
        )


def test_invalid_policy_boolean(configuration):
    mappings, policies, assignments = configuration

    policies["automatic_selection"] = (
        policies["automatic_selection"].astype(object)
    )

    policies.loc[0, "automatic_selection"] = "true"

    with pytest.raises(ValueError, match="Invalid automatic"):
        MappingPolicyEngine._validate_configuration(
            mappings, policies, assignments
        )
