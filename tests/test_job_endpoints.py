"""``/admin/jobs`` and ``/admin/stats`` over real task-queue rows."""

from __future__ import annotations

import uuid

import pytest
from django_tasks_db.backend import DatabaseBackend
from django_tasks_db.models import DBTaskResult

from apps.jobs import compat
from apps.search.sync import sync_task
from apps.submissions.tasks import validate_sequences

pytestmark = pytest.mark.django_db


@pytest.fixture
def queue():
    return DatabaseBackend("default", {"QUEUES": ["default", "submissions", "search"]})


@pytest.fixture
def jobs(queue):
    """A finished validation, a failed one, a running sync and a waiting sync."""
    done = DBTaskResult.objects.get(pk=queue.enqueue(validate_sequences, ("s-1", [], True), {}).id)
    done.claim("worker")
    done.set_successful({"status": "validated"})
    failed = DBTaskResult.objects.get(
        pk=queue.enqueue(validate_sequences, (), {"submission_id": "s-2", "isolate_ids": []}).id
    )
    failed.claim("worker")
    failed.set_failed(RuntimeError("boom"))
    running = DBTaskResult.objects.get(pk=queue.enqueue(sync_task, ("project", "p-1"), {}).id)
    running.claim("worker")
    waiting = DBTaskResult.objects.get(
        pk=queue.enqueue(sync_task, (), {"kind": "submission", "key": "s"}).id
    )
    return {"done": done, "failed": failed, "running": running, "waiting": waiting}


@pytest.fixture
def admin(api, authenticate, system_admin):
    authenticate(system_admin)
    return api


def test_the_stats_count_jobs_by_legacy_status(admin, jobs):
    counts = admin.get("/admin/stats").json()["jobs"]

    assert counts == {"pending": 1, "in_progress": 1, "done": 1, "failed": 1}


def test_the_job_list_filters_by_status(admin, jobs):
    failed = admin.get("/admin/jobs", {"status": "failed"}).json()

    assert failed["total"] == 1
    assert failed["jobs"][0]["submission_id"] == "s-2"


def test_a_job_detail_carries_the_failure_and_the_duration(admin, jobs):
    detail = admin.get(f"/admin/jobs/{jobs['failed'].pk}").json()

    assert detail["exception_class_path"] == "builtins.RuntimeError"
    assert "boom" in detail["traceback"]
    assert detail["duration_seconds"] >= 0
    assert detail["payload"] == {
        "job_type": "validate_sequences",
        "data": {"submission_id": "s-2", "isolate_ids": []},
    }


def test_payloads_of_other_tasks_keep_their_arguments(jobs):
    assert compat.job_payload(jobs["running"]) == {
        "job_type": "search_sync",
        "data": {"args": ["project", "p-1"]},
    }
    assert compat.job_payload(jobs["waiting"])["data"] == {"kind": "submission", "key": "s"}


def test_a_job_can_be_requeued(admin, jobs, monkeypatch):
    monkeypatch.setattr("apps.jobs.views.requeue", lambda result: type("T", (), {"id": "new"})())

    response = admin.post(f"/admin/jobs/{jobs['failed'].pk}")

    assert response.status_code == 202
    assert response.json()["job_id"] == "new"


def test_a_finished_job_can_be_deleted_but_a_running_one_cannot(admin, jobs):
    assert admin.delete(f"/admin/jobs/{jobs['running'].pk}").status_code == 409
    assert admin.delete(f"/admin/jobs/{jobs['done'].pk}").status_code == 200
    assert not DBTaskResult.objects.filter(pk=jobs["done"].pk).exists()


@pytest.mark.parametrize("method", ["get", "post", "delete"])
def test_unknown_and_malformed_job_ids_are_404s(admin, method):
    for job_id in (uuid.uuid4(), "not-a-uuid"):
        assert getattr(admin, method)(f"/admin/jobs/{job_id}").status_code == 404


def test_a_job_that_has_not_run_has_no_duration(jobs):
    assert "duration_seconds" not in compat.job_detail(jobs["waiting"])


def test_hidden_admin_routes_are_404s():
    from django.http import Http404

    from apps.jobs.urls import _hidden

    with pytest.raises(Http404):
        _hidden(None)
