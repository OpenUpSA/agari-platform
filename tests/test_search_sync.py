"""The search index follows the database.

Every write that changes what a search document says, or whether it should
exist, syncs the affected submission or project; ``reconcile_search`` repairs
whatever a sync missed. These tests drive the real write paths against the fake
Elasticsearch client in ``conftest.py``, which evaluates the queries the syncs
send.
"""

from __future__ import annotations

import uuid
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.tasks import TaskResultStatus
from django_tasks_db.models import DBTaskResult

from apps.core.enums import IsolateStatus, Privacy, SubmissionStatus
from apps.search import sync
from apps.search.backend import ElasticsearchBackend, SearchUnavailable
from apps.search.reconcile import normalise, reconcile
from apps.submissions import services
from apps.submissions.models import Isolate, Submission

pytestmark = pytest.mark.django_db


def _submission(project, status=SubmissionStatus.VALIDATED, rows=2) -> Submission:
    submission = Submission.objects.create(
        project=project, submission_name=f"S-{uuid.uuid4().hex[:6]}", status=status
    )
    isolate_status = (
        IsolateStatus.PUBLISHED if status == SubmissionStatus.PUBLISHED else IsolateStatus.VALIDATED
    )
    for row in range(1, rows + 1):
        Isolate.objects.create(
            submission=submission,
            tsv_row=row,
            isolate_id=f"{submission.submission_name}-{row}",
            isolate_data={"isolate_id": f"{submission.submission_name}-{row}", "country": "ZA"},
            object_id=uuid.uuid4(),
            status=isolate_status,
        )
    return submission


def _ids(submission) -> set[str]:
    return {str(pk) for pk in submission.isolates.values_list("pk", flat=True)}


def _indexed(search, submission) -> set[str]:
    return {
        doc_id
        for doc_id, doc in search.documents.items()
        if doc["submission_id"] == str(submission.pk)
    }


# ---------------------------------------------------------------------------
# submissions
# ---------------------------------------------------------------------------
def test_publish_and_unpublish_restamp_every_document(search, project):
    submission = _submission(project)
    sync.sync_submission(submission.pk)
    assert _indexed(search, submission) == _ids(submission)

    services.publish_isolates(submission)
    assert {search.documents[i]["status"] for i in _ids(submission)} == {"published"}

    services.unpublish_isolates(submission)
    assert {search.documents[i]["status"] for i in _ids(submission)} == {"validated"}


def test_a_sync_removes_documents_of_isolates_that_are_gone(search, project):
    submission = _submission(project, rows=3)
    sync.sync_submission(submission.pk)
    survivor, *gone = list(submission.isolates.order_by("tsv_row"))
    Isolate.objects.filter(pk__in=[i.pk for i in gone]).delete()

    services.sync_search(submission.pk)

    assert _indexed(search, submission) == {str(survivor.pk)}


def test_a_soft_deleted_isolate_leaves_the_index(search, project):
    submission = _submission(project)
    sync.sync_submission(submission.pk)
    isolate = submission.isolates.first()
    Isolate.objects.filter(pk=isolate.pk).update(deleted_at="2026-01-01T00:00:00Z")

    services.sync_search(submission.pk)

    assert str(isolate.pk) not in search.documents


def test_purging_a_submission_removes_its_documents(search, project):
    keep = _submission(project)
    doomed = _submission(project)
    sync.sync_submission(keep.pk)
    sync.sync_submission(doomed.pk)

    services.purge_submission(doomed)

    assert all(doc["submission_id"] == str(keep.pk) for doc in search.documents.values())
    assert _indexed(search, keep) == _ids(keep)


# ---------------------------------------------------------------------------
# projects and pathogens (signals)
# ---------------------------------------------------------------------------
def test_a_privacy_change_restamps_the_project(api, authenticate, search, system_admin, project):
    submission = _submission(project)
    sync.sync_submission(submission.pk)
    authenticate(system_admin)

    response = api.put(f"/projects/{project.pk}", {"privacy": Privacy.PUBLIC}, format="json")

    assert response.status_code == 200
    assert {search.documents[i]["visibility"] for i in _ids(submission)} == {"public"}


def test_a_rename_restamps_the_project(search, project):
    submission = _submission(project)
    sync.sync_submission(submission.pk)

    project.name = "Renamed"
    project.save()

    assert {search.documents[i]["project_name"] for i in _ids(submission)} == {"Renamed"}


def test_a_save_that_changes_nothing_indexed_does_not_sync(search, project):
    _submission(project)
    calls = len(search.index_calls)

    project.description = "Only the description"
    project.save()

    assert len(search.index_calls) == calls


def test_soft_delete_restore_and_hard_delete_follow_the_project(search, project):
    submission = _submission(project)
    sync.sync_submission(submission.pk)

    project.delete()
    assert not _indexed(search, submission), "soft delete empties the project"

    project.deleted_at = None
    project.save()
    assert _indexed(search, submission) == _ids(submission), "restore brings it back"

    project.hard_delete()
    assert not search.documents


def test_a_pathogen_rename_restamps_its_projects(search, project, pathogen):
    submission = _submission(project)
    sync.sync_submission(submission.pk)

    pathogen.name = "Vibrio cholerae"
    pathogen.save()

    assert {search.documents[i]["pathogen_name"] for i in _ids(submission)} == {"Vibrio cholerae"}


def test_a_project_sync_drops_documents_of_vanished_submissions(search, project):
    submission = _submission(project)
    sync.sync_submission(submission.pk)
    Submission.objects.filter(pk=submission.pk).delete()  # raw delete: no service, no sync

    sync.sync_project(project.pk)

    assert not search.documents


# ---------------------------------------------------------------------------
# scheduling
# ---------------------------------------------------------------------------
def test_syncs_wait_for_the_transaction_to_commit(
    search, project, monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setattr("apps.search.sync.on_commit", transaction.on_commit)
    submission = _submission(project)

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with transaction.atomic():
            services.sync_search(submission.pk)
            assert not search.documents, "nothing is indexed before the commit"

    assert len(callbacks) == 1
    assert _indexed(search, submission) == _ids(submission)


def test_nothing_is_scheduled_without_elasticsearch(project, settings, monkeypatch):
    settings.ELASTICSEARCH_URL = ""
    called = []
    monkeypatch.setattr("apps.search.sync.on_commit", lambda *a, **k: called.append(a))

    sync.schedule(sync.SUBMISSION, uuid.uuid4())

    assert not called
    assert sync.sync(sync.SUBMISSION, uuid.uuid4()) is True


@pytest.fixture
def queued(settings):
    """Queue through the database, as production does."""
    settings.TASKS = {
        "default": {
            "BACKEND": "django_tasks_db.backend.DatabaseBackend",
            "QUEUES": ["default", "submissions", "search"],
        }
    }


def _broken(monkeypatch):
    monkeypatch.setattr(ElasticsearchBackend, "index_isolates", lambda self, docs: False)


def test_a_failed_inline_sync_is_queued_for_a_retry(search, project, monkeypatch, queued):
    submission = _submission(project)
    _broken(monkeypatch)

    services.sync_search(submission.pk)

    (row,) = DBTaskResult.objects.filter(task_path="apps.search.sync.sync_task")
    assert row.args_kwargs["args"] == ["submission", str(submission.pk), 2]
    assert row.run_after is not None, "a retry waits"


def test_project_syncs_are_queued(search, project, queued):
    project.name = "Renamed"
    project.save()

    (row,) = DBTaskResult.objects.filter(task_path="apps.search.sync.sync_task")
    assert row.args_kwargs["args"] == ["project", str(project.pk), 1]
    assert row.status == TaskResultStatus.READY


def test_a_queued_sync_retries_then_gives_up(search, project, monkeypatch, queued):
    _broken(monkeypatch)
    submission = _submission(project)

    assert sync.sync_task.func("submission", str(submission.pk), 3) is False
    (row,) = DBTaskResult.objects.filter(task_path="apps.search.sync.sync_task")
    assert row.args_kwargs["args"][2] == 4

    DBTaskResult.objects.all().delete()
    assert sync.sync_task.func("submission", str(submission.pk), sync.MAX_ATTEMPTS) is False
    assert not DBTaskResult.objects.exists(), "the last attempt leaves it to reconcile_search"


def test_an_inline_backend_does_not_retry_in_a_loop(search, project, monkeypatch):
    _broken(monkeypatch)
    submission = _submission(project)

    assert sync.sync_task.func("submission", str(submission.pk), 1) is False


def test_a_queued_sync_that_succeeds(search, project):
    submission = _submission(project)

    assert sync.sync_task.func("submission", str(submission.pk)) is True
    assert _indexed(search, submission) == _ids(submission)


def test_a_refused_delete_fails_the_sync(search, project, monkeypatch):
    monkeypatch.setattr(ElasticsearchBackend, "delete_by_query", lambda self, query: False)

    assert sync.sync(sync.PROJECT, project.pk) is False


def test_a_large_submission_is_indexed_in_batches(search, project, monkeypatch):
    monkeypatch.setattr(sync, "BULK_SIZE", 2)
    submission = _submission(project, rows=5)

    sync.sync_submission(submission.pk)

    assert _indexed(search, submission) == _ids(submission)
    assert search.index_calls.count("bulk") == 3


def test_a_refused_final_batch_fails_the_sync(search, project, monkeypatch):
    monkeypatch.setattr(sync, "BULK_SIZE", 2)
    submission = _submission(project, rows=3)
    answers = iter([True, False])
    monkeypatch.setattr(ElasticsearchBackend, "index_isolates", lambda self, docs: next(answers))

    assert sync.sync(sync.SUBMISSION, submission.pk) is False


def test_a_refused_full_batch_fails_the_sync(search, project, monkeypatch):
    monkeypatch.setattr(sync, "BULK_SIZE", 2)
    submission = _submission(project, rows=2)
    _broken(monkeypatch)

    assert sync.sync(sync.SUBMISSION, submission.pk) is False


def test_a_queue_that_refuses_the_task_is_logged(search, project, monkeypatch, caplog):
    class Refusing:
        def enqueue(self, *args):
            raise RuntimeError("queue down")

    monkeypatch.setattr(sync, "sync_task", Refusing())

    sync._enqueue(sync.PROJECT, str(project.pk))

    assert "Could not queue" in caplog.text


# ---------------------------------------------------------------------------
# reconcile_search
# ---------------------------------------------------------------------------
def test_reconcile_repairs_missing_stale_and_orphaned_documents(search, project):
    healthy = _submission(project)
    sync.sync_submission(healthy.pk)
    missing = _submission(project, rows=1)  # never indexed
    stale_id = next(iter(_ids(healthy)))
    search.documents[stale_id] = {**search.documents[stale_id], "status": "published"}
    search.documents["orphan"] = {"id": "orphan", "submission_id": str(uuid.uuid4())}

    report = reconcile(dry_run=True)
    assert (report.missing_count, report.stale_count, report.orphaned_count) == (1, 1, 1)
    assert "orphan" in search.documents, "a dry run changes nothing"

    report = reconcile()
    assert report.drift == 3
    assert "orphan" not in search.documents
    assert search.documents[stale_id]["status"] == "validated"
    assert _indexed(search, missing) == _ids(missing)

    assert reconcile().drift == 0


def test_reconcile_pages_through_a_large_index(search, project, monkeypatch):
    monkeypatch.setattr("apps.search.reconcile.BATCH_SIZE", 2)
    submission = _submission(project, rows=5)
    sync.sync_submission(submission.pk)
    for n in range(3):
        search.documents[f"zz-orphan-{n}"] = {"id": f"zz-orphan-{n}"}
    backend = ElasticsearchBackend(client=search)

    assert len(list(backend.iter_documents(batch_size=2))) == 8
    assert reconcile().orphaned_count == 3


def test_reconcile_compares_documents_as_the_index_stores_them():
    from datetime import UTC, datetime
    from decimal import Decimal

    document = {"at": datetime(2026, 1, 2, tzinfo=UTC), "n": Decimal("1.5"), "u": uuid.UUID(int=1)}

    assert normalise(document) == {
        "at": "2026-01-02T00:00:00+00:00",
        "n": 1.5,
        "u": "00000000-0000-0000-0000-000000000001",
    }
    with pytest.raises(TypeError):
        normalise({"x": object()})


def test_reconcile_stops_when_a_repair_is_refused(search, project, monkeypatch):
    _submission(project)
    _broken(monkeypatch)

    with pytest.raises(RuntimeError):
        reconcile()


def test_reconcile_stops_when_an_orphan_delete_is_refused(search, monkeypatch):
    search.documents["orphan"] = {"id": "orphan"}
    monkeypatch.setattr(ElasticsearchBackend, "delete_documents", lambda self, ids: False)

    with pytest.raises(RuntimeError):
        reconcile()


def test_the_reconcile_command_reports_drift(search, project):
    _submission(project, rows=1)
    out = StringIO()

    call_command("reconcile_search", "--dry-run", stdout=out)
    assert "1 missing document(s) would be indexed" in out.getvalue()
    assert "drift: 1" in out.getvalue()

    call_command("reconcile_search", stdout=out)
    out = StringIO()
    call_command("reconcile_search", stdout=out)
    assert "matches the database" in out.getvalue()


def test_the_reconcile_command_without_elasticsearch(settings):
    settings.ELASTICSEARCH_URL = ""
    out = StringIO()

    call_command("reconcile_search", stdout=out)

    assert "nothing to reconcile" in out.getvalue()


def test_the_reconcile_command_fails_loudly(search, monkeypatch):
    def down(self, **kwargs):
        raise SearchUnavailable("down")

    monkeypatch.setattr(ElasticsearchBackend, "iter_documents", down)

    with pytest.raises(CommandError):
        call_command("reconcile_search", stdout=StringIO())


# ---------------------------------------------------------------------------
# backend
# ---------------------------------------------------------------------------
class _Refusing:
    def __init__(self, response=None):
        self.response = response

    def __getattr__(self, name):
        def call(*args, **kwargs):
            if self.response is None:
                raise ConnectionError("down")
            return self.response

        return call


def _backend(client) -> ElasticsearchBackend:
    return ElasticsearchBackend(client=client)


def test_backend_writes_report_refusals(search):
    down = _backend(_Refusing())

    assert down.delete_by_query({"match_all": {}}) is False
    assert down.delete_documents(["a"]) is False
    assert down.delete_documents([]) is True
    assert down.fetch_documents([]) == {}
    with pytest.raises(SearchUnavailable):
        down.fetch_documents(["a"])
    with pytest.raises(SearchUnavailable):
        list(down.iter_documents())


def test_backend_bulk_delete_treats_already_gone_as_done(search):
    gone = {"errors": True, "items": [{"delete": {"status": 404}}]}
    failed = {"errors": True, "items": [{"delete": {"status": 500}}]}

    assert _backend(_Refusing(gone)).delete_documents(["a"]) is True
    assert _backend(_Refusing(failed)).delete_documents(["a"]) is False
