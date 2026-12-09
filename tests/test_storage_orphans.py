"""``manage.py storage_orphans`` and the bucket listing behind it."""

from __future__ import annotations

import io
import uuid
from datetime import timedelta

import pytest
from botocore.exceptions import ClientError
from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.core.enums import FileType
from apps.storage import s3
from apps.submissions.models import SubmissionFile

pytestmark = pytest.mark.django_db


class FakePaginator:
    def __init__(self, pages, error=None):
        self.pages, self.error = pages, error

    def paginate(self, Bucket):  # noqa: N803 - boto3 signature
        if self.error:
            raise self.error
        return iter(self.pages)


class FakeClient:
    def __init__(self, pages, error=None):
        self.paginator = FakePaginator(pages, error)

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return self.paginator


def test_iter_objects_walks_every_page(monkeypatch):
    when = timezone.now()
    pages = [{"Contents": [{"Key": "a", "LastModified": when}]}, {}, {"Contents": []}]
    monkeypatch.setattr(s3, "storage_client", lambda: FakeClient(pages))

    assert list(s3.iter_objects()) == [("a", when)]


def test_iter_objects_wraps_client_errors(monkeypatch):
    error = ClientError({"Error": {"Code": "AccessDenied"}}, "ListObjectsV2")
    monkeypatch.setattr(s3, "storage_client", lambda: FakeClient([], error))

    with pytest.raises(s3.ObjectStorageError, match="Failed to list the bucket"):
        list(s3.iter_objects())


def test_the_report_lists_old_unreferenced_objects(monkeypatch, project, user_factory):
    submission = project.submissions.create(submission_name="S", user=user_factory())
    kept = uuid.uuid4()
    SubmissionFile.objects.create(
        submission=submission, filename="a.fa", file_type=FileType.FASTA, object_id=kept
    )
    old = timezone.now() - timedelta(days=3)
    orphan = str(uuid.uuid4())
    listing = [(str(kept), old), (orphan, old), (str(uuid.uuid4()), timezone.now())]
    monkeypatch.setattr(s3, "iter_objects", lambda: iter(listing))
    out, err = io.StringIO(), io.StringIO()

    call_command("storage_orphans", stdout=out, stderr=err)

    assert out.getvalue() == f"{orphan}\t{old.isoformat()}\n"
    assert "1 orphaned object(s) older than 24h" in err.getvalue()


def test_the_report_fails_cleanly_without_storage(monkeypatch):
    def broken():
        raise s3.ObjectStorageError("no endpoint")

    monkeypatch.setattr(s3, "iter_objects", broken)

    with pytest.raises(CommandError, match="no endpoint"):
        call_command("storage_orphans")
