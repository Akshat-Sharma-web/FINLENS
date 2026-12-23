
import argparse

from collections import Counter

import pandas as pd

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
    PROJECT_ROOT,
)

from src.preprocessing.mapping_policy import (
    MappingPolicyEngine,
)


REPORT_DIR = (
    PROJECT_ROOT
    / "reports"
    / "data_quality"
    / "xbrl_scope"
)


def diagnose_unmatched(engine, observation):

    key = (
        observation["taxonomy"],
        observation["xbrl_tag"],
    )

    candidates = engine.fact_index.get(key, [])

    if not candidates:
        return "taxonomy_or_tag_not_found"

    candidates = [
        fact for fact in candidates
        if fact.context.entity_identifier
        == observation["cik"]
        and fact.context.entity_scheme
        == "http://www.sec.gov/CIK"
    ]

    if not candidates:
        return "reporting_entity_mismatch"

    candidates = [
        fact for fact in candidates
        if fact.context.period_start
        == observation["period_start"]
        and fact.context.period_end
        == observation["period_end"]
    ]

    if not candidates:
        return "reporting_period_mismatch"

    candidates = [
        fact for fact in candidates
        if fact.canonical_unit
        == observation["unit"]
    ]

    if not candidates:
        return "measurement_unit_mismatch"

    candidates = [
        fact for fact in candidates
        if fact.value
        == observation["reported_value"]
    ]

    if not candidates:
        return "reported_value_mismatch"

    if not any(
        fact.context.is_nondimensional_candidate
        for fact in candidates
    ):
        return "dimensional_context_only"

    return "requires_further_investigation"


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--cik", required=True)
    parser.add_argument("--accession", required=True)

    args = parser.parse_args()

    mappings = pd.read_csv(
        PROJECT_ROOT / "config" / "concept_mappings.csv",
        keep_default_na=False,
    )

    concepts = pd.read_csv(
        PROJECT_ROOT / "config" / "financial_concepts.csv",
        keep_default_na=False,
    )

    mappings = mappings.merge(
        concepts[
            [
                "concept_code",
                "period_type",
                "expected_unit",
            ]
        ],
        on="concept_code",
        validate="many_to_one",
    )

    mapping_lookup = {}

    for mapping in mappings.to_dict("records"):

        key = (
            mapping["taxonomy"],
            mapping["xbrl_tag"],
        )

        mapping_lookup.setdefault(
            key, []
        ).append(mapping)

    policy_engine = MappingPolicyEngine()

    with FilingArchiveClient() as client:

        path, metadata = client.get_xbrl_package(
            args.cik,
            args.accession,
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

        engine = XBRLFactEngine(
            context_engine,
            unit_engine,
            cik=metadata["cik"],
            accession_number=args.accession,
            document_sha256=document.sha256,
        )

        observations = []

        for company, records in flatten_dataset():

            if company["cik"] != engine.cik:
                continue

            observations.extend(
                record
                for record in records
                if record["accession_number"]
                == args.accession
            )

        if not observations:
            raise ValueError(
                "No observations found."
            )

        unmatched = []
        assessments = []

        match_counts = Counter()
        scope_counts = Counter()

        for observation in observations:

            result = engine.match_observation(
                observation
            )

            match_counts[result.status.value] += 1

            base = {
                "ticker": observation["ticker"],
                "cik": observation["cik"],
                "taxonomy": observation["taxonomy"],
                "xbrl_tag": observation["xbrl_tag"],
                "reported_value": str(
                    observation["reported_value"]
                ),
                "unit": observation["unit"],
                "period_start": observation["period_start"],
                "period_end": observation["period_end"],
                "filing_date": observation["filing_date"],
                "accession_number": observation[
                    "accession_number"
                ],
                "source_record_hash": observation[
                    "source_record_hash"
                ],
                "source_file_hash": observation[
                    "source_file_hash"
                ],
                "document_sha256": document.sha256,
                "match_status": result.status.value,
            }

            if result.status != MatchStatus.EXACT_MATCH:

                diagnosis = (
                    diagnose_unmatched(
                        engine, observation
                    )
                    if result.status == MatchStatus.NO_MATCH
                    else result.reason
                )

                unmatched.append({
                    **base,
                    "diagnosis": diagnosis,
                })

                continue

            fact = result.matches[0]

            key = (
                observation["taxonomy"],
                observation["xbrl_tag"],
            )

            for mapping in mapping_lookup.get(key, []):

                concept_code = mapping["concept_code"]

                decision = policy_engine.evaluate(
                    concept_code,
                    observation["taxonomy"],
                    observation["xbrl_tag"],
                    scope_verified=False,
                )

                if (
                    fact.canonical_unit
                    != mapping["expected_unit"]
                ):
                    assessment = "unit_incompatible"

                elif (
                    fact.context.period_type
                    != mapping["period_type"]
                ):
                    assessment = "period_incompatible"

                elif (
                    observation["form_type"]
                    not in (
                        "10-K", "10-Q",
                        "10-K/A", "10-Q/A",
                    )
                    or observation["filing_date"]
                    < observation["period_end"]
                ):
                    assessment = "ineligible_observation"

                elif decision.policy_code == "direct":
                    assessment = "direct_candidate"

                elif decision.policy_code == "conditional":
                    assessment = "semantic_review_required"

                elif decision.policy_code == "component":
                    assessment = "component_review_required"

                else:
                    assessment = "excluded"

                scope_counts[assessment] += 1

                assessments.append({
                    **base,
                    "concept_code": concept_code,
                    "policy_code": decision.policy_code,
                    "context_id": fact.context.context_id,
                    "canonical_unit": fact.canonical_unit,
                    "dimension_count": len(
                        fact.context.dimensions
                    ),
                    "document_position": (
                        fact.document_position
                    ),
                    "decimals": fact.decimals,
                    "scope_assessment": assessment,
                })

        REPORT_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        prefix = (
            f"CIK{engine.cik}_"
            f"{args.accession}"
        )

        unmatched_path = (
            REPORT_DIR
            / f"{prefix}_unmatched.csv"
        )

        assessment_path = (
            REPORT_DIR
            / f"{prefix}_scope_assessment.csv"
        )

        pd.DataFrame(unmatched).to_csv(
            unmatched_path,
            index=False,
        )

        pd.DataFrame(assessments).to_csv(
            assessment_path,
            index=False,
        )

        print("=" * 70)
        print("XBRL ACCOUNTING SCOPE ASSESSMENT")
        print("=" * 70)

        print(f"Company CIK: {engine.cik}")
        print(f"Accession: {args.accession}")
        print(f"Observations assessed: {len(observations)}")

        print("\nOBSERVATION MATCHING SUMMARY")

        for status, count in sorted(
            match_counts.items()
        ):
            print(f"{status}: {count}")

        print("\nUNMATCHED OBSERVATION AUDIT")

        for row in unmatched:

            print(
                f"{row['xbrl_tag']} | "
                f"{row['reported_value']} | "
                f"{row['unit']} | "
                f"{row['period_start']} to "
                f"{row['period_end']} | "
                f"{row['diagnosis']}"
            )

        print("\nMAPPED OBSERVATION ASSESSMENT")

        print(
            f"Mapping assessment rows: "
            f"{len(assessments)}"
        )

        for status, count in sorted(
            scope_counts.items()
        ):
            print(f"{status}: {count}")

        print("\nTARGET REVENUE ASSESSMENT")

        target = [
            row for row in assessments
            if row["source_record_hash"] == (
                "26924fc557aba852c3f3bd4c2bd9fbc249"
                "d17b46d54c5df8f889ba219fc6c8e6"
            )
            and row["concept_code"] == "revenue"
        ]

        if len(target) != 1:
            raise ValueError(
                "Expected one target revenue assessment."
            )

        for field in (
            "concept_code",
            "reported_value",
            "context_id",
            "canonical_unit",
            "match_status",
            "policy_code",
            "scope_assessment",
        ):
            print(f"{field}: {target[0][field]}")

        print("\nREPORTS GENERATED")

        print(unmatched_path)
        print(assessment_path)

        print("\nVALIDATION SUMMARY")
        print("Observation audit: COMPLETED")
        print("Mapping policy assessment: COMPLETED")
        print("Automatic evidence approvals: 0")
        print("Database records inserted: 0")
        print(f"SEC network requests: {client.network_requests}")
        print(f"Cache hits: {client.cache_hits}")

        print("\nAccounting scope assessment: COMPLETED")


if __name__ == "__main__":
    main()
