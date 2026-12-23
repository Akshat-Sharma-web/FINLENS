
import argparse
import re

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum

from src.ingestion.filing_archive import (
    FilingArchiveClient,
)

from src.ingestion.xbrl_package import (
    XBRLPackage,
)

from src.preprocessing.xbrl_context import (
    XBRLContextEngine,
    AccountingContext,
    SEC_CIK_SCHEME,
)

from src.preprocessing.xbrl_units import (
    XBRLUnitEngine,
)

from src.preprocessing.flatten_facts import (
    flatten_dataset,
)


XSI = "http://www.w3.org/2001/XMLSchema-instance"

US_GAAP_PATTERN = re.compile(
    r"https?://fasb\.org/us-gaap/"
    r"[0-9]{4}(?:-[0-9]{2}-[0-9]{2})?"
)

DECIMAL_PATTERN = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
)


class MatchStatus(str, Enum):
    EXACT_MATCH = "exact_match"
    NO_MATCH = "no_match"
    AMBIGUOUS_MATCH = "ambiguous_match"
    INVALID_OBSERVATION = "invalid_observation"


@dataclass(frozen=True)
class XBRLFinancialFact:
    namespace: str
    xbrl_tag: str
    taxonomy: str
    value: Decimal
    context: AccountingContext
    unit_id: str
    canonical_unit: str | None
    decimals: str | None
    precision: str | None
    document_position: int


@dataclass(frozen=True)
class FactMatchResult:
    status: MatchStatus
    matches: tuple[XBRLFinancialFact, ...]
    reason: str


class XBRLFactEngine:

    def __init__(
        self,
        context_engine,
        unit_engine,
        *,
        cik,
        accession_number,
        document_sha256,
    ):

        if unit_engine.context_engine is not context_engine:
            raise ValueError(
                "Context and unit engines must share a document."
            )

        self.context_engine = context_engine
        self.unit_engine = unit_engine

        self.cik = FilingArchiveClient.normalize_cik(cik)

        self.accession_number = accession_number
        self.document_sha256 = document_sha256

        self.skipped = Counter()

        self.facts = self.extract_facts()

        self.fact_index = {}

        for fact in self.facts:

            key = (
                fact.taxonomy,
                fact.xbrl_tag,
            )

            self.fact_index.setdefault(
                key, []
            ).append(fact)

    @staticmethod
    def identify_taxonomy(namespace):

        if US_GAAP_PATTERN.fullmatch(namespace):
            return "us-gaap"

        return namespace

    def extract_facts(self):

        facts = []

        for position, element in enumerate(
            self.context_engine.root
        ):

            context_id = element.attrib.get(
                "contextRef"
            )

            if context_id is None:
                continue

            context = self.context_engine.get_context(
                context_id
            )

            unit_id = element.attrib.get("unitRef")

            if unit_id is None:
                self.skipped["non_numeric"] += 1
                continue

            unit = self.unit_engine.get_unit(unit_id)

            nil_value = element.attrib.get(
                f"{{{XSI}}}nil",
                "false",
            )

            if nil_value in ("true", "1"):
                self.skipped["nil_fact"] += 1
                continue

            if len(element):
                self.skipped["nested_numeric"] += 1
                continue

            raw_value = (element.text or "").strip()

            if not DECIMAL_PATTERN.fullmatch(raw_value):
                self.skipped["unsupported_numeric"] += 1
                continue

            try:
                value = Decimal(raw_value)

            except InvalidOperation:
                self.skipped["invalid_numeric"] += 1
                continue

            if not value.is_finite():
                self.skipped["nonfinite_numeric"] += 1
                continue

            if not element.tag.startswith("{"):
                self.skipped["missing_namespace"] += 1
                continue

            namespace, tag = (
                element.tag[1:].split("}", 1)
            )

            facts.append(
                XBRLFinancialFact(
                    namespace=namespace,
                    xbrl_tag=tag,
                    taxonomy=self.identify_taxonomy(
                        namespace
                    ),
                    value=value,
                    context=context,
                    unit_id=unit_id,
                    canonical_unit=unit.canonical_unit,
                    decimals=element.attrib.get(
                        "decimals"
                    ),
                    precision=element.attrib.get(
                        "precision"
                    ),
                    document_position=position,
                )
            )

        return tuple(facts)

    def match_observation(self, observation):

        required_fields = {
            "cik",
            "taxonomy",
            "xbrl_tag",
            "unit",
            "reported_value",
            "period_start",
            "period_end",
            "accession_number",
        }

        if not required_fields.issubset(observation):
            return FactMatchResult(
                MatchStatus.INVALID_OBSERVATION,
                (),
                "Required observation fields are missing.",
            )

        if (
            observation["cik"] != self.cik
            or observation["accession_number"]
            != self.accession_number
        ):
            return FactMatchResult(
                MatchStatus.INVALID_OBSERVATION,
                (),
                "Observation filing identity mismatch.",
            )

        value = observation["reported_value"]

        if (
            not isinstance(value, Decimal)
            or not value.is_finite()
        ):
            return FactMatchResult(
                MatchStatus.INVALID_OBSERVATION,
                (),
                "Observation value must be a finite Decimal.",
            )

        key = (
            observation["taxonomy"],
            observation["xbrl_tag"],
        )

        candidates = self.fact_index.get(key, [])

        matches = []

        for fact in candidates:

            context = fact.context

            if context.entity_scheme != SEC_CIK_SCHEME:
                continue

            if context.entity_identifier != self.cik:
                continue

            if not context.is_nondimensional_candidate:
                continue

            if context.period_type not in (
                "instant", "duration"
            ):
                continue

            if (
                context.period_start
                != observation["period_start"]
            ):
                continue

            if (
                context.period_end
                != observation["period_end"]
            ):
                continue

            if fact.canonical_unit is None:
                continue

            if (
                fact.canonical_unit
                != observation["unit"]
            ):
                continue

            matches.append(fact)

        matches = tuple(matches)

        if not matches:
            return FactMatchResult(
                MatchStatus.NO_MATCH,
                (),
                "No compatible non-dimensional fact found.",
            )

        if len({fact.value for fact in matches}) > 1:
            return FactMatchResult(
                MatchStatus.AMBIGUOUS_MATCH,
                matches,
                "Compatible facts contain conflicting numeric values.",
            )

        if matches[0].value != value:
            return FactMatchResult(
                MatchStatus.NO_MATCH,
                (),
                "Compatible facts do not match the reported value.",
            )

        if len({fact.namespace for fact in matches}) > 1:
            return FactMatchResult(
                MatchStatus.AMBIGUOUS_MATCH,
                matches,
                "Matching facts use different taxonomy namespaces.",
            )

        return FactMatchResult(
            MatchStatus.EXACT_MATCH,
            matches,
            "Unique exact non-dimensional fact matched."
            if len(matches) == 1 else
            "Equivalent repeated facts matched; all occurrences retained.",
        )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--cik", required=True)
    parser.add_argument("--accession", required=True)

    args = parser.parse_args()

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
            package.read_document(
                document.filename
            )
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

        print("=" * 70)
        print("XBRL FINANCIAL FACT EXTRACTION AND MATCHING")
        print("=" * 70)

        print(f"Company CIK: {engine.cik}")
        print(f"Accession: {engine.accession_number}")
        print(f"Document: {document.filename}")
        print(f"Document SHA-256: {engine.document_sha256}")

        print("\nFINANCIAL FACT INVENTORY")

        print(f"Numeric facts extracted: {len(engine.facts)}")

        supported = sum(
            fact.canonical_unit is not None
            for fact in engine.facts
        )

        nondimensional = sum(
            fact.context.is_nondimensional_candidate
            for fact in engine.facts
        )

        print(f"Supported-unit facts: {supported}")

        print(
            f"Non-dimensional numeric facts: "
            f"{nondimensional}"
        )

        print("\nSKIPPED FACTS")

        for reason, count in sorted(
            engine.skipped.items()
        ):
            print(f"{reason}: {count}")

        print("\nTAXONOMY DISTRIBUTION")

        taxonomy_counts = Counter(
            fact.taxonomy
            for fact in engine.facts
        )

        for taxonomy, count in (
            taxonomy_counts.most_common()
        ):
            print(f"{taxonomy}: {count}")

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

        print("\nCOMPANY FACTS OBSERVATION MATCHING")

        print(
            f"Observations from matching accession: "
            f"{len(observations)}"
        )

        if not observations:
            raise ValueError(
                "No observations found for this accession."
            )

        match_counts = Counter()

        for observation in observations:

            result = engine.match_observation(
                observation
            )

            match_counts[result.status.value] += 1

        for status in MatchStatus:

            print(
                f"{status.value}: "
                f"{match_counts[status.value]}"
            )

        print("\nTARGET REVENUE VERIFICATION")

        target_observations = [
            observation
            for observation in observations
            if observation["source_record_hash"] == (
                "26924fc557aba852c3f3bd4c2bd9fbc249"
                "d17b46d54c5df8f889ba219fc6c8e6"
            )
        ]

        if len(target_observations) != 1:
            raise ValueError(
                "Expected one target revenue observation."
            )

        target = target_observations[0]

        result = engine.match_observation(target)

        print(f"Match status: {result.status.value}")
        print(f"Reason: {result.reason}")

        if result.status != MatchStatus.EXACT_MATCH:
            raise ValueError(
                "Target revenue verification failed."
            )

        fact = result.matches[0]

        print(f"Taxonomy: {fact.taxonomy}")
        print(f"Namespace: {fact.namespace}")
        print(f"XBRL tag: {fact.xbrl_tag}")
        print(f"Reported value: {fact.value}")
        print(f"Canonical unit: {fact.canonical_unit}")

        print(
            f"Context ID: "
            f"{fact.context.context_id}"
        )

        print(
            f"Period start: "
            f"{fact.context.period_start}"
        )

        print(
            f"Period end: "
            f"{fact.context.period_end}"
        )

        print(
            f"Dimensions: "
            f"{len(fact.context.dimensions)}"
        )

        print(f"Decimals: {fact.decimals}")

        print(
            f"Document position: "
            f"{fact.document_position}"
        )

        print(
            f"Source record SHA-256: "
            f"{target['source_record_hash']}"
        )

        print("\nVALIDATION SUMMARY")
        print("Financial fact extraction: PASSED")
        print("Observation matching: COMPLETED")
        print("Target revenue verification: PASSED")

        print(
            f"SEC network requests: "
            f"{client.network_requests}"
        )

        print(f"Cache hits: {client.cache_hits}")
        print("Evidence approvals created: 0")
        print("Database records inserted: 0")

        print(
            "\nFinancial fact extraction and matching: "
            "COMPLETED"
        )


if __name__ == "__main__":
    main()
