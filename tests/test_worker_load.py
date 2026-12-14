"""The admin's Worker load page: sequence-validation throughput from task rows."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from django_tasks_db.models import DBTaskResult

from apps.jobs.load import TASK_PATH, _duration, isolate_count, worker_load

pytestmark = pytest.mark.django_db

URL_NAME = "admin:django_tasks_database_dbtaskresult_worker_load"


def _task(
    status,
    *,
    task_path=TASK_PATH,
    isolates=0,
    enqueued=None,
    started=None,
    finished=None,
    exception="",
    kwargs=False,
    submission="sub-1",
):
    ids = [str(uuid.uuid4()) for _ in range(isolates)]
    args_kwargs = (
        {"args": [], "kwargs": {"submission_id": submission, "isolate_ids": ids}}
        if kwargs
        else {"args": [submission, ids, True], "kwargs": {}}
    )
    row = DBTaskResult.objects.create(
        status=status,
        args_kwargs=args_kwargs,
        task_path=task_path,
        queue_name="submissions",
        backend_name="default",
        run_after=timezone.now(),
        exception_class_path=exception,
        traceback="",
    )
    # enqueued_at is auto_now_add: set the real values afterwards.
    DBTaskResult.objects.filter(pk=row.pk).update(
        enqueued_at=enqueued or timezone.now(), started_at=started, finished_at=finished
    )
    return row


def _card(load, key):
    return next(card for card in load["cards"] if card["key"] == key)


def test_isolate_count_reads_positional_and_keyword_arguments():
    assert isolate_count({"args": ["s", ["a", "b"], True], "kwargs": {}}) == 2
    assert isolate_count({"args": [], "kwargs": {"isolate_ids": ["a"]}}) == 1
    assert isolate_count({"args": ["s"], "kwargs": {}}) == 0
    assert isolate_count({"args": ["s", "not-a-list"]}) == 0
    assert isolate_count(None) == 0


def test_durations_read_like_a_person_would_say_them():
    assert _duration(None) == "—"
    assert _duration(42.4) == "42s"
    assert _duration(185) == "3m 05s"
    assert _duration(7620) == "2h 07m"
    assert _duration(-3) == "0s"


def test_an_empty_queue_reports_zeros_and_no_averages():
    load = worker_load()
    assert load["window"] == "1h"
    assert _card(load, "waiting")["value"] == "0 tasks"
    assert _card(load, "wait")["value"] == "—"
    assert _card(load, "run")["footer"] == "average · longest —"
    assert load["failures"] == []
    assert len(load["charts"]["isolates"]["labels"]) == 60
    assert sum(load["charts"]["isolates"]["datasets"][0]["data"]) == 0


def test_only_sequence_validation_counts_and_the_window_is_respected():
    now = timezone.now()
    _task("READY", isolates=3, enqueued=now - timedelta(seconds=90))
    _task(
        "RUNNING",
        isolates=2,
        enqueued=now - timedelta(minutes=1),
        started=now - timedelta(seconds=30),
    )
    _task(
        "SUCCESSFUL",
        isolates=4,
        enqueued=now - timedelta(minutes=10),
        started=now - timedelta(minutes=8),
        finished=now - timedelta(minutes=5),
    )
    _task(  # finished exactly now: lands in the last bucket
        "SUCCESSFUL",
        isolates=1,
        kwargs=True,
        enqueued=now - timedelta(minutes=2),
        started=now - timedelta(minutes=2),
        finished=now,
    )
    _task(  # never started (failed while claiming): no wait or run time
        "FAILED",
        isolates=5,
        finished=now - timedelta(minutes=2),
        exception="builtins.RuntimeError",
        submission="sub-9",
    )
    _task(  # an older failure, outside the hour but still listed
        "FAILED",
        isolates=1,
        finished=now - timedelta(hours=2),
        started=now - timedelta(hours=2),
    )
    _task("FAILED", isolates=1)  # no finished_at at all
    _task(  # search indexing: a different task, never counted
        "SUCCESSFUL",
        task_path="apps.search.sync.sync_task",
        isolates=50,
        started=now - timedelta(minutes=1),
        finished=now - timedelta(minutes=1),
    )

    load = worker_load("1h", now=now)

    assert _card(load, "waiting") == {
        "key": "waiting",
        "title": "Waiting",
        "value": "1 tasks",
        "footer": "3 isolates · oldest 1m 30s",
    }
    assert _card(load, "running")["value"] == "1 tasks"
    assert _card(load, "running")["footer"] == "2 isolates · longest 30s"
    assert _card(load, "finished")["value"] == "2 tasks"
    assert _card(load, "finished")["footer"] == "1 failed · 10 isolates"
    assert _card(load, "rate")["value"] == f"{10 / 60:.1f}"
    assert _card(load, "wait")["footer"] == "average · longest 2m 00s"
    assert _card(load, "run")["value"] == "2m 30s"  # (180s + 120s) / 2

    isolates = load["charts"]["isolates"]["datasets"][0]["data"]
    done, failed = (d["data"] for d in load["charts"]["tasks"]["datasets"])
    assert sum(isolates) == 10 and isolates[-1] == 1
    assert sum(done) == 2 and sum(failed) == 1

    errors = [(f["error"], f["submission_id"], f["isolates"]) for f in load["failures"]]
    assert ("RuntimeError", "sub-9", 5) in errors
    assert len(load["failures"]) == 3
    assert any(f["finished_at"] == "—" for f in load["failures"])


def test_a_longer_window_widens_the_buckets_and_an_unknown_one_falls_back():
    now = timezone.now()
    _task(
        "SUCCESSFUL",
        isolates=2,
        started=now - timedelta(hours=3),
        finished=now - timedelta(hours=3),
    )
    day = worker_load("24h", now=now)
    assert len(day["charts"]["tasks"]["labels"]) == 96
    assert _card(day, "finished")["value"] == "1 tasks"
    assert worker_load("forever", now=now)["window"] == "1h"
    assert _card(worker_load("6h", now=now), "finished")["value"] == "1 tasks"


def test_the_admin_page_and_its_live_json(client, superuser):
    _task("FAILED", isolates=1, finished=timezone.now(), exception="builtins.ValueError")
    client.force_login(superuser)
    url = reverse(URL_NAME)
    assert url == "/admin/django_tasks_database/dbtaskresult/worker-load/"

    page = client.get(url, {"window": "6h"})
    assert page.status_code == 200
    body = page.content.decode()
    assert "Sequence validation" in body and "ValueError" in body and "Last 24h" in body

    data = client.get(url, {"format": "json"}).json()
    assert data["window"] == "1h"
    assert _card(data, "finished")["footer"].startswith("1 failed")


def test_the_page_needs_admin_access(client, user_factory):
    url = reverse(URL_NAME)
    assert client.get(url).status_code == 302  # to the admin sign-in

    client.force_login(user_factory("staff@example.org", is_staff=True))
    assert client.get(url).status_code == 403


def test_submission_id_reads_either_argument_form():
    from apps.jobs.load import _submission_id

    assert _submission_id({"args": ["s1", []]}) == "s1"
    assert _submission_id({"kwargs": {"submission_id": "s2"}}) == "s2"
    assert _submission_id({"args": []}) is None
    assert _submission_id(None) is None
