
import argparse

from collections import Counter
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


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def namespace(tag):
    if tag.startswith("{"):
        return tag[1:].split("}", 1)[0]

    return ""


def inspect_instance(content):
    root = ElementTree.fromstring(
        content,
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )

    expected_root = f"{{{XBRLI}}}xbrl"

    if root.tag != expected_root:
        raise ValueError(
            "Document is not a standalone XBRL instance."
        )

    contexts = root.findall("xbrli:context", NS)
    units = root.findall("xbrli:unit", NS)

    facts = [
        element
        for element in root
        if "contextRef" in element.attrib
    ]

    print("\nINSTANCE STRUCTURE")
    print(f"Root element: {root.tag}")
    print(f"Direct child elements: {len(root)}")
    print(f"Accounting contexts: {len(contexts)}")
    print(f"Measurement units: {len(units)}")
    print(f"Financial and descriptive facts: {len(facts)}")

    context_ids = [
        context.attrib.get("id")
        for context in contexts
    ]

    unit_ids = [
        unit.attrib.get("id")
        for unit in units
    ]

    context_lookup = set(context_ids)
    unit_lookup = set(unit_ids)

    missing_context_ids = sum(
        not value for value in context_ids
    )

    missing_unit_ids = sum(
        not value for value in unit_ids
    )

    duplicate_context_ids = (
        len(context_ids) - len(context_lookup)
    )

    duplicate_unit_ids = (
        len(unit_ids) - len(unit_lookup)
    )

    invalid_context_refs = sum(
        fact.attrib["contextRef"] not in context_lookup
        for fact in facts
    )

    invalid_unit_refs = sum(
        fact.attrib["unitRef"] not in unit_lookup
        for fact in facts
        if "unitRef" in fact.attrib
    )

    print("\nREFERENCE INTEGRITY")
    print(f"Missing context IDs: {missing_context_ids}")
    print(f"Missing unit IDs: {missing_unit_ids}")
    print(f"Duplicate context IDs: {duplicate_context_ids}")
    print(f"Duplicate unit IDs: {duplicate_unit_ids}")
    print(f"Invalid context references: {invalid_context_refs}")
    print(f"Invalid unit references: {invalid_unit_refs}")

    period_types = Counter()
    entity_identifiers = Counter()

    dimensional_contexts = 0
    segment_contexts = 0
    scenario_contexts = 0

    for context in contexts:

        identifier = context.find(
            "xbrli:entity/xbrli:identifier",
            NS,
        )

        if identifier is not None:
            entity_identifiers[
                (
                    identifier.attrib.get("scheme"),
                    identifier.text,
                )
            ] += 1

        period = context.find("xbrli:period", NS)

        if period is None:
            period_types["missing"] += 1

        elif period.find("xbrli:instant", NS) is not None:
            period_types["instant"] += 1

        elif (
            period.find("xbrli:startDate", NS) is not None
            and period.find("xbrli:endDate", NS) is not None
        ):
            period_types["duration"] += 1

        elif period.find("xbrli:forever", NS) is not None:
            period_types["forever"] += 1

        else:
            period_types["unknown"] += 1

        explicit = context.findall(
            ".//xbrldi:explicitMember",
            NS,
        )

        typed = context.findall(
            ".//xbrldi:typedMember",
            NS,
        )

        if explicit or typed:
            dimensional_contexts += 1

        if context.find(
            "xbrli:entity/xbrli:segment",
            NS,
        ) is not None:
            segment_contexts += 1

        if context.find(
            "xbrli:scenario",
            NS,
        ) is not None:
            scenario_contexts += 1

    print("\nREPORTING PERIOD TYPES")

    for name, count in sorted(period_types.items()):
        print(f"{name}: {count}")

    print("\nREPORTING ENTITIES")

    for (scheme, identifier), count in (
        entity_identifiers.items()
    ):
        print(
            f"Identifier: {identifier} | "
            f"Scheme: {scheme} | "
            f"Contexts: {count}"
        )

    print("\nACCOUNTING DIMENSIONS")

    print(f"Dimensional contexts: {dimensional_contexts}")

    print(
        "Contexts without explicit or typed dimensions: "
        f"{len(contexts) - dimensional_contexts}"
    )

    print(f"Contexts containing segments: {segment_contexts}")
    print(f"Contexts containing scenarios: {scenario_contexts}")

    fact_namespaces = Counter(
        namespace(fact.tag)
        for fact in facts
    )

    print("\nFACT TAXONOMY NAMESPACES")

    for name, count in fact_namespaces.most_common():
        print(f"{name}: {count}")

    print("\nMEASUREMENT UNIT DEFINITIONS")

    for unit in units:
        measures = [
            element.text
            for element in unit.findall(
                ".//xbrli:measure",
                NS,
            )
        ]

        print(
            f"Unit ID: {unit.attrib.get('id')} | "
            f"Measures: {measures}"
        )

    revenue_facts = [
        fact
        for fact in facts
        if local_name(fact.tag) == "Revenues"
    ]

    print("\nREVENUE FACT INSPECTION")
    print(f"Revenue facts discovered: {len(revenue_facts)}")

    for fact in revenue_facts[:20]:
        print(
            f"Namespace: {namespace(fact.tag)} | "
            f"Value: {fact.text} | "
            f"Context: {fact.attrib.get('contextRef')} | "
            f"Unit: {fact.attrib.get('unitRef')} | "
            f"Decimals: {fact.attrib.get('decimals')}"
        )

    errors = sum([
        missing_context_ids,
        missing_unit_ids,
        duplicate_context_ids,
        duplicate_unit_ids,
        invalid_context_refs,
        invalid_unit_refs,
    ])

    if errors:
        raise ValueError(
            f"XBRL reference integrity errors: {errors}"
        )

    print("\nVALIDATION SUMMARY")
    print("Secure XML parsing: PASSED")
    print("XBRL root validation: PASSED")
    print("Context reference integrity: PASSED")
    print("Unit reference integrity: PASSED")
    print("Accounting scope approvals created: 0")
    print("Database records inserted: 0")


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
                "Expected exactly one XML instance candidate."
            )

        document = candidates[0]

        print("=" * 70)
        print("XBRL INSTANCE STRUCTURE INSPECTION")
        print("=" * 70)

        print(f"Company CIK: {metadata['cik']}")
        print(f"Accession: {args.accession}")
        print(f"Document: {document.filename}")
        print(f"Document SHA-256: {document.sha256}")

        inspect_instance(
            package.read_document(
                document.filename
            )
        )

        print(f"SEC network requests: {client.network_requests}")
        print(f"Cache hits: {client.cache_hits}")

        print("\nXBRL instance inspection: COMPLETED")


if __name__ == "__main__":
    main()
