"""The object-store client without a server: configuration and failures."""

from __future__ import annotations

import uuid

import pytest
from botocore.stub import Stubber

from apps.storage import s3


@pytest.fixture(autouse=True)
def fresh_clients(settings, monkeypatch):
    # Never fall back to credentials from the environment running the suite.
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", "/dev/null")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/dev/null")
    settings.OBJECT_STORAGE_ACCESS_KEY = "test-access"
    settings.OBJECT_STORAGE_SECRET_KEY = "test-secret"
    s3.storage_client.cache_clear()
    yield
    s3.storage_client.cache_clear()


def test_download_links_are_signed_for_the_public_endpoint(settings):
    settings.OBJECT_STORAGE_ENDPOINT = "http://minio.internal:9000"
    settings.OBJECT_STORAGE_PUBLIC_ENDPOINT = "https://files.example.org"

    url = s3.presigned_get_url(uuid.uuid4())

    assert url.startswith("https://files.example.org/")


def test_no_link_is_signed_for_a_key_that_is_not_an_object_id(settings):
    settings.OBJECT_STORAGE_ENDPOINT = "http://minio.internal:9000"

    assert s3.presigned_get_url("../secrets") is None


def test_no_link_is_signed_without_an_endpoint(settings):
    settings.OBJECT_STORAGE_ENDPOINT = ""
    settings.OBJECT_STORAGE_PUBLIC_ENDPOINT = ""

    assert s3.presigned_get_url(uuid.uuid4()) is None
    with pytest.raises(s3.ObjectStorageError, match="not configured"):
        s3.storage_client()


def test_an_unreachable_store_raises_storage_errors(settings):
    # Nothing listens on the discard port: the connection is refused at once.
    settings.OBJECT_STORAGE_ENDPOINT = "http://127.0.0.1:9"

    with pytest.raises(s3.ObjectStorageError):
        s3.bucket_exists()
    with pytest.raises(s3.ObjectStorageError, match="Failed to delete"):
        s3.delete_object(uuid.uuid4())


def test_a_store_that_reports_a_missing_key_on_delete_is_tolerated(settings):
    """AWS and MinIO answer 204; some S3-compatible stores answer NoSuchKey."""
    settings.OBJECT_STORAGE_ENDPOINT = "http://minio.internal:9000"
    client = s3.storage_client()
    with Stubber(client) as stub:
        stub.add_client_error("delete_object", service_error_code="NoSuchKey")
        s3.delete_object(uuid.uuid4())
