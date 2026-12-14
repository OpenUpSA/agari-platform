"""The object-storage client against a real S3-compatible server (MinIO in CI)."""

from __future__ import annotations

import io
import urllib.request
import uuid
from io import StringIO

import pytest
from django.core.management import call_command

from apps.core.enums import FileType
from apps.storage.s3 import ObjectStorageError
from apps.submissions.models import Submission, SubmissionFile

pytestmark = pytest.mark.django_db


def _fetch(url: str) -> bytes:
    # The test server is local; never send it through an HTTP(S) proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=10) as response:
        return response.read()


def test_objects_round_trip(live_storage):
    key = uuid.uuid4()

    name = live_storage.put_object(key, b">ISO-1\nACGT\n", content_type="text/plain")

    assert name == str(key)
    assert live_storage.object_exists(key)
    assert live_storage.get_object_bytes(key) == b">ISO-1\nACGT\n"
    target = io.BytesIO()
    live_storage.get_object_to_file(key, target)
    assert target.getvalue() == b">ISO-1\nACGT\n"

    live_storage.delete_object(key)
    assert not live_storage.object_exists(key)
    live_storage.delete_object(key)  # already gone is not an error


def test_streamed_uploads_and_listing(live_storage):
    keys = {uuid.uuid4() for _ in range(3)}
    for key in keys:
        live_storage.put_object(key, io.BytesIO(b"x" * 1024))

    listed = dict(live_storage.iter_objects())

    assert set(listed) == {str(key) for key in keys}
    assert all(modified.tzinfo for modified in listed.values())


def test_a_presigned_url_downloads_the_object(live_storage):
    key = uuid.uuid4()
    live_storage.put_object(key, b"sequence")

    url = live_storage.presigned_get_url(key, expires_in_hours=1)

    assert _fetch(url) == b"sequence"


def test_missing_objects_and_buckets_are_reported(live_storage, settings):
    with pytest.raises(ObjectStorageError):
        live_storage.get_object_bytes(uuid.uuid4())
    with pytest.raises(ObjectStorageError):
        live_storage.get_object_to_file(uuid.uuid4(), io.BytesIO())

    assert live_storage.bucket_exists()
    settings.OBJECT_STORAGE_BUCKET = f"agari-test-missing-{uuid.uuid4().hex[:8]}"
    assert not live_storage.bucket_exists()
    with pytest.raises(ObjectStorageError):
        live_storage.put_object(uuid.uuid4(), b"x")
    with pytest.raises(ObjectStorageError):
        list(live_storage.iter_objects())
    with pytest.raises(ObjectStorageError, match="Failed to delete"):
        live_storage.delete_object(uuid.uuid4())


def test_deleting_an_absent_object_is_not_an_error(live_storage):
    live_storage.ensure_bucket()  # already there: nothing to do
    live_storage.delete_object(uuid.uuid4())


def test_delete_orphans_removes_objects_no_row_refers_to(live_storage, project):
    submission = Submission.objects.create(project=project, submission_name="S")
    known, orphan = uuid.uuid4(), uuid.uuid4()
    for key in (known, orphan):
        live_storage.put_object(key, b"x")
    SubmissionFile.objects.create(
        submission=submission,
        object_id=known,
        filename="isolates.tsv",
        file_type=FileType.TSV,
        file_size=1,
    )
    out = StringIO()

    # Everything is younger than the default day; a negative age lists all.
    call_command("delete_orphans", "--min-age-hours", "-1", stdout=out)

    assert str(orphan) in out.getvalue()
    assert str(known) not in out.getvalue()
    assert not live_storage.object_exists(orphan)
    assert live_storage.object_exists(known)
