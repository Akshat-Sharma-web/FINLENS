
import hashlib
import io
import json

from unittest.mock import Mock
from zipfile import ZipFile

import pytest
import requests

from src.ingestion.filing_archive import (
    FilingArchiveClient,
)


CIK = "0000315189"
ACCESSION = "0001104659-15-014162"
PACKAGE = f"{ACCESSION}-xbrl.zip"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.ingestion.filing_archive.dotenv_values",
        lambda path: {
            "SEC_USER_AGENT": "FINLENS tests@finlens.test",
            "SEC_REQUESTS_PER_SECOND": "5",
            "SEC_REQUEST_TIMEOUT": "30",
        },
    )

    monkeypatch.setattr(
        "src.ingestion.filing_archive.time.sleep",
        lambda seconds: None,
    )

    with FilingArchiveClient(
        cache_dir=tmp_path
    ) as archive_client:

        archive_client.rate_limit = Mock()

        yield archive_client


@pytest.fixture
def zip_content():
    buffer = io.BytesIO()

    with ZipFile(buffer, "w") as archive:
        archive.writestr(
            "de-20150131.xml",
            "<xbrl>synthetic test</xbrl>",
        )

    return buffer.getvalue()


@pytest.fixture
def index_content():
    return json.dumps({
        "directory": {
            "item": [
                {"name": PACKAGE},
                {"name": "de-20150131.xml"},
            ]
        }
    }).encode("utf-8")


def mock_response(status, content=b""):
    response = Mock()

    response.status_code = status

    response.__enter__ = Mock(
        return_value=response
    )

    response.__exit__ = Mock(
        return_value=False
    )

    response.iter_content.return_value = [
        content
    ]

    if status >= 400:
        response.raise_for_status.side_effect = (
            requests.HTTPError(str(status))
        )

    return response


@pytest.mark.parametrize(
    "value,expected",
    [
        ("315189", CIK),
        (315189, CIK),
        (CIK, CIK),
    ],
)
def test_normalize_cik(client, value, expected):
    assert client.normalize_cik(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "abc",
        "0000000000",
        "12345678901",
        "../315189",
    ],
)
def test_invalid_cik(client, value):
    with pytest.raises(ValueError):
        client.normalize_cik(value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "invalid",
        "000110465915014162",
        "../0001104659-15-014162",
    ],
)
def test_invalid_accession(client, value):
    with pytest.raises(ValueError):
        client.validate_accession(value)


@pytest.mark.parametrize(
    "filename",
    [
        "../file.xml",
        "/file.xml",
        "folder/file.xml",
        "folder\\file.xml",
        "file..xml",
        "https://example.com/file.xml",
        "",
    ],
)
def test_unsafe_filename(client, filename):
    with pytest.raises(ValueError):
        client.validate_filename(filename)


def test_document_url(client):
    url = client.document_url(
        CIK,
        ACCESSION,
        PACKAGE,
    )

    assert url == (
        "https://www.sec.gov/Archives/edgar/data/"
        "315189/000110465915014162/"
        f"{PACKAGE}"
    )


def test_document_download(client, zip_content):
    client.session.get = Mock(
        return_value=mock_response(
            200, zip_content
        )
    )

    path, metadata = client.get_document(
        CIK,
        ACCESSION,
        PACKAGE,
    )

    assert path.read_bytes() == zip_content

    assert metadata["sha256"] == (
        hashlib.sha256(zip_content).hexdigest()
    )

    assert metadata["size_bytes"] == len(zip_content)
    assert metadata["cik"] == CIK
    assert metadata["accession_number"] == ACCESSION
    assert client.network_requests == 1
    assert client.cache_hits == 0


def test_cache_reuse(client, zip_content):
    client.session.get = Mock(
        return_value=mock_response(
            200, zip_content
        )
    )

    first_path, first_metadata = client.get_document(
        CIK, ACCESSION, PACKAGE
    )

    second_path, second_metadata = client.get_document(
        CIK, ACCESSION, PACKAGE
    )

    assert first_path == second_path
    assert first_metadata == second_metadata
    assert client.network_requests == 1
    assert client.cache_hits == 1

    client.session.get.assert_called_once()


def test_corrupted_cache(client, zip_content):
    client.session.get = Mock(
        return_value=mock_response(
            200, zip_content
        )
    )

    path, _ = client.get_document(
        CIK, ACCESSION, PACKAGE
    )

    path.write_bytes(b"corrupted")

    with pytest.raises(
        ValueError,
        match="checksum mismatch",
    ):
        client.get_document(
            CIK, ACCESSION, PACKAGE
        )

    assert client.network_requests == 1


def test_incomplete_cache(client, zip_content):
    directory = client.filing_directory(
        CIK, ACCESSION
    )

    directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    (directory / PACKAGE).write_bytes(
        zip_content
    )

    with pytest.raises(
        ValueError,
        match="Incomplete archive cache",
    ):
        client.get_document(
            CIK, ACCESSION, PACKAGE
        )

    assert client.network_requests == 0


@pytest.mark.parametrize(
    "field,value,error",
    [
        ("size_bytes", 0, "size mismatch"),
        (
            "source_url",
            "https://example.com/file.zip",
            "source mismatch",
        ),
    ],
)
def test_invalid_cache_metadata(
    client, zip_content, field, value, error
):
    client.session.get = Mock(
        return_value=mock_response(
            200, zip_content
        )
    )

    path, metadata = client.get_document(
        CIK, ACCESSION, PACKAGE
    )

    metadata[field] = value

    metadata_path = path.parent / (
        PACKAGE + ".metadata.json"
    )

    metadata_path.write_text(
        json.dumps(metadata),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=error):
        client.get_document(
            CIK, ACCESSION, PACKAGE
        )


def test_invalid_zip_response(client):
    client.session.get = Mock(
        return_value=mock_response(
            200, b"<html>Error</html>"
        )
    )

    with pytest.raises(
        ValueError,
        match="Invalid ZIP response",
    ):
        client.get_document(
            CIK, ACCESSION, PACKAGE
        )


def test_invalid_json_response(client):
    client.session.get = Mock(
        return_value=mock_response(
            200, b"invalid json"
        )
    )

    with pytest.raises(json.JSONDecodeError):
        client.get_document(
            CIK, ACCESSION, "index.json"
        )


def test_empty_response(client):
    client.session.get = Mock(
        return_value=mock_response(200)
    )

    with pytest.raises(
        ValueError,
        match="Empty SEC archive response",
    ):
        client.request_bytes(
            client.document_url(
                CIK, ACCESSION, PACKAGE
            )
        )


@pytest.mark.parametrize(
    "status,error",
    [
        (403, PermissionError),
        (429, RuntimeError),
        (404, requests.HTTPError),
    ],
)
def test_non_retryable_response(
    client, status, error
):
    client.session.get = Mock(
        return_value=mock_response(status)
    )

    with pytest.raises(error):
        client.request_bytes(
            client.document_url(
                CIK, ACCESSION, PACKAGE
            )
        )

    assert client.network_requests == 1


def test_server_error_retry(client, zip_content):
    client.session.get = Mock(
        side_effect=[
            mock_response(503),
            mock_response(200, zip_content),
        ]
    )

    content = client.request_bytes(
        client.document_url(
            CIK, ACCESSION, PACKAGE
        )
    )

    assert content == zip_content
    assert client.network_requests == 2


def test_timeout_retry(client, zip_content):
    client.session.get = Mock(
        side_effect=[
            requests.Timeout(),
            mock_response(200, zip_content),
        ]
    )

    content = client.request_bytes(
        client.document_url(
            CIK, ACCESSION, PACKAGE
        )
    )

    assert content == zip_content
    assert client.network_requests == 2


def test_retry_limit(client):
    client.session.get = Mock(
        side_effect=requests.Timeout()
    )

    with pytest.raises(requests.Timeout):
        client.request_bytes(
            client.document_url(
                CIK, ACCESSION, PACKAGE
            )
        )

    assert client.network_requests == 4


def test_file_size_limit(client, monkeypatch):
    monkeypatch.setattr(
        "src.ingestion.filing_archive.MAX_FILE_BYTES",
        10,
    )

    client.session.get = Mock(
        return_value=mock_response(
            200, b"x" * 11
        )
    )

    with pytest.raises(
        ValueError,
        match="exceeds size limit",
    ):
        client.request_bytes(
            client.document_url(
                CIK, ACCESSION, PACKAGE
            )
        )


def test_filing_index(client, index_content):
    client.session.get = Mock(
        return_value=mock_response(
            200, index_content
        )
    )

    items = client.get_filing_index(
        CIK, ACCESSION
    )

    assert len(items) == 2
    assert items[0]["name"] == PACKAGE


def test_xbrl_package_discovery(
    client, index_content, zip_content
):
    client.session.get = Mock(
        side_effect=[
            mock_response(200, index_content),
            mock_response(200, zip_content),
        ]
    )

    path, metadata = client.get_xbrl_package(
        CIK, ACCESSION
    )

    assert path.name == PACKAGE
    assert metadata["filename"] == PACKAGE
    assert client.network_requests == 2


@pytest.mark.parametrize(
    "items",
    [
        [{"name": "filing.htm"}],
        [
            {"name": "first-xbrl.zip"},
            {"name": "second-xbrl.zip"},
        ],
    ],
)
def test_ambiguous_package_discovery(
    client, items
):
    content = json.dumps({
        "directory": {"item": items}
    }).encode("utf-8")

    client.session.get = Mock(
        return_value=mock_response(
            200, content
        )
    )

    with pytest.raises(
        ValueError,
        match="Expected one XBRL package",
    ):
        client.get_xbrl_package(
            CIK, ACCESSION
        )


def test_atomic_write(client, tmp_path):
    path = tmp_path / "test" / "document.xml"

    client.atomic_write(path, b"original")
    assert path.read_bytes() == b"original"

    client.atomic_write(path, b"updated")
    assert path.read_bytes() == b"updated"

    assert len(list(path.parent.iterdir())) == 1
