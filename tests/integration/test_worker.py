"""A submission's whole journey through the real services.

Upload through the API into a real bucket, validate, let the real queue worker
(``manage.py agari_worker --batch``, as the deployment runs it) check the
sequences, then publish and open the project up, and follow every step in a
real Elasticsearch. Tasks are queued in the database, not run inline, and
transactions really commit, so this is the order of events production sees.
"""

from __future__ import annotations

import urllib.request
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import transaction
from django_tasks_db.models import DBTaskResult

from apps.core.enums import IsolateStatus, Privacy, SubmissionStatus
from apps.search.reconcile import reconcile
from apps.submissions.models import Isolate
from tests.integration.conftest import stored
from tests.test_submissions_workflow import (  # noqa: F401 - fixtures
    FASTA,
    TSV,
    base,
    contributor,
    project,
    submission,
    upload,
    writes,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def queued(settings):
    settings.TASKS = {
        "default": {
            "BACKEND": "django_tasks_db.backend.DatabaseBackend",
            "QUEUES": ["default", "submissions", "search"],
        }
    }


@pytest.fixture
def committed(monkeypatch):
    """Search syncs wait for the commit, as in production."""
    monkeypatch.setattr("apps.search.sync.on_commit", transaction.on_commit)


def run_worker() -> str:
    out = StringIO()
    call_command("agari_worker", "--batch", stdout=out)
    return out.getvalue()


def _search(api, body=None):
    response = api.post("/search/", body or {"query": {"match_all": {}}}, format="json")
    assert response.status_code == 200, response.data
    return response.data["hits"]["hits"]


def _fetch(url: str) -> bytes:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=10) as response:
        return response.read()


def test_upload_validate_work_publish_and_open_up(
    api,
    authenticate,
    queued,
    live_storage,
    live_search,
    committed,
    contributor,  # noqa: F811
    submission,  # noqa: F811
    writes,  # noqa: F811
    project,  # noqa: F811
    plain_user,
    system_admin,
):
    authenticate(contributor)
    for name, content in (("isolates.tsv", TSV), ("sequences.fa", FASTA)):
        response = api.post(
            f"{writes}/{submission.pk}/upload2", {"file": upload(name, content)}, format="multipart"
        )
        assert response.status_code in (200, 201), response.data
    assert len(dict(live_storage.iter_objects())) == 2

    # -- validate: rows are checked and indexed, the sequence check is queued
    response = api.post(f"{writes}/{submission.pk}/validate2", {}, format="json")
    assert response.status_code == 200, response.data
    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.VALIDATING
    assert DBTaskResult.objects.filter(task_path__endswith="validate_sequences").count() == 1
    assert {hit["_source"]["status"] for hit in _search(api)} == {"validated"}

    # -- the worker
    run_worker()

    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.VALIDATED
    isolates = list(Isolate.objects.filter(submission=submission).order_by("tsv_row"))
    assert all(isolate.object_id for isolate in isolates)
    assert len(dict(live_storage.iter_objects())) == 4, "two uploads + one FASTA per isolate"
    documents = stored(live_search)
    assert {doc["object_id"] for doc in documents.values()} == {
        str(isolate.object_id) for isolate in isolates
    }
    assert live_storage.get_object_bytes(isolates[0].object_id).startswith(b">ISO-1")

    # -- publish: still private, so a stranger sees nothing
    assert api.post(f"{writes}/{submission.pk}/publish2").status_code == 200
    assert {doc["status"] for doc in stored(live_search).values()} == {"published"}
    authenticate(plain_user)
    assert _search(api) == []

    # -- open the project up: access follows at once, the index once the
    #    queued project sync has run
    authenticate(system_admin)
    response = api.put(f"/projects/{project.pk}", {"privacy": Privacy.PUBLIC}, format="json")
    assert response.status_code == 200, response.data
    authenticate(plain_user)
    assert {hit["_source"]["isolate_id"] for hit in _search(api)} == {"ISO-1", "ISO-2"}
    assert {doc["visibility"] for doc in stored(live_search).values()} == {"private"}

    run_worker()
    assert {doc["visibility"] for doc in stored(live_search).values()} == {"public"}

    # -- download through a presigned link
    download = api.post("/download/isolates", {"isolates": [str(isolates[0].pk)]}, format="json")
    assert download.status_code == 200, download.data
    link = download.data["download_links"][0]["download_url"]
    assert _fetch(link).startswith(b">ISO-1")

    # -- unpublish: hidden again, and nothing has drifted
    authenticate(contributor)
    assert api.post(f"{writes}/{submission.pk}/unpublish2").status_code == 200
    authenticate(plain_user)
    assert _search(api) == []
    assert Isolate.objects.filter(status=IsolateStatus.VALIDATED).count() == 2
    assert reconcile(dry_run=True).drift == 0
