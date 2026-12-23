
import argparse
import hashlib
import io
import re
import stat

from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from src.ingestion.filing_archive import (
    FilingArchiveClient,
)


MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_MEMBER_BYTES = 50 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 250
MAX_COMPRESSION_RATIO = 1000


@dataclass(frozen=True)
class XBRLDocument:
    filename: str
    document_type: str
    size_bytes: int
    compressed_size: int
    sha256: str
    crc32: str


class XBRLPackage:

    def __init__(
        self,
        path,
        *,
        expected_sha256,
    ):
        self.path = Path(path)

        if not re.fullmatch(
            r"[0-9a-f]{64}",
            expected_sha256,
        ):
            raise ValueError(
                "Invalid expected package checksum."
            )

        if not self.path.is_file():
            raise FileNotFoundError(self.path)

        with self.path.open("rb") as source:
            content = source.read(
                MAX_ARCHIVE_BYTES + 1
            )

        if len(content) > MAX_ARCHIVE_BYTES:
            raise ValueError(
                "Compressed archive exceeds size limit."
            )

        self.package_sha256 = (
            hashlib.sha256(content).hexdigest()
        )

        if self.package_sha256 != expected_sha256:
            raise ValueError(
                "XBRL package checksum mismatch."
            )

        self.archive_size = len(content)
        self._documents = {}
        self._contents = {}

        self._inspect(content)

    @staticmethod
    def classify_document(filename):
        name = filename.lower()

        suffixes = {
            "_cal.xml": "calculation",
            "_def.xml": "definition",
            "_lab.xml": "label",
            "_pre.xml": "presentation",
            "_ref.xml": "reference",
        }

        for suffix, document_type in suffixes.items():
            if name.endswith(suffix):
                return document_type

        if name.endswith(".xsd"):
            return "schema"

        if name.endswith((".htm", ".html", ".xhtml")):
            return "html_candidate"

        if name.endswith(".xml"):
            return "xml_candidate"

        return "other"

    @staticmethod
    def validate_member(info):
        name = info.filename

        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]*",
            name,
        ):
            raise ValueError(
                f"Unsafe archive member: {name}"
            )

        if ".." in name:
            raise ValueError(
                f"Unsafe archive member: {name}"
            )

        if info.is_dir():
            raise ValueError(
                "Directory members are unsupported."
            )

        mode = info.external_attr >> 16

        if stat.S_ISLNK(mode):
            raise ValueError(
                "Symbolic links are prohibited."
            )

        if info.flag_bits & 0x1:
            raise ValueError(
                "Encrypted members are prohibited."
            )

        if info.file_size > MAX_MEMBER_BYTES:
            raise ValueError(
                f"Member exceeds size limit: {name}"
            )

        if info.file_size > 0:
            if info.compress_size <= 0:
                raise ValueError(
                    "Invalid compressed member size."
                )

            ratio = (
                info.file_size
                / info.compress_size
            )

            if ratio > MAX_COMPRESSION_RATIO:
                raise ValueError(
                    "Excessive compression ratio."
                )

    def _inspect(self, content):
        with ZipFile(io.BytesIO(content)) as archive:

            members = archive.infolist()

            if not members:
                raise ValueError(
                    "Empty XBRL package."
                )

            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise ValueError(
                    "Archive member count exceeds limit."
                )

            names = set()
            total_size = 0

            for info in members:
                self.validate_member(info)

                normalized = info.filename.casefold()

                if normalized in names:
                    raise ValueError(
                        "Duplicate archive member."
                    )

                names.add(normalized)
                total_size += info.file_size

                if total_size > MAX_UNCOMPRESSED_BYTES:
                    raise ValueError(
                        "Total uncompressed size exceeds limit."
                    )

            actual_total = 0

            for info in members:

                with archive.open(info) as member:
                    document_content = member.read(
                        MAX_MEMBER_BYTES + 1
                    )

                if len(document_content) > MAX_MEMBER_BYTES:
                    raise ValueError(
                        "Actual member size exceeds limit."
                    )

                if len(document_content) != info.file_size:
                    raise ValueError(
                        "Archive member size mismatch."
                    )

                actual_total += len(document_content)

                if actual_total > MAX_UNCOMPRESSED_BYTES:
                    raise ValueError(
                        "Actual uncompressed size exceeds limit."
                    )

                document = XBRLDocument(
                    filename=info.filename,
                    document_type=self.classify_document(
                        info.filename
                    ),
                    size_bytes=len(document_content),
                    compressed_size=info.compress_size,
                    sha256=hashlib.sha256(
                        document_content
                    ).hexdigest(),
                    crc32=format(info.CRC, "08x"),
                )

                self._documents[
                    info.filename
                ] = document

                self._contents[
                    info.filename
                ] = document_content

    @property
    def documents(self):
        return tuple(self._documents.values())

    @property
    def total_uncompressed_size(self):
        return sum(
            document.size_bytes
            for document in self.documents
        )

    def find_documents(self, document_type):
        return tuple(
            document
            for document in self.documents
            if document.document_type == document_type
        )

    def read_document(self, filename):
        if filename not in self._contents:
            raise KeyError(
                f"Document not found: {filename}"
            )

        return self._contents[filename]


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

        print("=" * 70)
        print("SAFE XBRL PACKAGE PROCESSING")
        print("=" * 70)

        print(f"Company CIK: {metadata['cik']}")
        print(f"Accession: {args.accession}")

        print(
            f"Package SHA-256: "
            f"{package.package_sha256}"
        )

        print(
            f"Compressed size: "
            f"{package.archive_size:,} bytes"
        )

        print(
            f"Uncompressed size: "
            f"{package.total_uncompressed_size:,} bytes"
        )

        print(
            f"Documents processed: "
            f"{len(package.documents)}"
        )

        print("\nDOCUMENT INVENTORY")

        for document in package.documents:
            print(
                f"{document.document_type.upper():16} | "
                f"{document.filename:30} | "
                f"{document.size_bytes:>10,} bytes"
            )

            print(f"  SHA-256: {document.sha256}")
            print(f"  CRC32:   {document.crc32}")

        candidates = package.find_documents(
            "xml_candidate"
        )

        print("\nXBRL INSTANCE CANDIDATES")

        for document in candidates:
            print(document.filename)

        print("\nVALIDATION SUMMARY")
        print("Package SHA-256 verification: PASSED")
        print("Archive member safety checks: PASSED")
        print("Decompression limits: PASSED")
        print("Member CRC verification: PASSED")
        print("Individual document hashing: PASSED")

        print(
            f"XML instance candidates: "
            f"{len(candidates)}"
        )

        print(
            f"SEC network requests: "
            f"{client.network_requests}"
        )

        print(f"Cache hits: {client.cache_hits}")
        print("Files extracted to disk: 0")
        print("Evidence approvals created: 0")
        print("Database records inserted: 0")

        print("\nSafe XBRL package processing: PASSED")


if __name__ == "__main__":
    main()
