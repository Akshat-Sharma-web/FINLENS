
import hashlib
import stat
import warnings

from zipfile import (
    ZipFile,
    ZipInfo,
    BadZipFile,
    ZIP_DEFLATED,
)

import pytest

from src.ingestion.xbrl_package import XBRLPackage


@pytest.fixture
def create_archive(tmp_path):
    def create(members):
        path = tmp_path / "test-xbrl.zip"

        with ZipFile(
            path,
            "w",
            compression=ZIP_DEFLATED,
        ) as archive:

            for name, content in members:
                archive.writestr(name, content)

        checksum = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()

        return path, checksum

    return create


@pytest.fixture
def valid_archive(create_archive):
    return create_archive([
        ("company.xml", b"<xbrl>test</xbrl>"),
        ("company_cal.xml", b"<calculation/>"),
        ("company_def.xml", b"<definition/>"),
        ("company_lab.xml", b"<labels/>"),
        ("company_pre.xml", b"<presentation/>"),
        ("company.xsd", b"<schema/>"),
    ])


@pytest.fixture
def package(valid_archive):
    path, checksum = valid_archive

    return XBRLPackage(
        path,
        expected_sha256=checksum,
    )


def test_valid_package(package):
    assert len(package.documents) == 6
    assert package.archive_size > 0
    assert package.total_uncompressed_size > 0


def test_package_checksum(package, valid_archive):
    _, checksum = valid_archive

    assert package.package_sha256 == checksum


def test_invalid_package_checksum(valid_archive):
    path, _ = valid_archive

    with pytest.raises(
        ValueError,
        match="package checksum mismatch",
    ):
        XBRLPackage(
            path,
            expected_sha256="0" * 64,
        )


@pytest.mark.parametrize(
    "checksum",
    [
        "",
        "invalid",
        "a" * 63,
        "A" * 64,
    ],
)
def test_invalid_checksum_format(
    valid_archive, checksum
):
    path, _ = valid_archive

    with pytest.raises(
        ValueError,
        match="Invalid expected package checksum",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_missing_archive(tmp_path):
    with pytest.raises(FileNotFoundError):
        XBRLPackage(
            tmp_path / "missing.zip",
            expected_sha256="a" * 64,
        )


def test_invalid_zip(tmp_path):
    path = tmp_path / "invalid.zip"

    content = b"not a ZIP archive"
    path.write_bytes(content)

    checksum = hashlib.sha256(
        content
    ).hexdigest()

    with pytest.raises(BadZipFile):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("company.xml", "xml_candidate"),
        ("company_cal.xml", "calculation"),
        ("company_def.xml", "definition"),
        ("company_lab.xml", "label"),
        ("company_pre.xml", "presentation"),
        ("company_ref.xml", "reference"),
        ("company.xsd", "schema"),
        ("company.htm", "html_candidate"),
        ("company.html", "html_candidate"),
        ("company.xhtml", "html_candidate"),
        ("company_CAL.XML", "calculation"),
        ("readme.txt", "other"),
    ],
)
def test_document_classification(
    filename, expected
):
    assert (
        XBRLPackage.classify_document(filename)
        == expected
    )


def test_find_documents(package):
    documents = package.find_documents(
        "xml_candidate"
    )

    assert len(documents) == 1
    assert documents[0].filename == "company.xml"


def test_missing_document_type(package):
    assert package.find_documents("reference") == ()


def test_read_document(package):
    assert package.read_document(
        "company.xml"
    ) == b"<xbrl>test</xbrl>"


def test_missing_document(package):
    with pytest.raises(
        KeyError,
        match="Document not found",
    ):
        package.read_document("missing.xml")


def test_individual_document_hashes(package):
    for document in package.documents:

        content = package.read_document(
            document.filename
        )

        assert document.sha256 == (
            hashlib.sha256(content).hexdigest()
        )

        assert document.size_bytes == len(content)


def test_total_uncompressed_size(package):
    expected = sum(
        len(package.read_document(doc.filename))
        for doc in package.documents
    )

    assert (
        package.total_uncompressed_size
        == expected
    )


@pytest.mark.parametrize(
    "filename",
    [
        "../company.xml",
        "/company.xml",
        "folder/company.xml",
        "folder\\company.xml",
        "company..xml",
        "C:/company.xml",
    ],
)
def test_unsafe_member_names(
    create_archive, filename
):
    path, checksum = create_archive([
        (filename, b"test"),
    ])

    with pytest.raises(
        ValueError,
        match="Unsafe archive member",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_directory_member(create_archive):
    path, checksum = create_archive([
        ("folder/", b""),
    ])

    with pytest.raises(ValueError):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_duplicate_members(create_archive):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)

        path, checksum = create_archive([
            ("company.xml", b"first"),
            ("company.xml", b"second"),
        ])

    with pytest.raises(
        ValueError,
        match="Duplicate archive member",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_case_insensitive_duplicates(create_archive):
    path, checksum = create_archive([
        ("company.xml", b"first"),
        ("COMPANY.XML", b"second"),
    ])

    with pytest.raises(
        ValueError,
        match="Duplicate archive member",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_symbolic_link_member(create_archive):
    info = ZipInfo("link.xml")
    info.create_system = 3

    info.external_attr = (
        (stat.S_IFLNK | 0o777) << 16
    )

    path, checksum = create_archive([
        (info, b"target.xml"),
    ])

    with pytest.raises(
        ValueError,
        match="Symbolic links",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_encrypted_member():
    info = ZipInfo("encrypted.xml")
    info.flag_bits = 0x1

    with pytest.raises(
        ValueError,
        match="Encrypted members",
    ):
        XBRLPackage.validate_member(info)


def test_empty_archive(create_archive):
    path, checksum = create_archive([])

    with pytest.raises(
        ValueError,
        match="Empty XBRL package",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_archive_size_limit(
    valid_archive, monkeypatch
):
    path, checksum = valid_archive

    monkeypatch.setattr(
        "src.ingestion.xbrl_package.MAX_ARCHIVE_BYTES",
        10,
    )

    with pytest.raises(
        ValueError,
        match="Compressed archive exceeds size limit",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_member_size_limit(
    create_archive, monkeypatch
):
    path, checksum = create_archive([
        ("company.xml", b"x" * 100),
    ])

    monkeypatch.setattr(
        "src.ingestion.xbrl_package.MAX_MEMBER_BYTES",
        50,
    )

    with pytest.raises(
        ValueError,
        match="Member exceeds size limit",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_total_uncompressed_limit(
    create_archive, monkeypatch
):
    path, checksum = create_archive([
        ("first.xml", b"x" * 60),
        ("second.xml", b"y" * 60),
    ])

    monkeypatch.setattr(
        "src.ingestion.xbrl_package.MAX_UNCOMPRESSED_BYTES",
        100,
    )

    with pytest.raises(
        ValueError,
        match="Total uncompressed size exceeds limit",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_member_count_limit(
    valid_archive, monkeypatch
):
    path, checksum = valid_archive

    monkeypatch.setattr(
        "src.ingestion.xbrl_package.MAX_ARCHIVE_MEMBERS",
        3,
    )

    with pytest.raises(
        ValueError,
        match="Archive member count exceeds limit",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_compression_ratio_limit(
    create_archive, monkeypatch
):
    path, checksum = create_archive([
        ("company.xml", b"x" * 10000),
    ])

    monkeypatch.setattr(
        "src.ingestion.xbrl_package.MAX_COMPRESSION_RATIO",
        10,
    )

    with pytest.raises(
        ValueError,
        match="Excessive compression ratio",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_invalid_compressed_size():
    info = ZipInfo("company.xml")
    info.file_size = 100
    info.compress_size = 0

    with pytest.raises(
        ValueError,
        match="Invalid compressed member size",
    ):
        XBRLPackage.validate_member(info)


def test_crc_corruption(tmp_path):
    path = tmp_path / "corrupted.zip"

    original = b"UNIQUE_TEST_CONTENT_12345"

    with ZipFile(path, "w") as archive:
        archive.writestr(
            "company.xml",
            original,
        )

    content = path.read_bytes()

    assert content.count(original) == 1

    corrupted = content.replace(
        original,
        b"X" * len(original),
        1,
    )

    path.write_bytes(corrupted)

    checksum = hashlib.sha256(
        corrupted
    ).hexdigest()

    with pytest.raises(
        BadZipFile,
        match="Bad CRC",
    ):
        XBRLPackage(
            path,
            expected_sha256=checksum,
        )


def test_no_disk_extraction(
    valid_archive, tmp_path
):
    path, checksum = valid_archive

    before = set(tmp_path.rglob("*"))

    XBRLPackage(
        path,
        expected_sha256=checksum,
    )

    after = set(tmp_path.rglob("*"))

    assert before == after
