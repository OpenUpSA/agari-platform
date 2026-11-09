"""The task queue, driven through the backend production actually uses.

Every other test runs on ``ImmediateBackend``, which calls the task in-process
and never touches the ``django_tasks_db`` tables. That hides the whole failure
mode this module guards: the database backend stores the *path* of a task when
it is queued and re-imports that path when a worker picks the row up, so the
path has to resolve back to the ``Task``. Wrapping a function in a separately
named ``task(...)`` object leaves the path pointing at the plain function, and
queueing then dies with ``SuspiciousOperation: ... does not point to a Task``.

So: resolve every task the project defines, then queue and run one for real.

The worker extracts sequences in a thread pool, so this module needs committed
data — hence ``transaction=True``, as in the submission workflow tests.
"""

from __future__ import annotations

import importlib
import uuid

import pytest
from django.apps import apps
from django.tasks import Task
from django.utils.module_loading import import_string
from django_tasks_db.backend import DatabaseBackend
from django_tasks_db.models import DBTaskResult

from apps.core.enums import FileType, IsolateStatus, SubmissionStatus
from apps.jobs import compat
from apps.submissions.models import Isolate, SubmissionFile
from apps.submissions.tasks import validate_sequences

pytestmark = pytest.mark.django_db(transaction=True)

FASTA = ">ISO-1 first isolate\nACGTACGTACGTACGTACGT\n>ISO-2 second isolate\nTTTTGGGGCCCCAAAATTTT\n"


def _task_modules() -> list:
    """Every ``apps.<app>.tasks`` module that exists."""
    modules = []
    for config in apps.get_app_configs():
        if not config.name.startswith("apps."):
            continue
        try:
            modules.append(importlib.import_module(f"{config.name}.tasks"))
        except ModuleNotFoundError as exc:  # an app without tasks is normal
            if exc.name != f"{config.name}.tasks":
                raise
    return modules


def _tasks() -> dict[str, Task]:
    return {
        f"{module.__name__}.{name}": value
        for module in _task_modules()
        for name, value in vars(module).items()
        if isinstance(value, Task)
    }


TASKS = _tasks()
TASK_PATHS = sorted(TASKS)


@pytest.fixture
def queue_backend() -> DatabaseBackend:
    """The real backend, configured exactly like the ``default`` alias."""
    return DatabaseBackend("default", {"QUEUES": ["default", "submissions", "search"]})


@pytest.fixture
def bucket(object_store) -> uuid.UUID:
    """The uploaded FASTA in the object store, as its object id."""
    object_id = uuid.uuid4()
    object_store.objects[str(object_id)] = FASTA.encode()
    return object_id


@pytest.fixture
def isolates(project, user_factory, bucket) -> list[Isolate]:
    """A submission with two validated isolates whose sequences are available."""
    submission = project.submissions.create(
        submission_name="Queued batch",
        user=user_factory("queue-creator@example.org"),
        status=SubmissionStatus.VALIDATING,
    )
    SubmissionFile.objects.create(
        submission=submission,
        filename="sequences.fa",
        file_type=FileType.FASTA,
        object_id=bucket,
    )
    return [
        Isolate.objects.create(
            submission=submission,
            tsv_row=row,
            isolate_id=f"ISO-{row}",
            isolate_data={
                "isolate_id": f"ISO-{row}",
                "fasta_file_name": "sequences.fa",
                "fasta_header_name": f"ISO-{row}",
            },
            status=IsolateStatus.VALIDATED,
        )
        for row in (1, 2)
    ]


def test_the_collector_finds_the_task_modules():
    assert TASK_PATHS, "sanity check: no task modules were collected"


@pytest.mark.parametrize("path", TASK_PATHS)
def test_a_queued_path_resolves_back_to_its_task(path):
    """What ``django_tasks_db`` does with every row it picks up."""
    task = TASKS[path]

    assert task.module_path == path
    assert import_string(task.module_path) is task


def test_queueing_writes_a_row_the_worker_can_resolve(queue_backend):
    result = queue_backend.enqueue(validate_sequences, ("submission-id", ["isolate-id"], True), {})

    row = DBTaskResult.objects.get(pk=result.id)

    assert row.status == "READY"
    assert row.queue_name == "submissions"
    assert row.task_path == "apps.submissions.tasks.validate_sequences"
    # Resolution is what raised before: the worker does this on every row. It
    # hands back a copy carrying the row's backend and queue, hence ``func``.
    assert row.task == validate_sequences
    assert row.task.func is validate_sequences.func
    assert row.args_kwargs == {"args": ["submission-id", ["isolate-id"], True], "kwargs": {}}


def test_a_queued_row_runs_like_the_worker_runs_it(queue_backend, isolates, bucket, object_store):
    """Queue, claim, execute and settle — the ``db_worker`` code path."""
    submission = isolates[0].submission

    result = queue_backend.enqueue(
        validate_sequences, (str(submission.pk), [str(i.pk) for i in isolates], True), {}
    )
    row = DBTaskResult.objects.get(pk=result.id)
    row.claim("test-worker")

    returned = row.task.call(*row.args_kwargs["args"], **row.args_kwargs["kwargs"])
    row.set_successful(returned)

    assert returned["processed"] == 2
    assert returned["validated"] == 2
    assert returned["failures"] == []
    assert returned["status"] == SubmissionStatus.VALIDATED

    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.VALIDATED

    for isolate in isolates:
        isolate.refresh_from_db()
        assert isolate.object_id, "the extracted sequence was stored"
        assert object_store.objects[str(isolate.object_id)].startswith(b">ISO-")

    # The admin API renders the same row through the same resolution path.
    summary = compat.job_summary(row)

    assert summary["job_type"] == "validate_sequences"
    assert summary["status"] == "done"
    assert summary["submission_id"] == str(submission.pk)
    assert summary["retry_count"] == 0


def test_a_failing_isolate_is_recorded_and_the_row_can_be_requeued(
    queue_backend, isolates, object_store
):
    """A missing FASTA is a per-isolate failure, not a crashed worker."""
    submission = isolates[0].submission
    broken, skipped = isolates
    broken.isolate_data = {**broken.isolate_data, "fasta_file_name": "missing.fa"}
    broken.save(update_fields=["isolate_data", "updated_at"])

    result = queue_backend.enqueue(
        validate_sequences, (str(submission.pk), [str(broken.pk), str(skipped.pk)], True), {}
    )
    row = DBTaskResult.objects.get(pk=result.id)

    returned = row.task.call(*row.args_kwargs["args"], **row.args_kwargs["kwargs"])
    row.set_successful(returned)

    message = "FASTA file 'missing.fa' not found in submission_files"
    assert returned["failures"] == [{"isolate_id": str(broken.pk), "seq_error": message}]
    assert returned["status"] == SubmissionStatus.ERROR

    broken.refresh_from_db()
    assert broken.status == IsolateStatus.ERROR
    assert broken.seq_error == {"row": 1, "seq_error": message}

    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.ERROR

    # Re-running a finished job re-enqueues the same arguments. The broken
    # isolate is no longer ``validated``, so the second pass only re-settles.
    requeued = compat.requeue(row)

    assert list(requeued.args) == [str(submission.pk), [str(broken.pk), str(skipped.pk)], True]
    assert requeued.return_value["status"] == SubmissionStatus.ERROR
