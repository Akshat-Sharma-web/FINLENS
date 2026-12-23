
import argparse
import io
import re

from collections import Counter
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType

from defusedxml import ElementTree

from src.ingestion.filing_archive import (
    FilingArchiveClient,
)

from src.ingestion.xbrl_package import (
    XBRLPackage,
)


XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"

NS = {
    "xbrli": XBRLI,
    "xbrldi": XBRLDI,
}

SEC_CIK_SCHEME = "http://www.sec.gov/CIK"


@dataclass(frozen=True)
class AccountingDimension:
    dimension: str
    member: str
    dimension_type: str
    location: str


@dataclass(frozen=True)
class AccountingContext:
    context_id: str
    entity_identifier: str
    entity_scheme: str
    period_type: str
    period_start: date | None
    period_end: date | None
    dimensions: tuple[AccountingDimension, ...]
    has_segment: bool
    has_scenario: bool

    @property
    def is_dimensional(self):
        return bool(self.dimensions)

    @property
    def is_nondimensional_candidate(self):
        return (
            not self.dimensions
            and not self.has_segment
            and not self.has_scenario
        )


class XBRLContextEngine:

    def __init__(self, content):
        self.root, self.namespace_scopes = (
            self.parse_document(content)
        )

        expected_root = f"{{{XBRLI}}}xbrl"

        if self.root.tag != expected_root:
            raise ValueError(
                "Not a standalone XBRL instance."
            )

        self.contexts = MappingProxyType(
            self.extract_contexts()
        )

    @staticmethod
    def parse_document(content):
        pending_namespaces = []
        namespace_stack = []
        namespace_scopes = {}

        parser = ElementTree.iterparse(
            io.BytesIO(content),
            events=("start", "end", "start-ns"),
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )

        for event, item in parser:

            if event == "start-ns":
                pending_namespaces.append(item)

            elif event == "start":

                inherited = (
                    namespace_stack[-1].copy()
                    if namespace_stack
                    else {
                        "xml": (
                            "http://www.w3.org/XML/1998/namespace"
                        )
                    }
                )

                inherited.update(
                    pending_namespaces
                )

                pending_namespaces.clear()

                namespace_stack.append(inherited)

                namespace_scopes[item] = inherited

            elif event == "end":
                namespace_stack.pop()

        return parser.root, namespace_scopes

    def resolve_qname(self, value, element):
        if not value or not value.strip():
            raise ValueError("Empty qualified name.")

        value = value.strip()

        scope = self.namespace_scopes[element]

        if value.count(":") > 1:
            raise ValueError(
                f"Invalid qualified name: {value}"
            )

        if ":" in value:

            prefix, name = value.split(":", 1)

            if not prefix or not name:
                raise ValueError(
                    f"Invalid qualified name: {value}"
                )

            if prefix not in scope:
                raise ValueError(
                    f"Unknown namespace prefix: {prefix}"
                )

            return f"{{{scope[prefix]}}}{name}"

        default_namespace = scope.get("", "")

        if default_namespace:
            return (
                f"{{{default_namespace}}}{value}"
            )

        return value

    @staticmethod
    def parse_date(value):
        if not value:
            raise ValueError("Missing reporting date.")

        value = value.strip()

        if not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
            value,
        ):
            raise ValueError(
                f"Unsupported reporting date: {value}"
            )

        return date.fromisoformat(value)

    def extract_period(self, context):
        periods = context.findall(
            "xbrli:period",
            NS,
        )

        if len(periods) != 1:
            raise ValueError(
                "Expected exactly one reporting period."
            )

        period = periods[0]

        instants = period.findall(
            "xbrli:instant",
            NS,
        )

        starts = period.findall(
            "xbrli:startDate",
            NS,
        )

        ends = period.findall(
            "xbrli:endDate",
            NS,
        )

        forevers = period.findall(
            "xbrli:forever",
            NS,
        )

        if (
            len(instants) == 1
            and len(period) == 1
        ):
            return (
                "instant",
                None,
                self.parse_date(instants[0].text),
            )

        if (
            len(starts) == 1
            and len(ends) == 1
            and len(period) == 2
        ):
            start = self.parse_date(starts[0].text)
            end = self.parse_date(ends[0].text)

            if start > end:
                raise ValueError(
                    "Reporting period start exceeds end."
                )

            return "duration", start, end

        if (
            len(forevers) == 1
            and len(period) == 1
        ):
            return "forever", None, None

        raise ValueError(
            "Invalid or unsupported reporting period."
        )

    def extract_dimensions(self, context):
        dimensions = []
        seen_dimensions = set()

        containers = [
            (
                "segment",
                context.find(
                    "xbrli:entity/xbrli:segment",
                    NS,
                ),
            ),
            (
                "scenario",
                context.find(
                    "xbrli:scenario",
                    NS,
                ),
            ),
        ]

        for location, container in containers:

            if container is None:
                continue

            for element in container:

                if element.tag == (
                    f"{{{XBRLDI}}}explicitMember"
                ):
                    dimension_type = "explicit"

                    member = self.resolve_qname(
                        element.text,
                        element,
                    )

                elif element.tag == (
                    f"{{{XBRLDI}}}typedMember"
                ):
                    dimension_type = "typed"

                    if len(element) != 1:
                        raise ValueError(
                            "Invalid typed dimension."
                        )

                    member = ElementTree.tostring(
                        element[0],
                        encoding="unicode",
                    )

                else:
                    continue

                dimension = self.resolve_qname(
                    element.attrib.get("dimension"),
                    element,
                )

                if dimension in seen_dimensions:
                    raise ValueError(
                        f"Duplicate dimension: {dimension}"
                    )

                seen_dimensions.add(dimension)

                dimensions.append(
                    AccountingDimension(
                        dimension=dimension,
                        member=member,
                        dimension_type=dimension_type,
                        location=location,
                    )
                )

        return tuple(dimensions)

    def extract_contexts(self):
        contexts = {}

        for element in self.root.findall(
            "xbrli:context",
            NS,
        ):

            context_id = element.attrib.get("id")

            if not context_id:
                raise ValueError(
                    "Missing accounting context ID."
                )

            if context_id in contexts:
                raise ValueError(
                    f"Duplicate context ID: {context_id}"
                )

            entities = element.findall(
                "xbrli:entity",
                NS,
            )

            if len(entities) != 1:
                raise ValueError(
                    "Expected exactly one reporting entity."
                )

            identifiers = entities[0].findall(
                "xbrli:identifier",
                NS,
            )

            if len(identifiers) != 1:
                raise ValueError(
                    "Expected exactly one entity identifier."
                )

            identifier = identifiers[0]

            entity_identifier = (
                identifier.text or ""
            ).strip()

            entity_scheme = (
                identifier.attrib.get("scheme", "")
            ).strip()

            if not entity_identifier or not entity_scheme:
                raise ValueError(
                    "Incomplete reporting entity."
                )

            if entity_scheme == SEC_CIK_SCHEME:

                if not re.fullmatch(
                    r"[0-9]{1,10}",
                    entity_identifier,
                ):
                    raise ValueError(
                        "Invalid SEC entity identifier."
                    )

                if int(entity_identifier) == 0:
                    raise ValueError(
                        "SEC entity identifier cannot be zero."
                    )

                entity_identifier = (
                    entity_identifier.zfill(10)
                )

            period_type, start, end = (
                self.extract_period(element)
            )

            dimensions = self.extract_dimensions(
                element
            )

            context = AccountingContext(
                context_id=context_id,
                entity_identifier=entity_identifier,
                entity_scheme=entity_scheme,
                period_type=period_type,
                period_start=start,
                period_end=end,
                dimensions=dimensions,
                has_segment=(
                    element.find(
                        "xbrli:entity/xbrli:segment",
                        NS,
                    ) is not None
                ),
                has_scenario=(
                    element.find(
                        "xbrli:scenario",
                        NS,
                    ) is not None
                ),
            )

            contexts[context_id] = context

        if not contexts:
            raise ValueError(
                "No accounting contexts discovered."
            )

        return contexts

    def get_context(self, context_id):
        if context_id not in self.contexts:
            raise KeyError(
                f"Unknown accounting context: {context_id}"
            )

        return self.contexts[context_id]

    def find_nondimensional_contexts(self):
        return tuple(
            context
            for context in self.contexts.values()
            if context.is_nondimensional_candidate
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

        engine = XBRLContextEngine(
            package.read_document(document.filename)
        )

        contexts = tuple(engine.contexts.values())

        nondimensional = (
            engine.find_nondimensional_contexts()
        )

        period_types = Counter(
            context.period_type
            for context in contexts
        )

        entity_mismatches = sum(
            context.entity_identifier != metadata["cik"]
            or context.entity_scheme != SEC_CIK_SCHEME
            for context in contexts
        )

        print("=" * 70)
        print("STRUCTURED XBRL CONTEXT EXTRACTION")
        print("=" * 70)

        print(f"Company CIK: {metadata['cik']}")
        print(f"Accession: {args.accession}")
        print(f"Document: {document.filename}")

        print("\nCONTEXT SUMMARY")
        print(f"Total contexts: {len(contexts)}")

        print(
            f"Dimensional contexts: "
            f"{sum(c.is_dimensional for c in contexts)}"
        )

        print(
            f"Non-dimensional candidates: "
            f"{len(nondimensional)}"
        )

        print(f"Reporting entity mismatches: {entity_mismatches}")

        print("\nREPORTING PERIOD TYPES")

        for name, count in sorted(period_types.items()):
            print(f"{name}: {count}")

        print("\nNON-DIMENSIONAL CONTEXT CANDIDATES")

        for context in nondimensional:
            print(
                f"{context.context_id} | "
                f"{context.period_type} | "
                f"{context.period_start} | "
                f"{context.period_end}"
            )

        print("\nTARGET REVENUE CONTEXT")

        target = engine.get_context("D2015Q1")

        print(f"Context ID: {target.context_id}")
        print(f"Entity: {target.entity_identifier}")
        print(f"Entity scheme: {target.entity_scheme}")
        print(f"Period type: {target.period_type}")
        print(f"Period start: {target.period_start}")
        print(f"Period end: {target.period_end}")
        print(f"Dimensions: {len(target.dimensions)}")
        print(f"Has segment: {target.has_segment}")
        print(f"Has scenario: {target.has_scenario}")

        print(
            f"Non-dimensional candidate: "
            f"{target.is_nondimensional_candidate}"
        )

        print("\nSEGMENT CONTEXT COMPARISON")

        segment = engine.get_context(
            "D2015Q1_EquipmentOperationsMember"
        )

        print(f"Context ID: {segment.context_id}")
        print(f"Dimensions: {len(segment.dimensions)}")

        for dimension in segment.dimensions:
            print(f"Dimension: {dimension.dimension}")
            print(f"Member: {dimension.member}")
            print(f"Type: {dimension.dimension_type}")
            print(f"Location: {dimension.location}")

        if entity_mismatches:
            raise ValueError(
                "Reporting entity mismatch detected."
            )

        print("\nVALIDATION SUMMARY")
        print("Secure XML parsing: PASSED")
        print("Context extraction: PASSED")
        print("Namespace resolution: PASSED")
        print("Reporting entity validation: PASSED")

        print(f"SEC network requests: {client.network_requests}")
        print(f"Cache hits: {client.cache_hits}")

        print("Evidence approvals created: 0")
        print("Database records inserted: 0")

        print("\nStructured context extraction: COMPLETED")


if __name__ == "__main__":
    main()
