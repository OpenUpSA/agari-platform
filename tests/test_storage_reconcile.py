"""The storage reconcile library and the ``reconcile`` / ``delete_orphans`` commands."""

from __future__ import annotations

import io
import uuid
from datetime import timedelta

import pytest
from botocore.exceptions import ClientError
from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.core.enums import FileType
from apps.search.reconcile import ReconcileReport
from apps.storage import s3
from apps.storage.management.commands import reconcile as reconcile_cmd
from apps.storage.reconcile import delete_orphans, reconcile_storage
from apps.submissions.models import SubmissionFile

pytestmark = pytest.mark.django_db


# --------------------------------------------------------------------------
# s3.iter_objects (the bucket listing the reconcile scans sit on)
# --------------------------------------------------------------------------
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


# --------------------------------------------------------------------------
# reconcile_storage (report only)
# --------------------------------------------------------------------------
def _file(submission, object_id):
    return SubmissionFile.objects.create(
        submission=submission, filename="a.fa", file_type=FileType.FASTA, object_id=object_id
    )


def test_reconcile_names_old_orphans_and_missing_blobs(monkeypatch, project, user_factory):
    submission = project.submissions.create(submission_name="S", user=user_factory())
    kept = uuid.uuid4()
    ghost = uuid.uuid4()  # referenced by a row, but absent from the bucket
    _file(submission, kept)
    _file(submission, ghost)

    old = timezone.now() - timedelta(days=3)
    orphan = str(uuid.uuid4())
    listing = [
        (str(kept), old),  # referenced -> fine
        (orphan, old),  # old, unreferenced -> MinIO orphan
        (str(uuid.uuid4()), timezone.now()),  # young, unreferenced -> ignored
    ]
    monkeypatch.setattr(s3, "iter_objects", lambda: iter(listing))

    report = reconcile_storage()

    assert report.checked_objects == 3
    assert report.checked_rows == 2
    assert [key for key, _ in report.orphans] == [orphan]
    assert report.missing == [str(ghost)]
    assert report.drift == 2


def test_reconcile_soft_deleted_isolate_still_protects_its_object(
    monkeypatch, project, user_factory
):
    # A soft-deleted isolate still references its object, so that object must
    # not be called an orphan. _referenced_object_ids uses _base_manager, which
    # keeps this true even if the default manager is later made to hide them.
    submission = project.submissions.create(submission_name="S", user=user_factory())
    kept = uuid.uuid4()
    isolate = submission.isolates.create(object_id=kept, isolate_id="VC-1")
    isolate.delete()  # soft delete: deleted_at set, row and object_id kept

    old = timezone.now() - timedelta(days=3)
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([(str(kept), old)]))

    report = reconcile_storage()

    assert report.drift == 0  # present in the bucket and still referenced


def test_reconcile_clean_bucket(monkeypatch):
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([]))
    report = reconcile_storage()
    assert report.drift == 0


# --------------------------------------------------------------------------
# delete_orphans (destructive library + command)
# --------------------------------------------------------------------------
def test_delete_orphans_deletes_valid_keys_and_skips_foreign(monkeypatch):
    old = timezone.now() - timedelta(days=2)
    good = str(uuid.uuid4())
    foreign = "someone-elses-object"
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([(good, old), (foreign, old)]))
    removed = []
    monkeypatch.setattr(s3, "delete_object", lambda key: removed.append(str(key)))

    deleted, skipped, report = delete_orphans()

    assert deleted == [good]
    assert skipped == [foreign]
    assert removed == [good]
    assert report.drift == 2  # both are orphans; one is just not deletable


def test_delete_orphans_dry_run_touches_nothing(monkeypatch):
    old = timezone.now() - timedelta(days=2)
    good = str(uuid.uuid4())
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([(good, old)]))

    def fail(key):
        raise AssertionError("dry run must not delete")

    monkeypatch.setattr(s3, "delete_object", fail)

    deleted, skipped, _ = delete_orphans(dry_run=True)
    assert deleted == [good]
    assert skipped == []


def test_delete_orphans_command_reports(monkeypatch, project, user_factory):
    submission = project.submissions.create(submission_name="S", user=user_factory())
    ghost = uuid.uuid4()
    _file(submission, ghost)  # a missing-blob row, to prove the warning
    old = timezone.now() - timedelta(days=2)
    good = str(uuid.uuid4())
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([(good, old)]))
    monkeypatch.setattr(s3, "delete_object", lambda key: None)
    out = io.StringIO()

    call_command("delete_orphans", stdout=out)

    text = out.getvalue()
    assert f"Deleted: {good}" in text
    assert "1 orphan object(s) deleted, 0 skipped" in text
    assert "1 row(s) still reference a missing object" in text


def test_delete_orphans_command_skips_foreign_object(monkeypatch):
    old = timezone.now() - timedelta(days=2)
    good = str(uuid.uuid4())
    foreign = "someone-elses-object"
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([(good, old), (foreign, old)]))
    monkeypatch.setattr(s3, "delete_object", lambda key: None)
    out = io.StringIO()

    call_command("delete_orphans", stdout=out)

    text = out.getvalue()
    assert f"Deleted: {good}" in text
    assert f"Skipped (not a recognised object key): {foreign}" in text
    assert "1 orphan object(s) deleted, 1 skipped" in text


def test_delete_orphans_command_dry_run(monkeypatch):
    old = timezone.now() - timedelta(days=2)
    good = str(uuid.uuid4())
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([(good, old)]))
    out = io.StringIO()

    call_command("delete_orphans", "--dry-run", stdout=out)

    assert f"Would delete: {good}" in out.getvalue()
    assert "1 orphan object(s) to delete" in out.getvalue()


def test_delete_orphans_command_wraps_storage_errors(monkeypatch):
    def broken():
        raise s3.ObjectStorageError("no endpoint")

    monkeypatch.setattr(s3, "iter_objects", broken)
    with pytest.raises(CommandError, match="no endpoint"):
        call_command("delete_orphans")


# --------------------------------------------------------------------------
# reconcile (the nightly wrapper, by side)
# --------------------------------------------------------------------------
def _clean_es():
    return ReconcileReport(checked=5)


def test_reconcile_command_all_match(monkeypatch, settings):
    settings.ELASTICSEARCH_URL = "http://es:9200"
    monkeypatch.setattr(reconcile_cmd, "reconcile_search", lambda *, dry_run: _clean_es())
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([]))
    out = io.StringIO()

    call_command("reconcile", stdout=out)

    text = out.getvalue()
    assert "Elasticsearch : 0 missing" in text
    assert "MinIO         : 0 orphan" in text
    assert "Postgres      : 0 row(s)" in text
    assert "All stores match the database." in text


def test_reconcile_command_reports_drift_each_side(monkeypatch, settings, project, user_factory):
    settings.ELASTICSEARCH_URL = "http://es:9200"
    es = ReconcileReport(checked=1)
    es.note("missing", ["x"])
    monkeypatch.setattr(reconcile_cmd, "reconcile_search", lambda *, dry_run: es)

    submission = project.submissions.create(submission_name="S", user=user_factory())
    ghost = uuid.uuid4()
    _file(submission, ghost)
    old = timezone.now() - timedelta(days=2)
    orphan = str(uuid.uuid4())
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([(orphan, old)]))
    out = io.StringIO()

    call_command("reconcile", stdout=out)

    text = out.getvalue()
    assert "Elasticsearch : 1 missing" in text
    assert "MinIO         : 1 orphan object(s)" in text
    assert orphan in text
    assert "Postgres      : 1 row(s)" in text
    assert str(ghost) in text
    assert "delete_orphans" in text
    assert "lost primary data" in text
    assert "Total drift: 3" in text


def test_reconcile_command_skips_es_when_unconfigured(monkeypatch, settings):
    settings.ELASTICSEARCH_URL = ""
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([]))
    out = io.StringIO()

    call_command("reconcile", stdout=out)

    assert "Elasticsearch: not configured; skipped." in out.getvalue()
    assert "All stores match the database." in out.getvalue()


def test_reconcile_command_dry_run_labels_es(monkeypatch, settings):
    settings.ELASTICSEARCH_URL = "http://es:9200"
    es = ReconcileReport(checked=1)
    es.note("stale", ["y"])
    monkeypatch.setattr(reconcile_cmd, "reconcile_search", lambda *, dry_run: es)
    monkeypatch.setattr(s3, "iter_objects", lambda: iter([]))
    out = io.StringIO()

    call_command("reconcile", "--dry-run", stdout=out)

    assert "dry run, not repaired" in out.getvalue()


def test_reconcile_command_collects_failures(monkeypatch, settings):
    settings.ELASTICSEARCH_URL = "http://es:9200"

    def boom(*, dry_run):
        raise RuntimeError("cluster down")

    monkeypatch.setattr(reconcile_cmd, "reconcile_search", boom)

    def broken():
        raise s3.ObjectStorageError("bucket down")

    monkeypatch.setattr(s3, "iter_objects", broken)

    with pytest.raises(CommandError, match="Elasticsearch: cluster down; storage: bucket down"):
        call_command("reconcile")
