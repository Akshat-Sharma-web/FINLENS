
from hashlib import sha256
from pathlib import Path

from src.ingestion.filing_archive import FilingArchiveClient
from src.preprocessing.xbrl_context import XBRLContextEngine
from src.preprocessing.xbrl_units import XBRLUnitEngine
from src.preprocessing.xbrl_facts import XBRLFactEngine


CIK = "0000320193"
ACCESSION = "0000320193-25-000079"
FILENAME = "aapl-20250927_htm.xml"


def main():

    print("=" * 70)
    print("EXTRACTED XBRL INSTANCE COMPATIBILITY TEST")
    print("=" * 70)

    print(f"\nCIK: {CIK}")
    print(f"Accession: {ACCESSION}")
    print(f"Document: {FILENAME}")

    with FilingArchiveClient() as client:

        document_path, metadata = client.get_document(
            CIK,
            ACCESSION,
            FILENAME,
        )

        content = Path(document_path).read_bytes()

        document_hash = sha256(content).hexdigest()

        if document_hash != metadata["sha256"]:
            raise ValueError(
                "Extracted XML checksum mismatch."
            )

        if len(content) != metadata["size_bytes"]:
            raise ValueError(
                "Extracted XML size mismatch."
            )

        print("Document integrity: PASSED")

        print("\nDOCUMENT RETRIEVAL")
        print(f"Document size: {len(content):,} bytes")
        print(f"SHA-256: {document_hash}")

        context_engine = XBRLContextEngine(content)

        contexts = context_engine.contexts

        nondimensional = (
            context_engine.find_nondimensional_contexts()
        )

        print("\nACCOUNTING CONTEXTS")

        print(f"Total contexts: {len(contexts):,}")

        print(
            f"Nondimensional contexts: "
            f"{len(nondimensional):,}"
        )

        print(
            f"Dimensional contexts: "
            f"{sum(c.is_dimensional for c in contexts.values()):,}"
        )

        unit_engine = XBRLUnitEngine(context_engine)

        supported_units = sum(
            unit.is_supported
            for unit in unit_engine.units.values()
        )

        reference_count, invalid_references = (
            unit_engine.validate_fact_references()
        )

        print("\nMEASUREMENT UNITS")

        print(f"Total units: {len(unit_engine.units)}")
        print(f"Supported units: {supported_units}")

        print(
            f"Fact unit references: "
            f"{reference_count:,}"
        )

        print(
            f"Invalid unit references: "
            f"{len(invalid_references):,}"
        )

        fact_engine = XBRLFactEngine(
            context_engine,
            unit_engine,
            cik=CIK,
            accession_number=ACCESSION,
            document_sha256=document_hash,
        )

        print("\nFINANCIAL FACT EXTRACTION")

        print(
            f"Numeric financial facts: "
            f"{len(fact_engine.facts):,}"
        )

        target_tags = {
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet",
            "CostOfRevenue",
            "CostOfGoodsAndServicesSold",
            "CashAndCashEquivalentsAtCarryingValue",
            "LongTermDebtNoncurrent",
            "AccountsPayableCurrent",
            "AccountsReceivableNetCurrent",
            "MarketableSecuritiesCurrent",
        }

        print("\nFY2025 PRIORITY FINANCIAL FACTS")

        matched = 0

        for fact in fact_engine.facts:

            if fact.taxonomy != "us-gaap":
                continue

            if fact.xbrl_tag not in target_tags:
                continue

            if not fact.context.is_nondimensional_candidate:
                continue

            if fact.canonical_unit != "USD":
                continue

            if str(fact.context.period_end) != "2025-09-27":
                continue

            print(
                f"{fact.xbrl_tag}\n"
                f"  Value: {fact.value:,} USD\n"
                f"  Start: {fact.context.period_start}\n"
                f"  End: {fact.context.period_end}\n"
                f"  Context: {fact.context.context_id}\n"
            )

            matched += 1

        print(f"Priority facts discovered: {matched}")

        print("\nNETWORK AND CACHE SUMMARY")
        print(f"Network requests: {client.network_requests}")
        print(f"Cache hits: {client.cache_hits}")

        if invalid_references:
            raise ValueError(
                "Invalid unit references detected."
            )

        if not fact_engine.facts:
            raise ValueError(
                "No financial facts extracted."
            )

        if matched == 0:
            raise ValueError(
                "No priority financial facts discovered."
            )

        print("\nVALIDATION SUMMARY")
        print("Extracted XML retrieval: PASSED")
        print("Document integrity: PASSED")
        print("Accounting context parsing: PASSED")
        print("Measurement unit parsing: PASSED")
        print("Numeric fact extraction: PASSED")
        print("Priority financial fact discovery: PASSED")
        print("Mapping policies modified: 0")
        print("Evidence approvals: 0")
        print("Database records inserted: 0")

        print(
            "\nExtracted XBRL compatibility test: "
            "COMPLETED"
        )


if __name__ == "__main__":
    main()
