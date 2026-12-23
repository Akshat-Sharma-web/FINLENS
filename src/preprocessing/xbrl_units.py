
import argparse

from dataclasses import dataclass
from types import MappingProxyType

from src.ingestion.filing_archive import (
    FilingArchiveClient,
)

from src.ingestion.xbrl_package import (
    XBRLPackage,
)

from src.preprocessing.xbrl_context import (
    XBRLContextEngine,
    XBRLI,
    NS,
)


ISO4217 = "http://www.xbrl.org/2003/iso4217"

USD_MEASURE = f"{{{ISO4217}}}USD"
SHARES_MEASURE = f"{{{XBRLI}}}shares"
PURE_MEASURE = f"{{{XBRLI}}}pure"


@dataclass(frozen=True)
class MeasurementUnit:
    unit_id: str
    numerator: tuple[str, ...]
    denominator: tuple[str, ...]

    @property
    def is_divided(self):
        return bool(self.denominator)

    @property
    def canonical_unit(self):

        if not self.denominator:

            if self.numerator == (USD_MEASURE,):
                return "USD"

            if self.numerator == (SHARES_MEASURE,):
                return "shares"

            if self.numerator == (PURE_MEASURE,):
                return "pure"

        if (
            self.numerator == (USD_MEASURE,)
            and self.denominator == (SHARES_MEASURE,)
        ):
            return "USD/shares"

        return None

    @property
    def is_supported(self):
        return self.canonical_unit is not None

    @property
    def signature(self):
        return (
            tuple(sorted(self.numerator)),
            tuple(sorted(self.denominator)),
        )


class XBRLUnitEngine:

    def __init__(self, context_engine):

        if not isinstance(
            context_engine,
            XBRLContextEngine,
        ):
            raise TypeError(
                "Expected an XBRLContextEngine."
            )

        self.context_engine = context_engine

        self.units = MappingProxyType(
            self.extract_units()
        )

    def extract_measures(self, container):

        measures = container.findall(
            "xbrli:measure",
            NS,
        )

        if not measures:
            raise ValueError(
                "Measurement definition is empty."
            )

        if len(measures) != len(container):
            raise ValueError(
                "Unexpected measurement element."
            )

        resolved = []

        for measure in measures:

            if len(measure):
                raise ValueError(
                    "Invalid nested measurement element."
                )

            value = self.context_engine.resolve_qname(
                measure.text,
                measure,
            )

            if not value.startswith("{"):
                raise ValueError(
                    "Measurement namespace is missing."
                )

            resolved.append(value)

        return tuple(sorted(resolved))

    def extract_unit(self, element):

        unit_id = element.attrib.get("id", "")

        if not unit_id or not unit_id.strip():
            raise ValueError(
                "Missing measurement unit ID."
            )

        direct_measures = element.findall(
            "xbrli:measure",
            NS,
        )

        divisions = element.findall(
            "xbrli:divide",
            NS,
        )

        if direct_measures and not divisions:

            numerator = self.extract_measures(
                element
            )

            denominator = ()

        elif (
            len(divisions) == 1
            and not direct_measures
            and len(element) == 1
        ):

            division = divisions[0]

            numerators = division.findall(
                "xbrli:unitNumerator",
                NS,
            )

            denominators = division.findall(
                "xbrli:unitDenominator",
                NS,
            )

            if (
                len(numerators) != 1
                or len(denominators) != 1
                or len(division) != 2
            ):
                raise ValueError(
                    "Invalid divided measurement unit."
                )

            numerator = self.extract_measures(
                numerators[0]
            )

            denominator = self.extract_measures(
                denominators[0]
            )

        else:
            raise ValueError(
                "Invalid measurement unit structure."
            )

        return MeasurementUnit(
            unit_id=unit_id,
            numerator=numerator,
            denominator=denominator,
        )

    def extract_units(self):

        units = {}

        for element in (
            self.context_engine.root.findall(
                "xbrli:unit",
                NS,
            )
        ):

            unit = self.extract_unit(element)

            if unit.unit_id in units:
                raise ValueError(
                    f"Duplicate unit ID: {unit.unit_id}"
                )

            units[unit.unit_id] = unit

        return units

    def get_unit(self, unit_id):

        if unit_id not in self.units:
            raise KeyError(
                f"Unknown measurement unit: {unit_id}"
            )

        return self.units[unit_id]

    def matches_expected_unit(
        self,
        unit_id,
        expected_unit,
    ):

        unit = self.get_unit(unit_id)

        return (
            unit.is_supported
            and unit.canonical_unit == expected_unit
        )

    def validate_fact_references(self):

        referenced_facts = 0
        invalid_references = []

        for fact in self.context_engine.root:

            if "unitRef" not in fact.attrib:
                continue

            referenced_facts += 1

            unit_id = fact.attrib["unitRef"]

            if unit_id not in self.units:
                invalid_references.append(
                    (fact.tag, unit_id)
                )

        return (
            referenced_facts,
            tuple(invalid_references),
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

        print("=" * 70)
        print("STRUCTURED XBRL MEASUREMENT UNIT EXTRACTION")
        print("=" * 70)

        print(f"Company CIK: {metadata['cik']}")
        print(f"Accession: {args.accession}")
        print(f"Document: {document.filename}")

        print("\nMEASUREMENT UNIT INVENTORY")

        for unit in unit_engine.units.values():

            print(f"\nUnit ID: {unit.unit_id}")

            print(
                f"Numerator: "
                f"{unit.numerator}"
            )

            print(
                f"Denominator: "
                f"{unit.denominator}"
            )

            print(
                f"Canonical unit: "
                f"{unit.canonical_unit}"
            )

            print(
                f"Supported: "
                f"{unit.is_supported}"
            )

            print(
                f"Divided unit: "
                f"{unit.is_divided}"
            )

        supported = sum(
            unit.is_supported
            for unit in unit_engine.units.values()
        )

        unsupported = (
            len(unit_engine.units) - supported
        )

        referenced, invalid = (
            unit_engine.validate_fact_references()
        )

        print("\nUNIT EXTRACTION SUMMARY")

        print(
            f"Total measurement units: "
            f"{len(unit_engine.units)}"
        )

        print(f"Supported units: {supported}")
        print(f"Unsupported/custom units: {unsupported}")

        print(
            f"Facts with measurement unit references: "
            f"{referenced}"
        )

        print(
            f"Invalid unit references: "
            f"{len(invalid)}"
        )

        if invalid:
            raise ValueError(
                "Invalid measurement unit references."
            )

        print("\nTARGET REVENUE UNIT VALIDATION")

        target_facts = [
            fact
            for fact in context_engine.root
            if fact.tag == (
                "{http://fasb.org/us-gaap/2014-01-31}"
                "Revenues"
            )
            and fact.attrib.get("contextRef")
            == "D2015Q1"
            and (fact.text or "").strip()
            == "6383100000"
        ]

        if len(target_facts) != 1:
            raise ValueError(
                "Expected one target revenue fact."
            )

        target = target_facts[0]

        unit_id = target.attrib.get("unitRef")

        unit = unit_engine.get_unit(unit_id)

        matches = unit_engine.matches_expected_unit(
            unit_id,
            "USD",
        )

        print(f"Reported value: {target.text}")
        print(f"Unit reference: {unit_id}")
        print(f"Resolved measure: {unit.numerator}")
        print(f"Canonical unit: {unit.canonical_unit}")
        print("Expected unit: USD")
        print(f"Measurement unit match: {matches}")

        if not matches:
            raise ValueError(
                "Target revenue measurement unit mismatch."
            )

        print("\nVALIDATION SUMMARY")
        print("Measurement unit extraction: PASSED")
        print("Namespace resolution: PASSED")
        print("Unit reference integrity: PASSED")
        print("Target revenue unit validation: PASSED")

        print(
            f"SEC network requests: "
            f"{client.network_requests}"
        )

        print(f"Cache hits: {client.cache_hits}")

        print("Evidence approvals created: 0")
        print("Database records inserted: 0")

        print("\nMeasurement unit extraction: COMPLETED")


if __name__ == "__main__":
    main()
