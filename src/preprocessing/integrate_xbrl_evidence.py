
import hashlib

from datetime import date
from collections import Counter

from src.ingestion.filing_archive import (
    FilingArchiveClient,
)

from src.ingestion.xbrl_package import (
    XBRLPackage,
)

from src.preprocessing.xbrl_context import (
    XBRLContextEngine,
)

from src.preprocessing.xbrl_units import (
    XBRLUnitEngine,
)

from src.preprocessing.xbrl_facts import (
    XBRLFactEngine,
    MatchStatus,
)

from src.preprocessing.flatten_facts import (
    flatten_dataset,
)

from src.preprocessing.scope_evidence import (
    ScopeEvidenceRegistry,
    EvidenceStatus,
)

from src.preprocessing.verified_mapping import (
    VerifiedMappingEngine,
    VerifiedMappingStatus,
)

from src.preprocessing.validate_mapping_coverage import (
    load_configuration,
)


CIK = "0000315189"
ACCESSION = "0001104659-15-014162"
CONCEPT = "revenue"

TARGET_HASH = (
    "26924fc557aba852c3f3bd4c2bd9fbc249"
    "d17b46d54c5df8f889ba219fc6c8e6"
)


def main():

    observations = []

    for company, records in flatten_dataset():

        if company["cik"] != CIK:
            continue

        observations.extend(
            record
            for record in records
            if record["accession_number"] == ACCESSION
        )

    targets = [
        observation
        for observation in observations
        if observation["source_record_hash"]
        == TARGET_HASH
    ]

    if len(targets) != 1:
        raise ValueError(
            "Expected exactly one target observation."
        )

    target = targets[0]

    calculated_hash = hashlib.sha256(
        target["source_record"].encode("utf-8")
    ).hexdigest()

    if calculated_hash != TARGET_HASH:
        raise ValueError(
            "Source record integrity verification failed."
        )

    registry = ScopeEvidenceRegistry()

    mapping_engine = VerifiedMappingEngine(
        evidence_registry=registry
    )

    _, _, lookup = load_configuration()

    with FilingArchiveClient() as client:

        path, metadata = client.get_xbrl_package(
            CIK,
            ACCESSION,
        )

        package = XBRLPackage(
            path,
            expected_sha256=metadata["sha256"],
        )

        candidates = package.find_documents(
            "xml_candidate"
        )

        if len(candidates) != 1:
            raise ValueError(
                "Expected one XML instance candidate."
            )

        document = candidates[0]

        context_engine = XBRLContextEngine(
            package.read_document(document.filename)
        )

        unit_engine = XBRLUnitEngine(
            context_engine
        )

        fact_engine = XBRLFactEngine(
            context_engine,
            unit_engine,
            cik=CIK,
            accession_number=ACCESSION,
            document_sha256=document.sha256,
        )

        match = fact_engine.match_observation(
            target
        )

        if match.status != MatchStatus.EXACT_MATCH:
            raise ValueError(
                "Original XBRL fact verification failed."
            )

        evidence = registry.evaluate(
            CONCEPT,
            target,
            as_of=target["filing_date"],
        )

        if evidence.status != EvidenceStatus.APPROVED:
            raise ValueError(
                "Existing accounting evidence not approved."
            )

        decision = mapping_engine.evaluate(
            CONCEPT,
            target,
            as_of=target["filing_date"],
        )

        if (
            decision.status
            != VerifiedMappingStatus.ACCEPTED_CANDIDATE
        ):
            raise ValueError(
                "Evidence-backed mapping failed."
            )

        fact = match.matches[0]

        print("=" * 70)
        print("INTEGRATED XBRL EVIDENCE VERIFICATION")
        print("=" * 70)

        print(f"Company CIK: {CIK}")
        print(f"Accession: {ACCESSION}")
        print(f"Standardized concept: {CONCEPT}")

        print("\nSOURCE INTEGRITY")
        print(f"Source record SHA-256: {calculated_hash}")
        print(f"Package SHA-256: {package.package_sha256}")
        print(f"Document SHA-256: {document.sha256}")

        print("\nORIGINAL XBRL FACT")
        print(f"Tag: {fact.xbrl_tag}")
        print(f"Value: {fact.value}")
        print(f"Unit: {fact.canonical_unit}")
        print(f"Context: {fact.context.context_id}")
        print(f"Period start: {fact.context.period_start}")
        print(f"Period end: {fact.context.period_end}")
        print(f"Dimensions: {len(fact.context.dimensions)}")
        print(f"Match status: {match.status.value}")

        print("\nACCOUNTING EVIDENCE")
        print(f"Evidence ID: {evidence.evidence_id}")
        print(f"Evidence status: {evidence.status.value}")
        print(f"Mapping policy: {decision.policy_code}")
        print(f"Mapping status: {decision.status.value}")

        print("\nPOINT-IN-TIME AVAILABILITY")

        early_decision = mapping_engine.evaluate(
            CONCEPT,
            target,
            as_of=date(2015, 2, 25),
        )

        available_decision = mapping_engine.evaluate(
            CONCEPT,
            target,
            as_of=date(2015, 2, 26),
        )

        print(
            "2015-02-25: "
            f"{early_decision.status.value}"
        )

        print(
            "2015-02-26: "
            f"{available_decision.status.value}"
        )

        assert (
            early_decision.status
            == VerifiedMappingStatus.NOT_YET_AVAILABLE
        )

        assert (
            available_decision.status
            == VerifiedMappingStatus.ACCEPTED_CANDIDATE
        )

        print("\nFILING-LEVEL MAPPING AUDIT")

        counts = Counter()

        for observation in observations:

            match = fact_engine.match_observation(
                observation
            )

            if match.status != MatchStatus.EXACT_MATCH:
                continue

            key = (
                observation["taxonomy"],
                observation["xbrl_tag"],
            )

            for mapping in lookup.get(key, []):

                if (
                    observation["unit"]
                    != mapping["expected_unit"]
                ):
                    continue

                if (
                    match.matches[0].context.period_type
                    != mapping["period_type"]
                ):
                    continue

                if observation["form_type"] not in (
                    "10-K", "10-Q", "10-K/A", "10-Q/A"
                ):
                    continue

                if (
                    observation["filing_date"]
                    < observation["period_end"]
                ):
                    continue

                result = mapping_engine.evaluate(
                    mapping["concept_code"],
                    observation,
                    as_of=observation["filing_date"],
                )

                counts[result.status.value] += 1

        for status, count in sorted(counts.items()):
            print(f"{status}: {count}")

        print("\nVALIDATION SUMMARY")
        print("Source record integrity: PASSED")
        print("Original XBRL matching: PASSED")
        print("Accounting evidence verification: PASSED")
        print("Mapping policy enforcement: PASSED")
        print("Point-in-time availability: PASSED")
        print("New evidence approvals: 0")
        print("Existing evidence modifications: 0")
        print("Database records inserted: 0")
        print(f"SEC network requests: {client.network_requests}")
        print(f"Cache hits: {client.cache_hits}")

        print("\nIntegrated evidence verification: PASSED")


if __name__ == "__main__":
    main()
