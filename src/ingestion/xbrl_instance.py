
import json

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from defusedxml.ElementTree import fromstring

from src.ingestion.filing_archive import FilingArchiveClient
from src.ingestion.xbrl_package import XBRLPackage


XBRL_ROOT = "{http://www.xbrl.org/2003/instance}xbrl"


@dataclass(frozen=True)
class XBRLInstance:

    cik: str
    accession_number: str
    filename: str
    content: bytes
    document_sha256: str
    retrieval_method: str
    source_url: str


class XBRLInstanceLoader:

    def __init__(self, client):

        self.client = client

    @staticmethod
    def is_xbrl_instance(content):

        root = fromstring(
            content,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )

        return root.tag == XBRL_ROOT

    def load(self, cik, accession):

        cik = self.client.normalize_cik(cik)

        package_path, package_metadata = (
            self.client.get_xbrl_package(
                cik,
                accession,
            )
        )

        package = XBRLPackage(
            package_path,
            expected_sha256=package_metadata["sha256"],
        )

        valid_instances = []

        for document in package.find_documents(
            "xml_candidate"
        ):

            content = package.read_document(
                document.filename
            )

            if self.is_xbrl_instance(content):

                valid_instances.append(
                    XBRLInstance(
                        cik=cik,
                        accession_number=accession,
                        filename=document.filename,
                        content=content,
                        document_sha256=sha256(
                            content
                        ).hexdigest(),
                        retrieval_method="traditional_xbrl",
                        source_url=package_metadata[
                            "source_url"
                        ],
                    )
                )

        if len(valid_instances) == 1:

            return valid_instances[0]

        if len(valid_instances) > 1:

            raise ValueError(
                "Multiple traditional XBRL instances found."
            )

        index_path, index_metadata = (
            self.client.get_document(
                cik,
                accession,
                "index.json",
            )
        )

        index_content = Path(index_path).read_bytes()

        if (
            sha256(index_content).hexdigest()
            != index_metadata["sha256"]
        ):

            raise ValueError(
                "Filing index checksum mismatch."
            )

        index = json.loads(index_content)

        candidates = sorted({
            item["name"]
            for item in index["directory"]["item"]
            if item["name"].lower().endswith(
                ("_htm.xml", "_html.xml")
            )
        })

        extracted_instances = []

        for filename in candidates:

            path, metadata = self.client.get_document(
                cik,
                accession,
                filename,
            )

            content = Path(path).read_bytes()

            document_hash = sha256(
                content
            ).hexdigest()

            if document_hash != metadata["sha256"]:

                raise ValueError(
                    "Extracted instance checksum mismatch."
                )

            if len(content) != metadata["size_bytes"]:

                raise ValueError(
                    "Extracted instance size mismatch."
                )

            if not self.is_xbrl_instance(content):

                continue

            extracted_instances.append(
                XBRLInstance(
                    cik=cik,
                    accession_number=accession,
                    filename=filename,
                    content=content,
                    document_sha256=document_hash,
                    retrieval_method="sec_extracted_xbrl",
                    source_url=metadata["source_url"],
                )
            )

        if len(extracted_instances) != 1:

            raise ValueError(
                "Expected exactly one SEC-extracted "
                "XBRL instance. "
                f"Found {len(extracted_instances)}."
            )

        return extracted_instances[0]


def main():

    from src.preprocessing.xbrl_context import (
        XBRLContextEngine,
    )

    from src.preprocessing.xbrl_units import (
        XBRLUnitEngine,
    )

    from src.preprocessing.xbrl_facts import (
        XBRLFactEngine,
    )

    filings = [
        (
            "DE",
            "0000315189",
            "0001104659-15-014162",
            "traditional_xbrl",
        ),
        (
            "AAPL",
            "0000320193",
            "0000320193-25-000079",
            "sec_extracted_xbrl",
        ),
    ]

    print("=" * 70)
    print("UNIFIED XBRL INSTANCE RETRIEVAL")
    print("=" * 70)

    with FilingArchiveClient() as client:

        loader = XBRLInstanceLoader(client)

        for ticker, cik, accession, expected in filings:

            instance = loader.load(
                cik,
                accession,
            )

            contexts = XBRLContextEngine(
                instance.content
            )

            units = XBRLUnitEngine(contexts)

            facts = XBRLFactEngine(
                contexts,
                units,
                cik=instance.cik,
                accession_number=instance.accession_number,
                document_sha256=instance.document_sha256,
            )

            print(f"\nCOMPANY: {ticker}")
            print("-" * 70)

            print(f"CIK: {instance.cik}")
            print(f"Accession: {instance.accession_number}")
            print(f"Document: {instance.filename}")
            print(f"Method: {instance.retrieval_method}")
            print(f"SHA-256: {instance.document_sha256}")
            print(f"Document size: {len(instance.content):,}")
            print(f"Contexts: {len(contexts.contexts):,}")
            print(f"Units: {len(units.units):,}")
            print(f"Numeric facts: {len(facts.facts):,}")

            if instance.retrieval_method != expected:

                raise ValueError(
                    "Unexpected retrieval method."
                )

            if not facts.facts:

                raise ValueError(
                    "No numeric facts extracted."
                )

            print("Compatibility: PASSED")

        print("\nNETWORK AND CACHE SUMMARY")
        print(f"Network requests: {client.network_requests}")
        print(f"Cache hits: {client.cache_hits}")

        print("\nVALIDATION SUMMARY")
        print("Traditional XBRL retrieval: PASSED")
        print("Modern XBRL retrieval: PASSED")
        print("Document integrity: PASSED")
        print("Financial fact extraction: PASSED")
        print("Evidence approvals: 0")
        print("Database records inserted: 0")

        print(
            "\nUnified XBRL instance retrieval: COMPLETED"
        )


if __name__ == "__main__":
    main()
